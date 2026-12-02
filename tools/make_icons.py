"""Draw the plugins' icons: each toolbar button at 24 and 48 px for light and dark themes, and the
64 px package icon the Plugin and Content Manager shows.

- Simple STEP: an isometric board with one part on it - the STEP it exports.
- Simple Gerbers: three boards seen from above, numbered I, II and III by their copper traces -
  the several boards it splits a file into. Flat, because gerbers are 2D.

Drawn 8x larger and scaled down, so the small sizes stay smooth. Needs Pillow; run from anywhere.
"""

import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUPERSAMPLE = 8

BOARD_TOP = (58, 138, 74)
BOARD_SIDE = (36, 96, 58)
PART_TOP = (226, 226, 226)
PART_LEFT = (160, 160, 160)
PART_RIGHT = (190, 190, 190)


def iso(cx, cy, w, h, lift):
    """An isometric box's top face and two visible sides, centred at (cx, cy), in unit space."""
    top = [(cx - w, cy), (cx, cy - h), (cx + w, cy), (cx, cy + h)]
    left = [(cx - w, cy), (cx, cy + h), (cx, cy + h + lift), (cx - w, cy + lift)]
    right = [(cx, cy + h), (cx + w, cy), (cx + w, cy + lift), (cx, cy + h + lift)]
    return top, left, right


COPPER = (214, 140, 72)


# Simple Gerbers: each board as (x0, y0, x1, y1), the x of each stroke of its numeral, and where
# the strokes start and end, all as fractions of the board.
BOARDS = [
    ((0.06, 0.06, 0.36, 0.94), [0.5], 0.12, 0.88),
    ((0.42, 0.06, 0.94, 0.53), [0.31, 0.69], 0.2, 0.8),
    ((0.42, 0.59, 0.94, 0.94), [0.2, 0.5, 0.8], 0.24, 0.76),
]
TRACE = 0.075


def draw_step(size, outline):
    big = size * SUPERSAMPLE
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    # A thinner outline at toolbar size, where the thick one swallows the part.
    width = max(1, round(big / (32 if size <= 24 else 22)))

    def shape(points, fill):
        points = [(x * big, y * big) for x, y in points]
        pen.polygon(points, fill=fill)
        pen.line(points + points[:1], fill=outline, width=width, joint="curve")

    top, left, right = iso(0.5, 0.58, 0.44, 0.24, 0.12)
    shape(left, BOARD_SIDE)
    shape(right, BOARD_SIDE)
    shape(top, BOARD_TOP)
    top, left, right = iso(0.5, 0.40, 0.2, 0.11, 0.16)
    shape(left, PART_LEFT)
    shape(right, PART_RIGHT)
    shape(top, PART_TOP)
    return image.resize((size, size), Image.LANCZOS)


def draw_gerbers(size, outline):
    big = size * SUPERSAMPLE
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    width = max(1, round(big / (32 if size <= 24 else 22)))
    trace, cap = round(TRACE * big), TRACE * big / 2

    for (x0, y0, x1, y1), strokes, top, bottom in BOARDS:
        pen.rounded_rectangle([x0 * big, y0 * big, x1 * big, y1 * big], radius=0.03 * big,
                              fill=BOARD_TOP, outline=outline, width=width)
        for x in strokes:
            x = (x0 + (x1 - x0) * x) * big
            ends = [(x, (y0 + (y1 - y0) * y) * big) for y in (top, bottom)]
            pen.line(ends, fill=COPPER, width=trace)
            for ex, ey in ends:
                pen.ellipse([ex - cap, ey - cap, ex + cap, ey + cap], fill=COPPER)
    return image.resize((size, size), Image.LANCZOS)


def main():
    for package, draw in (("simple-step", draw_step), ("simple-gerbers", draw_gerbers)):
        icons = os.path.join(ROOT, package, "plugins", "icons")
        os.makedirs(icons, exist_ok=True)
        for theme, outline in (("light", (40, 40, 40)), ("dark", (225, 225, 225))):
            draw(24, outline).save(os.path.join(icons, "icon-{}.png".format(theme)))
            draw(48, outline).save(os.path.join(icons, "icon-{}@2x.png".format(theme)))
        os.makedirs(os.path.join(ROOT, package, "resources"), exist_ok=True)
        draw(64, (40, 40, 40)).save(os.path.join(ROOT, package, "resources", "icon.png"))


if __name__ == "__main__":
    main()
