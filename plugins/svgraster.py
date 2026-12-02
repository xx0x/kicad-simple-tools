"""Rasterise the layer SVGs kicad-cli writes, as how much of each pixel the layer covers.

The pictures used to come from kicad-cli's PDF plots, rasterised with pdfium. KiCad 10 writes the
text in those PDFs with an embedded font whose glyphs are placed wrongly for thick strokes: a 3 mm
bold label comes out about half a millimetre too high and visibly fatter. In the SVG plots text is
plain stroked lines with the right width, so this reads those instead.

It only handles what KiCad's SVG plotter writes, black-and-white: paths (lines, arcs and curves,
filled with the even-odd rule or stroked with round caps and joins), circles, and the other basic
shapes for good measure, under <g> groups carrying styles and transforms. Black paints the layer,
white clears it again (drill holes). The searchable text KiCad adds is invisible and is skipped.

Pillow draws without anti-aliasing, so each strip of the picture is drawn at several times the
resolution and scaled down. Strips keep the memory small on big boards.
"""

import functools
import math
import re
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageDraw

SUPERSAMPLE = 4
STRIP_ROWS = 256  # output rows drawn per pass

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_PATH_TOKEN = re.compile(r"[MmLlHhVvZzAaCcSsQqTt]|" + _NUMBER.pattern)
_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def coverage(svg_path, bbox, size):
    """Rasterise ``svg_path`` cropped to ``bbox`` (mm, KiCad page coordinates) into an "L" image
    of ``size`` pixels, 255 where the layer covers the whole pixel."""
    shapes = read_shapes(svg_path)
    x0, y0, x1, y1 = bbox
    width, height = size
    sx, sy = width / (x1 - x0), height / (y1 - y0)
    image = Image.new("L", size, 0)
    for top in range(0, height, STRIP_ROWS):
        rows = min(STRIP_ROWS, height - top)
        strip_y0 = y0 + top / sy
        strip_y1 = y0 + (top + rows) / sy
        strip = Image.new("L", (width * SUPERSAMPLE, rows * SUPERSAMPLE), 0)
        draw = ImageDraw.Draw(strip)
        k = (sx * SUPERSAMPLE, sy * SUPERSAMPLE)

        # Pillow puts pixel centres on whole coordinates, so a point in mm maps straight to
        # supersampled pixels; the reduce() below then averages whole output pixels.
        def to_px(point):
            return ((point[0] - x0) * k[0], (point[1] - strip_y0) * k[1])

        for shape in shapes:
            sb = shape.bbox
            if sb[3] < strip_y0 or sb[1] > strip_y1 or sb[2] < x0 or sb[0] > x1:
                continue
            shape.draw(strip, draw, to_px, k[0])
        image.paste(strip.reduce(SUPERSAMPLE), (0, top))
    return image


@functools.lru_cache(maxsize=1)
def read_shapes(svg_path):
    """Everything visible in the SVG, in drawing order, in millimetres."""
    tree = ET.parse(svg_path)
    root = tree.getroot()
    scale = _mm_per_unit(root)
    vb = [float(v) for v in _NUMBER.findall(root.get("viewBox", "0 0 1 1"))]
    base = (scale, 0.0, 0.0, scale, -vb[0] * scale, -vb[1] * scale)
    shapes = []
    _walk(root, {"fill": "#000000", "stroke": "none", "stroke-width": "1"}, base, shapes)
    return shapes


def _mm_per_unit(root):
    width = root.get("width", "")
    vb = _NUMBER.findall(root.get("viewBox", ""))
    if width.endswith("mm") and len(vb) == 4 and float(vb[2]):
        return float(width[:-2]) / float(vb[2])
    if width.endswith("in") and len(vb) == 4 and float(vb[2]):
        return float(width[:-2]) * 25.4 / float(vb[2])
    return 1.0


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _walk(element, style, matrix, shapes):
    tag = _local(element.tag)
    if tag in ("text", "title", "desc", "defs", "metadata", "style"):
        return
    if element.get("opacity") is not None and float(element.get("opacity")) == 0:
        return
    style = dict(style)
    for name in ("fill", "stroke", "stroke-width"):
        if element.get(name) is not None:
            style[name] = element.get(name)
    for item in (element.get("style") or "").split(";"):
        if ":" in item:
            name, value = item.split(":", 1)
            style[name.strip()] = value.strip()
    if element.get("transform"):
        matrix = _multiply(matrix, _parse_transform(element.get("transform")))

    subpaths = None
    if tag == "path":
        subpaths = _parse_path(element.get("d", ""))
    elif tag == "circle" or tag == "ellipse":
        cx, cy = float(element.get("cx", 0)), float(element.get("cy", 0))
        rx = float(element.get("r", element.get("rx", 0)))
        ry = float(element.get("r", element.get("ry", 0)))
        if rx > 0 and ry > 0:
            _add_circle(shapes, style, matrix, cx, cy, rx, ry)
    elif tag == "rect":
        x, y = float(element.get("x", 0)), float(element.get("y", 0))
        w, h = float(element.get("width", 0)), float(element.get("height", 0))
        subpaths = [([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], True)]
    elif tag == "line":
        subpaths = [([(float(element.get("x1", 0)), float(element.get("y1", 0))),
                      (float(element.get("x2", 0)), float(element.get("y2", 0)))], False)]
    elif tag in ("polyline", "polygon"):
        values = [float(v) for v in _NUMBER.findall(element.get("points", ""))]
        points = list(zip(values[0::2], values[1::2]))
        subpaths = [(points, tag == "polygon")]
    if subpaths:
        _add_path(shapes, style, matrix, subpaths)

    for child in element:
        _walk(child, style, matrix, shapes)


def _paint(value):
    """255 for a dark colour (paints the layer), 0 for a light one (clears it), None for none."""
    value = (value or "").strip().lower()
    if not value or value == "none" or value.startswith("url("):
        return None
    if value.startswith("#"):
        digits = value[1:]
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        try:
            r, g, b = (int(digits[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return 255
        return 255 if (r * 299 + g * 587 + b * 114) / 1000 < 128 else 0
    return 0 if value == "white" else 255


def _stroke_width(style, matrix):
    width = float(_NUMBER.findall(style.get("stroke-width", "1"))[0])
    return width * math.sqrt(abs(matrix[0] * matrix[3] - matrix[1] * matrix[2]))


def _add_path(shapes, style, matrix, subpaths):
    points = [([_apply(matrix, p) for p in pts], closed) for pts, closed in subpaths if pts]
    fill, stroke = _paint(style.get("fill")), _paint(style.get("stroke"))
    if fill is not None:
        closed = [pts for pts, _ in points if len(pts) >= 3]
        if closed:
            shapes.append(Fill(closed, fill))
    if stroke is not None:
        width = _stroke_width(style, matrix)
        if width > 0:
            shapes.append(Stroke(points, width, stroke))


def _add_circle(shapes, style, matrix, cx, cy, rx, ry):
    centre = _apply(matrix, (cx, cy))
    k = math.sqrt(abs(matrix[0] * matrix[3] - matrix[1] * matrix[2]))
    rx, ry = rx * k, ry * k
    fill, stroke = _paint(style.get("fill")), _paint(style.get("stroke"))
    if fill is not None:
        shapes.append(Circle(centre, rx, ry, 0, fill))
    if stroke is not None:
        width = _stroke_width(style, matrix)
        if width > 0:
            shapes.append(Circle(centre, rx, ry, width, stroke))


class Fill:
    """Closed subpaths filled with the even-odd rule."""

    def __init__(self, subpaths, value):
        self.subpaths = subpaths
        self.value = value
        xs = [p[0] for pts in subpaths for p in pts]
        ys = [p[1] for pts in subpaths for p in pts]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))

    def draw(self, image, draw, to_px, scale):
        if len(self.subpaths) == 1:
            draw.polygon([to_px(p) for p in self.subpaths[0]], fill=self.value)
            return
        box = _pixel_box(image, to_px, self.bbox)
        if box is None:
            return
        left, top, right, bottom = box
        size = (right - left, bottom - top)
        mask = Image.new("1", size, 0)
        for pts in self.subpaths:
            single = Image.new("1", size, 0)
            ImageDraw.Draw(single).polygon(
                [(x - left, y - top) for x, y in (to_px(p) for p in pts)], fill=1)
            mask = ImageChops.logical_xor(mask, single)
        image.paste(self.value, (left, top), mask=mask)


class Stroke:
    """Open or closed polylines with round caps and joins."""

    def __init__(self, subpaths, width, value):
        self.subpaths = subpaths
        self.width = width
        self.value = value
        r = width / 2
        xs = [p[0] for pts, _ in subpaths for p in pts]
        ys = [p[1] for pts, _ in subpaths for p in pts]
        self.bbox = (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)

    def draw(self, image, draw, to_px, scale):
        r = self.width / 2 * scale
        for pts, closed in self.subpaths:
            px = [to_px(p) for p in pts]
            if closed and len(px) > 1 and px[0] != px[-1]:
                px.append(px[0])
            for (ax, ay), (bx, by) in zip(px, px[1:]):
                length = math.hypot(bx - ax, by - ay)
                if length > 0:
                    nx, ny = -(by - ay) / length * r, (bx - ax) / length * r
                    draw.polygon([(ax + nx, ay + ny), (bx + nx, by + ny),
                                  (bx - nx, by - ny), (ax - nx, ay - ny)], fill=self.value)
            for x, y in px:
                draw.ellipse((x - r, y - r, x + r, y + r), fill=self.value)


class Circle:
    """A filled circle (``width`` 0) or a ring stroked ``width`` wide."""

    def __init__(self, centre, rx, ry, width, value):
        self.centre, self.rx, self.ry, self.width, self.value = centre, rx, ry, width, value
        h = width / 2
        self.bbox = (centre[0] - rx - h, centre[1] - ry - h, centre[0] + rx + h,
                     centre[1] + ry + h)

    def draw(self, image, draw, to_px, scale):
        x, y = to_px(self.centre)
        rx, ry = self.rx * scale, self.ry * scale
        if not self.width:
            draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=self.value)
            return
        h = self.width / 2 * scale
        box = _pixel_box(image, to_px, self.bbox)
        if box is None:
            return
        left, top, right, bottom = box
        x, y = x - left, y - top
        mask = Image.new("L", (right - left, bottom - top), 0)
        ring = ImageDraw.Draw(mask)
        ring.ellipse((x - rx - h, y - ry - h, x + rx + h, y + ry + h), fill=255)
        if rx > h and ry > h:
            ring.ellipse((x - rx + h, y - ry + h, x + rx - h, y + ry - h), fill=0)
        image.paste(self.value, (left, top), mask=mask)


def _pixel_box(image, to_px, bbox):
    """The part of ``image`` (whole pixels, with a margin) that a shape's bbox in mm covers, or
    None when it is outside."""
    ax, ay = to_px((bbox[0], bbox[1]))
    bx, by = to_px((bbox[2], bbox[3]))
    left, top = max(0, int(math.floor(min(ax, bx))) - 2), max(0, int(math.floor(min(ay, by))) - 2)
    right = min(image.size[0], int(math.ceil(max(ax, bx))) + 3)
    bottom = min(image.size[1], int(math.ceil(max(ay, by))) + 3)
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _parse_transform(text):
    matrix = _IDENTITY
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text):
        v = [float(a) for a in _NUMBER.findall(args)]
        if name == "matrix" and len(v) == 6:
            m = tuple(v)
        elif name == "translate" and v:
            m = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
        elif name == "scale" and v:
            m = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate" and v:
            a = math.radians(v[0])
            c, s = math.cos(a), math.sin(a)
            m = (c, s, -s, c, 0, 0)
            if len(v) == 3:
                m = _multiply(_multiply((1, 0, 0, 1, v[1], v[2]), m), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "skewX" and v:
            m = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == "skewY" and v:
            m = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        else:
            continue
        matrix = _multiply(matrix, m)
    return matrix


def _multiply(m, n):
    """The SVG matrix ``m`` followed by ``n`` (n is applied to the point first)."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2,
            a * e2 + c * f2 + e, b * e2 + d * f2 + f)


def _apply(m, point):
    x, y = point
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _parse_path(d):
    """Subpaths as (points, closed), with arcs and curves flattened."""
    tokens = _PATH_TOKEN.findall(d)
    subpaths, points = [], []
    x = y = start_x = start_y = 0.0
    last_control = None
    command = None
    i = 0

    def number():
        nonlocal i
        value = float(tokens[i])
        i += 1
        return value

    def finish(closed):
        nonlocal points
        if points:
            subpaths.append((points, closed))
        points = []

    while i < len(tokens):
        if tokens[i].isalpha():
            command = tokens[i]
            i += 1
            if command in "Zz":
                if points:
                    finish(True)
                x, y = start_x, start_y
                last_control = None
                continue
        elif command is None:
            break
        relative = command.islower()
        op = command.upper()
        dx, dy = (x, y) if relative else (0.0, 0.0)
        try:
            if op == "M":
                finish(False)
                x, y = number() + dx, number() + dy
                start_x, start_y = x, y
                points = [(x, y)]
                command = "l" if relative else "L"
                last_control = None
            elif op == "L":
                x, y = number() + dx, number() + dy
                points.append((x, y))
                last_control = None
            elif op == "H":
                x = number() + dx
                points.append((x, y))
                last_control = None
            elif op == "V":
                y = number() + dy
                points.append((x, y))
                last_control = None
            elif op == "A":
                rx, ry, rotation = number(), number(), number()
                large, sweep = number(), number()
                nx, ny = number() + dx, number() + dy
                if not points:
                    points = [(x, y)]
                points.extend(_arc(x, y, rx, ry, rotation, large != 0, sweep != 0, nx, ny))
                x, y = nx, ny
                last_control = None
            elif op in "CS":
                if op == "C":
                    c1 = (number() + dx, number() + dy)
                else:
                    c1 = (2 * x - last_control[0], 2 * y - last_control[1]) if last_control \
                        else (x, y)
                c2 = (number() + dx, number() + dy)
                end = (number() + dx, number() + dy)
                if not points:
                    points = [(x, y)]
                points.extend(_bezier([(x, y), c1, c2, end]))
                last_control = c2
                x, y = end
            elif op in "QT":
                if op == "Q":
                    c1 = (number() + dx, number() + dy)
                else:
                    c1 = (2 * x - last_control[0], 2 * y - last_control[1]) if last_control \
                        else (x, y)
                end = (number() + dx, number() + dy)
                if not points:
                    points = [(x, y)]
                points.extend(_bezier([(x, y), c1, end]))
                last_control = c1
                x, y = end
            else:
                i += 1
        except (IndexError, ValueError):
            break
    finish(False)
    return subpaths


def _bezier(control, steps=16):
    out = []
    n = len(control) - 1
    for k in range(1, steps + 1):
        t = k / steps
        pts = list(control)
        for level in range(n):
            pts = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1])
                   for a, b in zip(pts, pts[1:])]
        out.append(pts[0])
    return out


def _arc(x1, y1, rx, ry, rotation, large, sweep, x2, y2):
    """Points along an SVG elliptical arc (endpoint parametrisation), without the start point."""
    if rx == 0 or ry == 0 or (x1, y1) == (x2, y2):
        return [(x2, y2)]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(rotation)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    hx, hy = (x1 - x2) / 2, (y1 - y2) / 2
    xp = cos_p * hx + sin_p * hy
    yp = -sin_p * hx + cos_p * hy
    lam = (xp / rx) ** 2 + (yp / ry) ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp
    den = rx * rx * yp * yp + ry * ry * xp * xp
    coef = math.sqrt(max(num, 0) / den) if den else 0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * yp / ry, -coef * ry * xp / rx
    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) / 2
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) / 2

    def angle(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    theta1 = angle(1, 0, (xp - cxp) / rx, (yp - cyp) / ry)
    delta = angle((xp - cxp) / rx, (yp - cyp) / ry, (-xp - cxp) / rx, (-yp - cyp) / ry)
    if not sweep and delta > 0:
        delta -= 2 * math.pi
    elif sweep and delta < 0:
        delta += 2 * math.pi
    # About one point per 2 degrees on small arcs, finer on large ones.
    steps = max(4, int(abs(delta) / math.radians(2) * max(1, max(rx, ry) / 5)))
    steps = min(steps, 720)
    out = []
    for k in range(1, steps + 1):
        t = theta1 + delta * k / steps
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        out.append((cos_p * ex - sin_p * ey + cx, sin_p * ex + cos_p * ey + cy))
    out[-1] = (x2, y2)
    return out
