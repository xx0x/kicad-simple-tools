"""Fabrication files for a KiCad board - or for each board, when the file holds several.

A .kicad_pcb can hold several boards side by side, each with its own closed outline on Edge.Cuts.
Fabrication exports such as the JLCPCB plugin treat the file as one board. This writes one set of
files per board into ``simple-gerbers/`` next to the board file:

- ``GERBER-<board>-1.zip``: gerbers and drill files, with the same settings, layers and file
  names as the JLCPCB plugin (kicad-jlcpcb-tools 2026.04.03), so a fab takes them the same way.
- ``BOM-<board>-1.csv``: the plugin's BOM format without the LCSC column, which needs filling in
  by hand: Comment, Designator, Footprint, Quantity. Parts are grouped by value and footprint.
- ``CPL-<board>-1.csv``: the plugin's placement format: Designator, Val, Package, Mid X, Mid Y,
  Rotation, Layer. Positions are the centre of each footprint's pads, relative to the drill/place
  file origin, Y up. Rotations are KiCad's, without the plugin's per-part corrections.

...then ``-2``, ``-3`` and so on, numbered from the top of the sheet down and left to right within
a row of boards (the same numbering as Simple STEP). A file with a single board gets the names
without a number. Do-not-populate parts are left out of both CSVs, parts marked "exclude from
BOM" or "exclude from position files" out of that one.

Everything is done with kicad-cli on copies of the saved board file, so the board itself is not
changed:

- Each board's copy keeps only what belongs to it: footprints, tracks and vias on it, its
  outline, and the graphics, text and zones on it. A filled shape or zone that reaches over two
  boards (a soldermask opening drawn over both, say) goes into both; zones are refilled within
  each board's outline.
- The plugin has KiCad subtract the soldermask openings from the silkscreen, so no silkscreen
  lands on pads. KiCad subtracts every opening, though, also the board-sized ones drawn on the
  mask layers of a board without soldermask, which wipes out all its silkscreen - while a fab
  prints silkscreen on bare board just fine. So the silkscreen is plotted from a second copy
  without the board-level shapes and zones on the mask layers: it is still cut back around pads,
  but not across the whole board.

Run directly for testing::

    python gerbers.py path/to/board.kicad_pcb [path/to/kicad-cli]
"""

import csv
import math
import os
import re
import shutil
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

try:
    import boards
except ImportError:  # a working copy: the shared code is in common/, two folders up
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..",
                                    "common"))
    import boards
from boards import ExportError, run  # noqa: F401 - ExportError is part of this module's API

OUTPUT_FOLDER = "simple-gerbers"

# The JLCPCB plugin's file name for each layer; inner layers become CuIn1, CuIn2, ...
JLC_NAMES = {
    "F.Cu": "CuTop", "F.SilkS": "SilkTop", "F.Mask": "MaskTop", "F.Paste": "PasteTop",
    "B.Cu": "CuBottom", "B.SilkS": "SilkBottom", "B.Mask": "MaskBottom",
    "Edge.Cuts": "EdgeCuts", "B.Paste": "PasteBottom",
}
SILK = ("F.SilkS", "B.SilkS")
MASK = ("F.Mask", "B.Mask")


def output_paths(board_path, number=None):
    """The three files for a board; ``number`` (1, 2, ...) when the file holds several boards."""
    folder = os.path.join(os.path.dirname(board_path), OUTPUT_FOLDER)
    name = os.path.splitext(os.path.basename(board_path))[0]
    if number is not None:
        name += "-{}".format(number)
    return {
        "gerber": os.path.join(folder, "GERBER-{}.zip".format(name)),
        "bom": os.path.join(folder, "BOM-{}.csv".format(name)),
        "cpl": os.path.join(folder, "CPL-{}.csv".format(name)),
    }


def export(board_path, kicad_cli, say=print, tick=lambda: None, plan=lambda steps: None):
    """Write the fabrication files of every board in ``board_path``.

    ``say`` gets a line of progress before each step; ``tick`` is called often while kicad-cli
    runs, so a caller with a window can keep it responsive. ``plan`` is told how many steps there
    will be once the boards are known. Returns one (output paths, size in mm, BOM lines, CPL
    parts) per board, in the order they are numbered.
    """
    with open(board_path, encoding="utf-8") as f:
        board_text = f.read()
    stem = os.path.splitext(os.path.basename(board_path))[0]
    project_dir = os.path.dirname(board_path)

    results = []
    with tempfile.TemporaryDirectory() as tmp:
        say("Reading the board outline...")
        found = boards.find_boards(kicad_cli, board_path, tmp, tick)
        several = len(found) > 1
        plan(1 + len(found))
        owners = boards.item_owners(board_text, found, everything=True) if several else []
        mask_shapes = _mask_shapes(board_text)
        layers = _plot_layers(board_text)

        for n, board in enumerate(found):
            say("Writing the files{}...".format(
                " of board {} of {}".format(n + 1, len(found)) if several else ""))
            outputs = output_paths(board_path, n + 1 if several else None)
            os.makedirs(os.path.dirname(outputs["gerber"]), exist_ok=True)
            work = os.path.join(tmp, "board-{}".format(n + 1))
            others = [(s, e) for s, e, on in owners if n not in on]
            if several:
                # Zone fills are dropped, so kicad-cli refills each zone within this board's
                # outline instead of keeping a fill that reaches into its neighbour.
                main_copy = boards.write_board_copy(board_path, _unfilled(board_text, others),
                                                    [], os.path.join(work, "board"))
            else:
                main_copy = board_path
            silk_copy = boards.write_board_copy(
                board_path, board_text, sorted(set(others) | set(mask_shapes)),
                os.path.join(work, "silk"))
            plots = os.path.join(work, "plots")
            os.makedirs(plots)
            define = ["--define-var", "KIPRJMOD=" + project_dir]
            other_layers = [layer for layer, _ in layers if layer not in SILK]
            silk_layers = [layer for layer, _ in layers if layer in SILK]
            for source, chosen in ((main_copy, other_layers), (silk_copy, silk_layers)):
                if chosen:
                    run([kicad_cli, "pcb", "export", "gerbers", "--output", plots + os.sep,
                         "--layers", ",".join(chosen), "--subtract-soldermask",
                         "--use-drill-file-origin", "--no-protel-ext", "--check-zones"]
                        + define + [source], "gerber export", tick)
            run([kicad_cli, "pcb", "export", "drill", "--output", plots + os.sep,
                 "--format", "excellon", "--drill-origin", "plot", "--excellon-units", "in",
                 "--excellon-zeros-format", "decimal", "--excellon-oval-format", "route",
                 "--excellon-separate-th", "--generate-map", "--map-format", "pdf", main_copy],
                "drill export", tick)
            _zip(plots, stem, dict(layers), _file_names(board_text), outputs["gerber"])

            with open(main_copy, encoding="utf-8") as f:
                footprints = read_footprints(f.read())
            bom = write_bom(footprints, outputs["bom"])
            cpl = write_cpl(footprints, _aux_origin(board_text), outputs["cpl"])
            x0, y0, x1, y1 = board.bbox
            results.append((outputs, (x1 - x0, y1 - y0), bom, cpl))
            tick()
    return results


# ---------------------------------------------------------------- layers and copies

def _plot_layers(board_text):
    """(KiCad layer name, JLCPCB file name) of each layer to plot, in the plugin's order: the
    top layers, inner copper, bottom layers and the outline, then user layers named JLC_..."""
    section = board_text[board_text.find("(layers"):]
    section = section[:section.find("\n\t)")]
    defined = re.findall(r'\(\d+\s+"([^"]+)"\s+(\w+)(?:\s+"([^"]*)")?\)', section)
    copper = [name for name, kind, _ in defined if name.endswith(".Cu")]
    inner = sorted((name for name in copper if name.startswith("In")),
                   key=lambda name: int(re.sub(r"\D", "", name)))
    top = ["F.Cu", "F.SilkS", "F.Mask", "F.Paste"]
    bottom = ["B.Cu", "B.SilkS", "B.Mask", "Edge.Cuts", "B.Paste"]
    if len(copper) == 1:
        order = top + bottom[-2:]
    else:
        order = top + inner + bottom
    layers = [(name, JLC_NAMES.get(name) or "CuIn" + re.sub(r"\D", "", name)) for name in order]
    for name, kind, user_name in defined:
        if "JLC_" in (user_name or name).upper():
            # KiCad turns the dots of a plot file's suffix into underscores.
            layers.append((name, (user_name or name).upper().replace(".", "_")))
    return layers


def _file_names(board_text):
    """How kicad-cli spells each layer in its file names: by the layer's user name if it has one
    (F.SilkS is "F.Silkscreen", User.4 may be "JLC_FR4_Stiffener"), with dots as underscores."""
    section = board_text[board_text.find("(layers"):]
    section = section[:section.find("\n\t)")]
    return {name: (user_name or name).replace(".", "_") for name, user_name in
            re.findall(r'\(\d+\s+"([^"]+)"\s+\w+(?:\s+"([^"]*)")?\)', section)}


def _mask_shapes(board_text):
    """(start, end) of the board-level graphics and zones on a soldermask layer."""
    found = []
    for start, end in boards.top_level_items(board_text):
        item = board_text[start:end]
        head = re.match(r"\((\w+)", item).group(1)
        if (head.startswith("gr_") or head == "zone") and \
                any(layer in MASK or layer == "*.Mask" for layer in boards.item_layers(item)):
            found.append((start, end))
    return found


def _unfilled(board_text, drop):
    """``board_text`` without the ``drop`` ranges, and without zone fills."""
    keep = []
    position = 0
    for start, end in sorted(drop):
        keep.append(board_text[position:start])
        position = end
    keep.append(board_text[position:])
    text = "".join(keep)
    return re.sub(r"\n\t\t\(filled_polygon\n(?:\t\t\t.*\n)*?\t\t\)", "", text)


def _zip(folder, stem, names, spelled, zip_path):
    """Zip the gerbers under the JLCPCB plugin's file names, and the drill files and drill maps
    (kicad-cli names those the same way the plugin does)."""
    entries = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if name.endswith(".gbr"):
            layer = next((layer for layer in names
                          if name == "{}-{}.gbr".format(stem, spelled.get(layer, layer))), None)
            if layer is None:
                raise ExportError("Unexpected gerber file from kicad-cli: " + name)
            entries.append((path, "{}-{}.gbr".format(stem, names[layer])))
        elif name.endswith((".drl", ".pdf")):
            entries.append((path, name))
    missing = set(names.values()) - {n[len(stem) + 1:-4] for _, n in entries}
    if missing:
        raise ExportError("kicad-cli did not plot: " + ", ".join(sorted(missing)))
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for path, name in entries:
            archive.write(path, name)


def _aux_origin(board_text):
    match = re.search(r"\(aux_axis_origin\s+(-?[\d.]+)\s+(-?[\d.]+)\)", board_text)
    return (float(match.group(1)), float(match.group(2))) if match else (0.0, 0.0)


# ---------------------------------------------------------------- footprints, BOM and CPL

class Footprint:
    def __init__(self, reference, value, footprint, x, y, angle, bottom, attributes, pads):
        self.reference, self.value, self.footprint = reference, value, footprint
        self.x, self.y, self.angle, self.bottom = x, y, angle, bottom
        self.attributes, self.pads = attributes, pads

    @property
    def dnp(self):
        return "dnp" in self.attributes

    def pads_centre(self):
        """Centre of the footprint's pads' bounding box, as the JLCPCB plugin places parts (it
        uses KiCad's pad bounding boxes); the footprint's position when it has no pads."""
        if not self.pads:
            return self.x, self.y
        boxes = [pad_box(self, pad) for pad in self.pads]
        x0 = min(b[0] for b in boxes)
        y0 = min(b[1] for b in boxes)
        x1 = max(b[2] for b in boxes)
        y1 = max(b[3] for b in boxes)
        return (x0 + x1) / 2, (y0 + y1) / 2


def read_footprints(board_text):
    """Every footprint in the file, with the properties the BOM and CPL need."""
    found = []
    for start, end in boards.top_level_items(board_text):
        item = board_text[start:end]
        if not item.startswith("(footprint"):
            continue
        name = re.match(r'\(footprint\s+"([^"]*)"', item).group(1)
        at = re.search(r"\n\t\t\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+(-?[\d.]+))?\)", item)
        layer = re.search(r'\n\t\t\(layer\s+"([^"]+)"\)', item).group(1)
        attr = re.search(r"\n\t\t\(attr\s+([^)]*)\)", item)
        reference = re.search(r'\(property\s+"Reference"\s+"((?:[^"\\]|\\.)*)"', item)
        value = re.search(r'\(property\s+"Value"\s+"((?:[^"\\]|\\.)*)"', item)
        pads = []
        for p_start, p_end in _children(item):
            pad = item[p_start:p_end]
            if not pad.startswith("(pad"):
                continue
            head = re.match(r'\(pad\s+"[^"]*"\s+(\w+)\s+(\w+)', pad)
            pad_at = re.search(r"\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+(-?[\d.]+))?\)", pad)
            size = re.search(r"\(size\s+(-?[\d.]+)\s+(-?[\d.]+)\)", pad)
            offset = re.search(r"\(offset\s+(-?[\d.]+)\s+(-?[\d.]+)\)", pad)
            pads.append({
                "shape": head.group(2), "x": float(pad_at.group(1)), "y": float(pad_at.group(2)),
                "angle": float(pad_at.group(3) or 0), "w": float(size.group(1)),
                "h": float(size.group(2)),
                "ox": float(offset.group(1)) if offset else 0.0,
                "oy": float(offset.group(2)) if offset else 0.0,
            })
        found.append(Footprint(
            _unescape(reference.group(1)) if reference else "",
            _unescape(value.group(1)) if value else "", name.split(":", 1)[-1],
            float(at.group(1)), float(at.group(2)), float(at.group(3) or 0),
            layer == "B.Cu", attr.group(1).split() if attr else [], pads))
    return found


def _children(item):
    """(start, end) of each list directly inside ``item``."""
    depth = 0
    start = None
    quoted = escaped = False
    for i, c in enumerate(item):
        if quoted:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                quoted = False
            continue
        if c == '"':
            quoted = True
        elif c == "(":
            depth += 1
            if depth == 2:
                start = i
        elif c == ")":
            if depth == 2 and start is not None:
                yield start, i + 1
                start = None
            depth -= 1


def _unescape(text):
    return re.sub(r"\\(.)", r"\1", text)


def pad_box(fp, pad):
    """A pad's bounding box on the board (mm). Pad positions are stored in the footprint's own
    frame and rotate with it; pad angles are stored as on the board. The pad's shape can be
    offset from its hole, in the pad's own frame."""
    x, y = _rotate(pad["x"], pad["y"], fp.angle)
    ox, oy = _rotate(pad["ox"], pad["oy"], pad["angle"])
    x, y = fp.x + x + ox, fp.y + y + oy
    t = math.radians(pad["angle"])
    c, s = abs(math.cos(t)), abs(math.sin(t))
    w, h = pad["w"] / 2, pad["h"] / 2
    if pad["shape"] == "circle":
        hx = hy = w
    elif pad["shape"] == "oval":
        # A stadium: a segment of half-length ``half`` along its long side, swept by radius r.
        r = min(w, h)
        half = abs(w - h)
        along_x = w >= h
        hx = half * (c if along_x else s) + r
        hy = half * (s if along_x else c) + r
    else:
        hx = w * c + h * s
        hy = w * s + h * c
    return x - hx, y - hy, x + hx, y + hy


def _rotate(x, y, degrees):
    """KiCad's rotation: positive angles turn counter-clockwise on screen, where Y points down."""
    a = math.radians(degrees)
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


def natural_key(text):
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def _valid(fp):
    """References the JLCPCB plugin takes (it drops REF** and the like)."""
    return re.match(r"[\w\d-]+", fp.reference)


def write_bom(footprints, path):
    """The JLCPCB BOM columns without LCSC; one line per value and footprint."""
    groups = {}
    for fp in footprints:
        if not _valid(fp) or fp.dnp or "exclude_from_bom" in fp.attributes:
            continue
        groups.setdefault((fp.value, fp.footprint), []).append(fp.reference)
    rows = sorted(((value, sorted(refs, key=natural_key), footprint)
                   for (value, footprint), refs in groups.items()),
                  key=lambda row: natural_key(row[1][0]))
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=",")
        writer.writerow(["Comment", "Designator", "Footprint", "Quantity"])
        for value, refs, footprint in rows:
            writer.writerow([value, ",".join(refs), footprint, len(refs)])
    return len(rows)


def write_cpl(footprints, origin, path):
    """The JLCPCB placement columns, in the plugin's coordinates and rotations."""
    count = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=",")
        writer.writerow(["Designator", "Val", "Package", "Mid X", "Mid Y", "Rotation", "Layer"])
        for fp in sorted(footprints, key=lambda fp: fp.reference):
            if not _valid(fp) or fp.dnp or "exclude_from_pos_files" in fp.attributes:
                continue
            x, y = fp.pads_centre()
            rotation = float(fp.angle)
            if fp.bottom:
                rotation = (180 - rotation) % 360
            writer.writerow([fp.reference, fp.value, fp.footprint, _mm(x - origin[0]),
                             _mm(-(y - origin[1])), rotation, "bottom" if fp.bottom else "top"])
            count += 1
    return count


def _mm(value):
    """A length as KiCad writes it: whole nanometres, in millimetres."""
    return round(value * 1e6) / 1e6


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: gerbers.py BOARD.kicad_pcb [KICAD_CLI]")
    kicad_cli = sys.argv[2] if len(sys.argv) == 3 else shutil.which("kicad-cli")
    if not kicad_cli:
        sys.exit("kicad-cli not found - pass its path as the second argument")
    try:
        results = export(os.path.abspath(sys.argv[1]), kicad_cli)
    except ExportError as error:
        sys.exit(str(error))
    for n, (outputs, size, bom, cpl) in enumerate(results):
        print("Board {}: {:g} x {:g} mm, BOM {} lines, CPL {} parts".format(
            n + 1, round(size[0], 3), round(size[1], 3), bom, cpl) if len(results) > 1 else
            "Board: {:g} x {:g} mm, BOM {} lines, CPL {} parts".format(
                round(size[0], 3), round(size[1], 3), bom, cpl))
        for path in outputs.values():
            print("  " + path)


if __name__ == "__main__":
    main()
