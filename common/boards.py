"""Shared by the Simple tools: kicad-cli, finding the separate boards in a .kicad_pcb, and
writing a copy of the file that keeps only one of them.

A .kicad_pcb can hold several boards side by side, each with its own closed outline on
Edge.Cuts. They are found in a board-only STL export: separate pieces of its top face are
separate boards. They are numbered from the top of the sheet down, and left to right within a row
of boards whose heights overlap.

The plugins copy this file into their own folder when the packages are built; while developing
they import it from ``common/`` through the fallback at the top of each plugin module.
"""

import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time


class ExportError(Exception):
    pass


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
        """The board as an "L" picture of ``size`` pixels covering its bounding box."""
        from PIL import Image, ImageDraw  # only Simple STEP draws, and has Pillow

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

    def overlaps(self, polygon):
        """Whether a polygon (list of points, mm) covers any part of this board's top face."""
        xs, ys = [p[0] for p in polygon], [p[1] for p in polygon]
        px0, py0, px1, py1 = min(xs), min(ys), max(xs), max(ys)
        x0, y0, x1, y1 = self.bbox
        if px1 < x0 or px0 > x1 or py1 < y0 or py0 > y1:
            return False
        if any(self.contains(x, y) for x, y in polygon):
            return True
        edges = list(zip(polygon, polygon[1:] + polygon[:1]))
        cells = self._cells()
        i0, i1 = int((max(px0, x0) - x0) // self.GRID_MM), int((min(px1, x1) - x0) // self.GRID_MM)
        j0, j1 = int((max(py0, y0) - y0) // self.GRID_MM), int((min(py1, y1) - y0) // self.GRID_MM)
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                for triangle in cells.get((i, j), ()):
                    corners = [(v[0], -v[1]) for v in triangle]
                    if any(_inside(c, polygon) for c in corners):
                        return True
                    for a, b in zip(corners, corners[1:] + corners[:1]):
                        if any(_crosses(a, b, c, d) for c, d in edges):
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


def _inside(point, polygon):
    """Even-odd point in polygon test."""
    x, y = point
    inside = False
    for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1]):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _crosses(a, b, c, d):
    """Whether segments ab and cd properly cross."""
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (side(a, b, c) * side(a, b, d) < 0) and (side(c, d, a) * side(c, d, b) < 0)


def find_boards(kicad_cli, board_path, tmp, tick=lambda: None):
    """The separate boards in ``board_path``, numbered, from a board-only STL export."""
    stl = os.path.join(tmp, "board.stl")
    run([kicad_cli, "pcb", "export", "stl", "--board-only", "--force", "--output", stl,
         board_path], "board outline export", tick)
    return read_boards(stl)


# ---------------------------------------------------------------- which board an item is on

_COORDINATE = re.compile(r"\((?:xy|start|end|mid|center|at)\s+(-?[\d.]+)\s+(-?[\d.]+)")
_XY = re.compile(r"\(xy\s+(-?[\d.]+)\s+(-?[\d.]+)")
# Board-level items that are drawn on the board: everything that can belong to one of the boards.
_DRAWN = ("footprint", "segment", "arc", "via", "zone", "gr_line", "gr_arc", "gr_circle",
          "gr_rect", "gr_poly", "gr_curve", "gr_bbox", "gr_text", "gr_text_box", "dimension",
          "image", "target", "table", "barcode")


def item_owners(board_text, boards, everything=False):
    """For each item in the file that belongs to one board or a few: its (start, end) in the text
    and the set of board indexes it belongs to.

    By default only footprints and the board outline are sorted out - all a board-and-parts STEP
    needs; everything else stays in every copy, where the STEP export ignores it. With
    ``everything``, every drawn item is: footprints, tracks and vias go to the one board they are
    on, outline items too; filled shapes and zones go to every board they reach into (a
    soldermask opening drawn over two boards is needed on both); other graphics and text to the
    boards their points are on.
    """
    owners = []
    for start, end in top_level_items(board_text):
        item = board_text[start:end]
        head = re.match(r"\((\w+)", item).group(1)
        if head == "footprint":
            match = _COORDINATE.search(item)
            points = [(float(match.group(1)), float(match.group(2)))] if match else []
            if points:
                owners.append((start, end, {_owner(points, boards)}))
            continue
        if '(layer "Edge.Cuts")' in item:
            points = [(float(x), float(y)) for x, y in _COORDINATE.findall(item)]
            if points:
                owners.append((start, end, {_owner(points, boards)}))
            continue
        if not everything or head not in _DRAWN:
            continue
        points = [(float(x), float(y)) for x, y in _COORDINATE.findall(item)]
        if not points:
            continue
        if head in ("segment", "arc", "via"):
            owners.append((start, end, {_owner(points, boards)}))
            continue
        area = _filled_area(head, item)
        found = set()
        if area:
            found = {n for n, b in enumerate(boards) if b.overlaps(area)}
        else:
            found = {n for n, b in enumerate(boards) if any(b.contains(x, y) for x, y in points)}
        owners.append((start, end, found or {_owner(points, boards)}))
    return owners


def _filled_area(head, item):
    """The outline (list of points) of a zone or a filled shape, else None."""
    if head == "zone":
        polygon = item.find("(polygon")
        if polygon < 0:
            return None
        end = item.find("(filled_polygon", polygon)
        points = [(float(x), float(y)) for x, y in _XY.findall(item[polygon:end if end > 0
                                                                        else len(item)])]
        return points if len(points) >= 3 else None
    filled = re.search(r"\(fill\s+(yes|solid)\)", item)
    if not filled:
        return None
    if head == "gr_rect":
        start = re.search(r"\(start\s+(-?[\d.]+)\s+(-?[\d.]+)", item)
        end = re.search(r"\(end\s+(-?[\d.]+)\s+(-?[\d.]+)", item)
        (x0, y0), (x1, y1) = [(float(m.group(1)), float(m.group(2))) for m in (start, end)]
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if head == "gr_poly":
        points = [(float(x), float(y)) for x, y in _XY.findall(item)]
        return points if len(points) >= 3 else None
    if head == "gr_circle":
        centre = re.search(r"\(center\s+(-?[\d.]+)\s+(-?[\d.]+)", item)
        rim = re.search(r"\(end\s+(-?[\d.]+)\s+(-?[\d.]+)", item)
        cx, cy = float(centre.group(1)), float(centre.group(2))
        r = math.hypot(float(rim.group(1)) - cx, float(rim.group(2)) - cy)
        return [(cx + r * math.cos(a * math.pi / 32), cy + r * math.sin(a * math.pi / 32))
                for a in range(64)]
    return None


def item_layers(item):
    """The layers a top-level item is on, from its own (layer ...) or (layers ...)."""
    head = re.search(r'\((layers?)\s+((?:"[^"]*"\s*)+)\)', item)
    if not head:
        return []
    return re.findall(r'"([^"]*)"', head.group(2))


def write_board_copy(board_path, board_text, drop, folder):
    """Write ``board_text`` without the (start, end) ranges in ``drop`` as a .kicad_pcb with the
    original's name in ``folder``, next to a copy of the project file, and return its path."""
    keep = []
    position = 0
    for start, end in sorted(drop):
        keep.append(board_text[position:start])
        position = end
    keep.append(board_text[position:])
    stem = os.path.splitext(os.path.basename(board_path))[0]
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, stem + ".kicad_pcb")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(keep))
    project = os.path.splitext(board_path)[0] + ".kicad_pro"
    if os.path.exists(project):
        shutil.copy(project, os.path.join(folder, stem + ".kicad_pro"))
    return path


def write_single_board(board_path, board_text, owners, index, folder):
    """Write a copy of the board file holding only what belongs to board ``index`` (``owners``
    from item_owners()), and return its path."""
    drop = [(start, end) for start, end, found in owners if index not in found]
    return write_board_copy(board_path, board_text, drop, folder)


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


def top_level_items(text):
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
