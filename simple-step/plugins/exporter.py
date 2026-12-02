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

import os
import re
import shutil
import sys
import tempfile

from PIL import Image, ImageChops

try:
    import boards
except ImportError:  # a working copy: the shared code is in common/, two folders up
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..",
                                    "common"))
    import boards
import svgraster
from boards import ExportError, run  # noqa: F401 - ExportError is part of this module's API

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
        found = boards.find_boards(kicad_cli, board_path, tmp, tick)
        several = len(found) > 1
        plan(2 + len(found))
        outputs = [output_paths(board_path, n + 1 if several else None)
                   for n in range(len(found))]

        owners = boards.item_owners(board_text, found) if several else None
        for n, board in enumerate(found):
            say("Exporting the STEP (board and parts only){}...".format(
                " of board {} of {}".format(n + 1, len(found)) if several else ""))
            x0, y0, x1, y1 = board.bbox
            centre = "{:.4f}x{:.4f}mm".format((x0 + x1) / 2, (y0 + y1) / 2)
            source = board_path
            extra = []
            if several:
                source = boards.write_single_board(board_path, board_text, owners, n,
                                                   os.path.join(tmp, "board-{}".format(n + 1)))
                extra = ["--define-var", "KIPRJMOD=" + os.path.dirname(board_path)]
            run([kicad_cli, "pcb", "export", "step", "--force", "--user-origin", centre]
                + extra + ["--output", outputs[n]["step"], source], "STEP export", tick)

        colours = stackup_colours(board_text)
        finish = finish_colour(colours["finish"])
        substrate = colour(colours["dielectric"], {}, None, SUBSTRATE)[:3]
        say("Drawing both sides{}...".format(" of every board" if several else ""))
        svg_dir = plot_layers(kicad_cli, board_path, tmp, tick)
        sizes = [(max(1, round((b.bbox[2] - b.bbox[0]) * PX_PER_MM)),
                  max(1, round((b.bbox[3] - b.bbox[1]) * PX_PER_MM))) for b in found]
        # Layer by layer for all boards, so each layer's SVG is read once.
        coverages = layer_coverage(svg_dir, [b.bbox for b in found], sizes, tick)
        for n, board in enumerate(found):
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
