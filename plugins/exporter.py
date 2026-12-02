"""Export a KiCad board as a light STEP plus a picture of each side.

A full STEP export from KiCad models every pad, track, silkscreen stroke and soldermask opening as
real geometry. On a dense board that is most of the file and tens of thousands of tiny faces, and
the CAD program crawls through all of them, while an enclosure only cares about the board's
outline, its holes and how tall the parts are. So this writes, next to the board:

- ``<board>-simple.step``: board body and component models only, centred on the board outline.
- ``<board>-simple-top.png`` / ``<board>-simple-bottom.png``: copper, soldermask, finish and
  silkscreen of each side in the board's stackup colours, covering exactly the outline's bounding
  box at 40 px/mm. Outside the outline, cutouts and pad holes are transparent. Each is drawn as
  seen from its own side, so the bottom one is mirrored left to right.

A .kicad_pcb can hold several separate boards (several closed outlines on Edge.Cuts). Then each
gets its own three files, numbered from the top of the sheet down and left to right within a
row: ``<board>-simple-1.step``, ``<board>-simple-1-top.png``, ``<board>-simple-1-bottom.png``,
``<board>-simple-2.step`` and so on. A single board keeps the names without a number.

Everything comes from kicad-cli, so it works from the saved board file:

- a board-only STL gives the board's exact shape - outline, cutouts and pad holes - from the same
  body the STEP has, and its bounding box; separate pieces of its top face are separate boards;
- for several boards, each STEP comes from a temporary copy of the .kicad_pcb that keeps only
  that board's outline and footprints (KIPRJMOD still points at the real project, so 3D model
  paths resolve as usual);
- a black-and-white SVG of each copper, mask and silkscreen layer, rasterised by svgraster.py and
  cropped to that box, gives how much of each pixel every layer covers (the PDF plots place thick
  text wrongly in KiCad 10, so they are not used);
- the colours come from the stackup in the .kicad_pcb file, including their opacity: a custom
  colour such as ``#00000000`` (a fully transparent mask) lets the board and copper show through.

Run directly for testing, with Pillow installed::

    python exporter.py path/to/board.kicad_pcb [path/to/kicad-cli]
"""

import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageChops, ImageDraw

import svgraster

PX_PER_MM = 40.0

# Our own pictures are big on purpose; Pillow would otherwise refuse them as a decompression bomb.
Image.MAX_IMAGE_PIXELS = None

# KiCad's stackup colour names. Unknown names fall back to green, the same as KiCad's default.
MASK_COLOURS = {
    "green": (25, 95, 55), "light green": (60, 140, 80), "saturated green": (20, 120, 40),
    "red": (150, 25, 25), "light red": (190, 60, 60), "red/orange": (190, 70, 30),
    "blue": (20, 55, 135), "light blue": (60, 110, 180), "dark blue": (15, 30, 80),
    "black": (18, 18, 20), "white": (230, 230, 228), "yellow": (210, 180, 30),
    "purple": (85, 35, 115), "grey": (110, 110, 110), "dark grey": (60, 60, 60),
    "light grey": (170, 170, 170),
}
SILK_COLOURS = {"white": (238, 238, 235), "black": (20, 20, 20), "yellow": (230, 200, 40)}
FINISH_COLOURS = {"gold": (212, 168, 72), "silver": (196, 198, 200), "copper": (190, 120, 70)}
# Bare FR4, seen where the mask is open and there is no copper, unless the stackup gives the
# dielectric a custom colour.
SUBSTRATE = (190, 175, 120)
# Unplated copper, seen through a transparent soldermask.
BARE_COPPER = FINISH_COLOURS["copper"]

LAYERS = ["F.Cu", "F.Mask", "F.SilkS", "B.Cu", "B.Mask", "B.SilkS"]


class ExportError(Exception):
    pass


def output_paths(board_path, number=None):
    """The three files for a board; ``number`` (1, 2, ...) when the file holds several boards."""
    stem = os.path.splitext(board_path)[0] + "-simple"
    if number is not None:
        stem += "-{}".format(number)
    return {
        "step": stem + ".step",
        "top": stem + "-top.png",
        "bottom": stem + "-bottom.png",
    }


def export(board_path, kicad_cli, say=print, tick=lambda: None, plan=lambda steps: None):
    """Write the STEP and both pictures of every board in ``board_path`` next to it.

    ``say`` gets a line of progress before each step; ``tick`` is called often while kicad-cli
    runs, so a caller with a window can keep it responsive. ``plan`` is told how many steps there
    will be once the boards are known. Returns one (output paths, size in mm) per board, in the
    order they are numbered.
    """
    with open(board_path, encoding="utf-8") as f:
        board_text = f.read()

    results = []
    with tempfile.TemporaryDirectory() as tmp:
        say("Reading the board outline...")
        stl = os.path.join(tmp, "board.stl")
        run([kicad_cli, "pcb", "export", "stl", "--board-only", "--force", "--output", stl,
             board_path], "board outline export", tick)
        boards = read_boards(stl)
        several = len(boards) > 1
        plan(2 + len(boards))
        outputs = [output_paths(board_path, n + 1 if several else None)
                   for n in range(len(boards))]

        owners = item_owners(board_text, boards) if several else None
        for n, board in enumerate(boards):
            say("Exporting the STEP (board and parts only){}...".format(
                " of board {} of {}".format(n + 1, len(boards)) if several else ""))
            x0, y0, x1, y1 = board.bbox
            centre = "{:.4f}x{:.4f}mm".format((x0 + x1) / 2, (y0 + y1) / 2)
            source = board_path
            extra = []
            if several:
                source = write_single_board(board_path, board_text, owners, n, tmp)
                extra = ["--define-var", "KIPRJMOD=" + os.path.dirname(board_path)]
            run([kicad_cli, "pcb", "export", "step", "--force", "--user-origin", centre]
                + extra + ["--output", outputs[n]["step"], source], "STEP export", tick)

        colours = stackup_colours(board_text)
        finish = finish_colour(colours["finish"])
        substrate = colour(colours["dielectric"], {}, None, SUBSTRATE)[:3]
        say("Drawing both sides{}...".format(" of every board" if several else ""))
        svg_dir = plot_layers(kicad_cli, board_path, tmp, tick)
        sizes = [(max(1, round((b.bbox[2] - b.bbox[0]) * PX_PER_MM)),
                  max(1, round((b.bbox[3] - b.bbox[1]) * PX_PER_MM))) for b in boards]
        # Layer by layer for all boards, so each layer's SVG is read once.
        coverages = layer_coverage(svg_dir, [b.bbox for b in boards], sizes, tick)
        for n, board in enumerate(boards):
            x0, y0, x1, y1 = board.bbox
            coverage = coverages[n]
            alpha = board.mask(sizes[n])
            for side, p in (("top", "F"), ("bottom", "B")):
                image = paint_side(
                    coverage[p + ".Cu"], coverage[p + ".Mask"], coverage[p + ".SilkS"], alpha,
                    colour(colours[p + ".Mask"], MASK_COLOURS, "green"),
                    colour(colours[p + ".SilkS"], SILK_COLOURS, "white"), finish, substrate)
                if side == "bottom":
                    image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                dpi = PX_PER_MM * 25.4
                image.save(outputs[n][side], optimize=True, dpi=(dpi, dpi))
                tick()
            coverages[n] = coverage = alpha = None
            results.append((outputs[n], (x1 - x0, y1 - y0)))

    return results


def run(command, what, tick):
    """Run kicad-cli quietly - it chatters about fonts and asserts - and only report what it said
    if it failed."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=flags)
        while process.poll() is None:
            tick()
            time.sleep(0.05)
        if process.returncode != 0:
            log.seek(0)
            raise ExportError("{} failed:\n{}".format(
                what, log.read().decode("utf-8", "replace").strip()[-2000:]))


class BoardShape:
    """One board: its bounding box in KiCad's page coordinates (mm, Y down) and the triangles of
    its top face (from the board-only STL), which together cover exactly the board, minus cutouts
    and pad holes. Vias are not cut in that body, and do not need to be: the pictures show them
    as copper, not as holes."""

    GRID_MM = 5.0

    def __init__(self, top):
        self.top = top
        xs = [v[0] for t in top for v in t]
        ys = [-v[1] for t in top for v in t]  # STL is Y up, KiCad Y down
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        self._grid = None

    def _cells(self):
        """Triangles by 5 mm cell of the bounding box, so a point is only tested against the
        few triangles around it."""
        if self._grid is None:
            self._grid = {}
            x0, y0 = self.bbox[0], self.bbox[1]
            for triangle in self.top:
                xs = [v[0] for v in triangle]
                ys = [-v[1] for v in triangle]
                for i in range(int((min(xs) - x0) // self.GRID_MM),
                               int((max(xs) - x0) // self.GRID_MM) + 1):
                    for j in range(int((min(ys) - y0) // self.GRID_MM),
                                   int((max(ys) - y0) // self.GRID_MM) + 1):
                        self._grid.setdefault((i, j), []).append(triangle)
        return self._grid

    def mask(self, size):
        x0, y0, x1, y1 = self.bbox
        sx, sy = size[0] / (x1 - x0), size[1] / (y1 - y0)
        mask = Image.new("L", size, 0)
        draw = ImageDraw.Draw(mask)
        for triangle in self.top:
            draw.polygon([((x - x0) * sx, (-y - y0) * sy) for x, y, _ in triangle], fill=255)
        return mask

    def contains(self, x, y):
        """Whether the point (mm, KiCad coordinates) is on this board's top face."""
        x0, y0, x1, y1 = self.bbox
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            return False
        cell = (int((x - x0) // self.GRID_MM), int((y - y0) // self.GRID_MM))
        for (ax, ay, _), (bx, by, _), (cx, cy, _) in self._cells().get(cell, ()):
            ay, by, cy = -ay, -by, -cy
            d1 = (x - bx) * (ay - by) - (ax - bx) * (y - by)
            d2 = (x - cx) * (by - cy) - (bx - cx) * (y - cy)
            d3 = (x - ax) * (cy - ay) - (cx - ax) * (y - ay)
            if not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0)):
                return True
        return False

    def distance(self, x, y, limit=float("inf")):
        """Distance from the point to this board's top face (0 on it). A point in a pad hole or
        a cutout is close to the board around it, unlike the board's bounding box, which can
        reach over a neighbouring board (an L-shaped board around a smaller one). Gives up and
        returns ``limit`` when the board is no closer than that."""
        x0, y0, x1, y1 = self.bbox
        if math.hypot(max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1)) >= limit:
            return limit
        if self.contains(x, y):
            return 0.0
        best = limit
        for triangle in self.top:
            corners = [(v[0], -v[1]) for v in triangle]
            xs, ys = [c[0] for c in corners], [c[1] for c in corners]
            if (min(xs) - best > x or max(xs) + best < x
                    or min(ys) - best > y or max(ys) + best < y):
                continue
            for (ax, ay), (bx, by) in zip(corners, corners[1:] + corners[:1]):
                dx, dy = bx - ax, by - ay
                length = dx * dx + dy * dy
                t = ((x - ax) * dx + (y - ay) * dy) / length if length else 0.0
                t = max(0.0, min(1.0, t))
                best = min(best, math.hypot(x - ax - t * dx, y - ay - t * dy))
        return best


def read_boards(stl_path):
    """The separate boards in a board-only STL: pieces of its top face that share no vertex.
    Numbered from the top of the sheet down, and left to right within a row of boards whose
    heights overlap."""
    triangles = read_stl(stl_path)
    if not triangles:
        raise ExportError("The board outline export came out empty - is Edge.Cuts closed?")
    top_z = max(v[2] for t in triangles for v in t[1:])
    top = [t[1:] for t in triangles
           if t[0][2] > 0.99 and min(v[2] for v in t[1:]) > top_z - 1e-3]

    parent = list(range(len(top)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = {}
    for i, triangle in enumerate(top):
        for v in triangle:
            key = (round(v[0], 4), round(v[1], 4))
            if key in first:
                a, b = find(i), find(first[key])
                if a != b:
                    parent[a] = b
            else:
                first[key] = i
    pieces = {}
    for i, triangle in enumerate(top):
        pieces.setdefault(find(i), []).append(triangle)
    boards = [BoardShape(p) for p in pieces.values()]

    boards.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
    rows = []
    for board in boards:
        if rows and board.bbox[1] < max(b.bbox[3] for b in rows[-1]):
            rows[-1].append(board)
        else:
            rows.append([board])
    return [board for row in rows for board in sorted(row, key=lambda b: b.bbox[0])]


def read_stl(path):
    """Triangles as (normal, a, b, c) tuples of (x, y, z), from an ASCII or binary STL."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:5] == b"solid" and b"facet" in data[:1000]:
        number = r"\s+([-+0-9.eE]+)"
        pattern = re.compile(("facet normal" + number * 3 + r"\s+outer loop"
                              + (r"\s+vertex" + number * 3) * 3).encode())
        triangles = []
        for match in pattern.finditer(data):
            values = [float(v) for v in match.groups()]
            triangles.append(tuple(tuple(values[i:i + 3]) for i in range(0, 12, 3)))
        return triangles
    count = struct.unpack_from("<I", data, 80)[0]
    return [tuple(tuple(struct.unpack_from("<3f", data, 84 + 50 * i + 12 * j)) for j in range(4))
            for i in range(count)]


def plot_layers(kicad_cli, board_path, tmp, tick):
    """Plot each layer black-on-white to SVG, in KiCad's own page coordinates (the same ones the
    STL is in). Returns the folder with the files."""
    svg_dir = os.path.join(tmp, "svg")
    run([kicad_cli, "pcb", "export", "svg", "--mode-multi", "--black-and-white",
         "--exclude-drawing-sheet", "--page-size-mode", "0", "--drill-shape-opt", "2",
         "--layers", ",".join(LAYERS), "--output", svg_dir, board_path], "layer plot", tick)
    return svg_dir


def layer_coverage(svg_dir, bboxes, sizes, tick):
    """Rasterise each plotted layer cropped to each of ``bboxes``, as how much of each pixel the
    layer covers (0-255). Returns one {layer: image} per box."""
    coverage = [{} for _ in bboxes]
    for layer in LAYERS:
        # kicad-cli names the files after the layer's long name: F.SilkS becomes F_Silkscreen.
        suffix = "-" + layer.replace(".", "_").replace("SilkS", "Silkscreen") + ".svg"
        name = next((n for n in os.listdir(svg_dir) if n.endswith(suffix)), None)
        if name is None:
            raise ExportError("kicad-cli did not plot " + layer)
        for n, (bbox, size) in enumerate(zip(bboxes, sizes)):
            coverage[n][layer] = svgraster.coverage(os.path.join(svg_dir, name), bbox, size)
            tick()
    return coverage


# Top-level items of a .kicad_pcb that can belong to one board. Of those, only footprints and the
# board outline matter to a board-and-parts STEP, so only they are sorted out; everything else
# stays in every copy, where the STEP export ignores it.
_COORDINATE = re.compile(r"\((?:xy|start|end|mid|center|at)\s+(-?[\d.]+)\s+(-?[\d.]+)")


def item_owners(board_text, boards):
    """For each footprint and board outline item in the file: its (start, end) in the text and
    the index of the board it belongs to."""
    owners = []
    for start, end in _top_level_items(board_text):
        item = board_text[start:end]
        head = re.match(r"\((\w+)", item).group(1)
        if head == "footprint":
            match = _COORDINATE.search(item)
            points = [(float(match.group(1)), float(match.group(2)))] if match else []
        elif '(layer "Edge.Cuts")' in item:
            points = [(float(x), float(y)) for x, y in _COORDINATE.findall(item)]
        else:
            continue
        if points:
            owners.append((start, end, _owner(points, boards)))
    return owners


def write_single_board(board_path, board_text, owners, index, tmp):
    """Write a copy of the board file holding only board ``index``'s outline and footprints
    (``owners`` from item_owners()), next to a copy of the project file, and return its path."""
    keep = []
    position = 0
    for start, end, owner in owners:
        if owner != index:
            keep.append(board_text[position:start])
            position = end
    keep.append(board_text[position:])
    stem = os.path.splitext(os.path.basename(board_path))[0]
    folder = os.path.join(tmp, "board-{}".format(index + 1))
    os.makedirs(folder)
    path = os.path.join(folder, stem + ".kicad_pcb")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(keep))
    project = os.path.splitext(board_path)[0] + ".kicad_pro"
    if os.path.exists(project):
        shutil.copy(project, os.path.join(folder, stem + ".kicad_pro"))
    return path


def _owner(points, boards):
    """The board most of ``points`` lie on, else the board nearest to them (a footprint's anchor
    can sit in one of its own pad holes, which is on no board at all)."""
    votes = [sum(1 for x, y in points if b.contains(x, y)) for b in boards]
    if max(votes):
        return votes.index(max(votes))
    best, owner = float("inf"), 0
    for n, board in enumerate(boards):
        for x, y in points:
            d = board.distance(x, y, best)
            if d < best:
                best, owner = d, n
    return owner


def _top_level_items(text):
    """(start, end) of each item directly inside the file's outer list, honouring quoted
    strings."""
    depth = 0
    start = None
    quoted = False
    escaped = False
    for i, c in enumerate(text):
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
                end = i + 1
                if end < len(text) and text[end] == "\n":
                    end += 1
                yield start, end
                start = None
            depth -= 1


def paint_side(copper, mask_open, silk, alpha, mask, silk_colour, finish, substrate):
    """Layer one face the way it is built: bare board with copper on it, the soldermask over both,
    substrate or plated finish where the mask is open, then silkscreen on top - except on exposed
    copper (pads and anything else plated), where the fab clips it. Silkscreen on bare board in a
    mask opening is still printed, so a board without soldermask (one big opening) keeps it.

    ``mask`` and ``silk_colour`` are (r, g, b, opacity). An opaque mask covers the copper, which
    only shows as plain lightening rather than a copper tint: pours cover most of a board, and
    tinting them turns a black board brown. A see-through mask is blended over the bare board and
    the copper by its opacity, so a fully transparent one shows them as they are."""
    rgb, opacity = mask[:3], mask[3]
    lighter = tuple(c + (255 - c) * 0.08 for c in rgb)
    mask_on_board = blend(substrate, rgb, opacity)
    mask_on_copper = blend(BARE_COPPER, lighter, opacity)
    covered = ImageChops.invert(mask_open)
    image = Image.new("RGB", alpha.size, mask_on_board)
    image.paste(mask_on_copper, mask=ImageChops.multiply(copper, covered))
    image.paste(substrate, mask=ImageChops.multiply(mask_open, ImageChops.invert(copper)))
    image.paste(finish, mask=ImageChops.multiply(mask_open, copper))
    exposed_copper = ImageChops.multiply(mask_open, copper)
    silk_mask = ImageChops.multiply(silk, ImageChops.invert(exposed_copper))
    if silk_colour[3] < 1:
        silk_mask = silk_mask.point(lambda v: round(v * silk_colour[3]))
    image.paste(silk_colour[:3], mask=silk_mask)
    image.putalpha(alpha)
    return image


def blend(below, above, opacity):
    """``above`` laid over ``below`` with the given opacity (0-1), as a whole-number colour."""
    return tuple(round(b + (a - b) * opacity) for b, a in zip(below, above))


def stackup_colours(board_text):
    """Read the mask and silk colour of each side, the colour of the (first) dielectric and the
    copper finish from the board's stackup."""
    stackup = board_text[board_text.find("(stackup"):] if "(stackup" in board_text else ""
    colours = {}
    for layer in ("F.SilkS", "F.Mask", "B.Mask", "B.SilkS"):
        match = re.search(r'\(layer "%s"(.*?)(?=\(layer "|\(copper_finish|$)' % re.escape(layer),
                          stackup, re.S)
        found = match and re.search(r'\(color "([^"]+)"\)', match.group(1))
        colours[layer] = found.group(1) if found else None
    dielectric = re.search(r'\(layer "dielectric \d+"(.*?)(?=\(layer "|\(copper_finish|$)',
                           stackup, re.S)
    found = dielectric and re.search(r'\(color "([^"]+)"\)', dielectric.group(1))
    colours["dielectric"] = found.group(1) if found else None
    finish = re.search(r'\(copper_finish "([^"]+)"\)', stackup)
    colours["finish"] = finish.group(1) if finish else None
    return colours


def colour(value, table, fallback, default=None):
    """A stackup colour as (r, g, b, opacity 0-1). KiCad writes custom colours as #RRGGBB or
    #RRGGBBAA; named ones are looked up in ``table`` and are opaque. Unknown names give
    ``table[fallback]``, or ``default`` when there is no fallback."""
    if value and value.startswith("#") and len(value) in (7, 9):
        try:
            rgb = tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
            opacity = int(value[7:9], 16) / 255 if len(value) == 9 else 1.0
            return rgb + (opacity,)
        except ValueError:
            pass
    rgb = table.get((value or "").lower()) or (table[fallback] if fallback else default)
    return tuple(rgb) + (1.0,)


def finish_colour(value):
    name = (value or "").lower()
    if any(word in name for word in ("gold", "enig", "enepig")):
        return FINISH_COLOURS["gold"]
    if "osp" in name or "copper" in name:
        return FINISH_COLOURS["copper"]
    return FINISH_COLOURS["silver"]


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: exporter.py BOARD.kicad_pcb [KICAD_CLI]")
    kicad_cli = sys.argv[2] if len(sys.argv) == 3 else shutil.which("kicad-cli")
    if not kicad_cli:
        sys.exit("kicad-cli not found - pass its path as the second argument")
    try:
        results = export(os.path.abspath(sys.argv[1]), kicad_cli)
    except ExportError as error:
        sys.exit(str(error))
    for n, (outputs, size) in enumerate(results):
        if len(results) > 1:
            print("Board {}:".format(n + 1))
        for path in outputs.values():
            print("  " + path)
        print("Board is {:g} x {:g} mm.".format(*size))


if __name__ == "__main__":
    main()
