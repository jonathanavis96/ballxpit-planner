#!/usr/bin/env python3
"""The site's and the helper's mark, drawn as pixel art for each grid size, and every file made from it.

    python3 web/app/scripts/brand-art.py [--preview DIR]

The mark: a gold ball over the pit, on the bounce that sent it there (a dotted path off a house on the town's ledge).
Our own art, drawn here on a pixel grid: none of the game's logo, sprites or screenshots.

Each grid size (16, 24, 32) is drawn at its own size, so every pixel lands on a pixel; larger files are whole-number
enlargements of the 32 grid (nearest neighbour), so the art stays crisp. Writes:
  web/app/public/favicon.svg            the 16 grid as rectangles (sharp at 16 and 32 px tabs)
  web/app/public/favicon.ico            16, 32, 48
  web/app/public/favicon-{16,32,48}.png
  web/app/public/apple-touch-icon.png   180, opaque (iOS rounds the corners itself)
  web/app/public/icon-{192,512}.png     the web manifest's icons
  packaging/helper.ico                  the .exe and the tray: 16, 20, 24, 32, 40, 48, 64, 256
  packaging/helper-connected.ico        the tray while the planner is connected (a green dot)
  packaging/helper-busy.ico             the tray while a job runs (an ember dot)
Needs Pillow. The output is the same on every run.
"""
import argparse
import math
import os

from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PUBLIC = os.path.join(ROOT, "web", "app", "public")
PACKAGING = os.path.join(ROOT, "packaging")

# DESIGN.md's pit, gold and bone, with the in-between shades the pixels need
PAL = {
    "o": (122, 92, 58),     # the tile's rim: reads on a dark tab bar
    "a": (46, 35, 24),      # sky over the town, lit from above
    "A": (37, 28, 19),
    "b": (29, 22, 15),      # lower sky
    "g": (170, 128, 74),    # the ledge's lit top
    "d": (99, 70, 43),      # dirt
    "e": (64, 45, 28),      # dark dirt, the pit's walls
    "h": (12, 9, 6),        # the pit
    "H": (22, 16, 11),
    "Y": (255, 211, 107),   # gold-2
    "W": (233, 184, 75),    # gold
    "w": (176, 122, 34),    # gold in shade
    "v": (102, 66, 14),     # the ball's dark edge
    "L": (255, 246, 220),   # the ball's shine
    "t": (241, 230, 204),   # bone: the path out
    "T": (163, 146, 122),   # bone-3: the path in
    "R": (207, 91, 62),     # the house's roof
    "r": (126, 47, 34),
    "B": (241, 230, 204),   # the house's wall
    "b2": (180, 166, 136),
    "k": (36, 26, 18),      # the house's door
}
DOT = {"connected": (149, 212, 127), "busy": (255, 124, 72)}   # DESIGN.md ok, ember
DOT_EDGE = (14, 10, 7)


def blank(n):
    return [[None] * n for _ in range(n)]


def put(g, x, y, c):
    n = len(g)
    if 0 <= x < n and 0 <= y < n and g[y][x] is not None:
        g[y][x] = c


def draw(n):
    """The mark on an n x n grid: a list of rows of palette keys (None: clear)."""
    g = blank(n)
    rad = {16: 3, 24: 4, 32: 5}[n]
    # the tile: a rounded square with a 1 px rim
    for y in range(n):
        for x in range(n):
            dx = max(rad - x - 0.5, x + 0.5 - (n - rad), 0)
            dy = max(rad - y - 0.5, y + 0.5 - (n - rad), 0)
            d = math.hypot(dx, dy)
            if d > rad:
                continue
            g[y][x] = "o" if d > rad - 1 or x in (0, n - 1) or y in (0, n - 1) else (
                "a" if y < n * 0.3 else "A" if y < n * 0.5 else "b")
    gy = {16: 11, 24: 17, 32: 22}[n]          # the ledge's top row
    p0, p1 = {16: (6, 10), 24: (9, 15), 32: (12, 20)}[n]   # the pit's columns, inclusive
    for y in range(gy, n - 1):
        for x in range(1, n - 1):
            if g[y][x] in (None, "o"):
                continue
            if p0 <= x <= p1:
                g[y][x] = "e" if y == gy and x in (p0, p1) else ("H" if y < gy + 2 else "h")
            elif y == gy:
                g[y][x] = "g"
            else:
                g[y][x] = "e" if x in (p0 - 1, p1 + 1) or y >= n - 3 else "d"
    # a house on the left ledge (24 and 32): the ball came off its roof
    if n >= 24:
        hx0, hx1 = 2, p0 - 3 if n == 24 else p0 - 3
        wall_top = gy - (3 if n == 24 else 4)
        for y in range(wall_top, gy):
            for x in range(hx0, hx1 + 1):
                put(g, x, y, "B" if x < hx1 else "b2")
        door = (hx0 + hx1) // 2
        for y in range(gy - (2 if n == 32 else 1), gy):
            put(g, door, y, "k")
        roof_h = 3 if n == 24 else 4
        for i in range(roof_h):
            y = wall_top - 1 - i
            for x in range(hx0 - 1 + i, hx1 + 2 - i):
                put(g, x, y, "R" if x < (hx0 + hx1 + 1) / 2 + 1 else "r")
        bounce = ((hx0 + hx1) // 2 + 1, wall_top - roof_h)
    else:
        bounce = (p0 - 2, gy - 1)
    # the ball, over the pit
    cx, cy, r = {16: (11.0, 5.0, 3.1), 24: (16.5, 7.5, 4.6), 32: (22.0, 10.0, 6.1)}[n]
    ball = []
    for y in range(n):
        for x in range(n):
            dx, dy = x + 0.5 - cx, y + 0.5 - cy
            if dx * dx + dy * dy <= r * r:
                ball.append((x, y, dx, dy))
    for x, y, dx, dy in ball:
        d = math.hypot(dx, dy) / r
        lit = (-dx - dy) / (r * 1.41)   # light from the top left
        if d > 0.86 and lit < -0.1:
            c = "v"
        elif lit > 0.25:
            c = "Y"
        elif lit > -0.35:
            c = "W"
        else:
            c = "w"
        put(g, x, y, c)
    sx, sy = int(cx - r * 0.45), int(cy - r * 0.5)   # the shine
    put(g, sx, sy, "L")
    if n >= 24:
        put(g, sx + 1, sy, "L")
        put(g, sx, sy + 1, "L")
    # the path: down onto the roof (dim), off it and up to the ball (bright): dots about every other pixel
    bx, by = bounce
    ex, ey = cx - r * 0.9, cy + r * 0.25

    def dots(curve, gap, colour):
        last = None
        for i in range(0, 201):
            x, y = curve(i / 200)
            if last is None or math.hypot(x - last[0], y - last[1]) >= gap:
                if g[int(y)][int(x)] in ("a", "A", "b"):
                    put(g, int(x), int(y), colour)
                last = (x, y)

    if n == 16:   # drawn by hand: a V off the ledge's edge into the ball
        for x, y in ((1, 3), (2, 5), (3, 7)):
            put(g, x, y, "T")
        for x, y in ((5, 8), (6, 6)):
            put(g, x, y, "t")
        bx, by = 4, 9
    else:
        sx0, sy0 = bx - n * 0.16, 2.5
        dots(lambda s: (sx0 + (bx + 0.5 - sx0) * s * 0.85, sy0 + (by - 1.5 - sy0) * s * 0.85), 2.2, "T")
        qx, qy = bx + (ex - bx) * 0.35, ey - n * 0.22
        dots(lambda s: ((1 - s) ** 2 * (bx + 0.5) + 2 * (1 - s) * s * qx + s * s * ex,
                        (1 - s) ** 2 * (by - 0.5) + 2 * (1 - s) * s * qy + s * s * ey) if s > 0.08 else (0, 0), 2.3, "t")
    if n == 16:
        put(g, bx, by, "L")   # the bounce
    return g


def to_image(g, scale=1):
    n = len(g)
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    px = im.load()
    for y in range(n):
        for x in range(n):
            if g[y][x] is not None:
                px[x, y] = PAL[g[y][x]] + (255,)
    return im.resize((n * scale, n * scale), Image.Resampling.NEAREST) if scale != 1 else im


def with_dot(g, state):
    """The tray icon with its state dot at the bottom right, edged so it reads on any taskbar."""
    n = len(g)
    im = to_image(g)
    px = im.load()
    r = {16: 2.6, 24: 3.6, 32: 4.6}[n]
    cx = cy = n - r - 0.2
    for y in range(n):
        for x in range(n):
            d = math.hypot(x + 0.5 - cx, y + 0.5 - cy)
            if d <= r:
                px[x, y] = DOT[state] + (255,)
            elif d <= r + 1:
                px[x, y] = DOT_EDGE + (255,)
    return im


def padded(im, size, fill=None):
    out = Image.new("RGBA", (size, size), fill + (255,) if fill else (0, 0, 0, 0))
    out.paste(im, ((size - im.width) // 2, (size - im.height) // 2), im)
    return out


def save_ico(path, by_size):
    """A Windows .ico with each size's own drawing (Pillow takes the largest as the base and the others as they are)."""
    order = sorted(by_size, reverse=True)
    by_size[order[0]].save(path, format="ICO", sizes=[(s, s) for s in order],
                           append_images=[by_size[s] for s in order[1:]])


def svg(g):
    """The grid as an SVG: one rectangle per run of a colour along a row."""
    n = len(g)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">',
             "<!-- our own art: a gold ball over the pit, off a bounce (web/app/scripts/brand-art.py) -->"]
    for y in range(n):
        x = 0
        while x < n:
            c = g[y][x]
            if c is None:
                x += 1
                continue
            e = x
            while e + 1 < n and g[y][e + 1] == c:
                e += 1
            parts.append(f'<rect x="{x}" y="{y}" width="{e - x + 1}" height="1" fill="#%02x%02x%02x"/>' % PAL[c])
            x = e + 1
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def sizes():
    """Every size a file needs, from the right grid."""
    g16, g24, g32 = draw(16), draw(24), draw(32)
    im = {16: to_image(g16), 24: to_image(g24), 32: to_image(g32)}
    im[20] = padded(im[16], 20)          # Windows' tray at 125 %: the 16 grid, 2 px of air around it
    im[40] = padded(to_image(g16, 2), 40)
    im[48] = to_image(g24, 2)
    im[64] = to_image(g32, 2)
    im[128] = to_image(g32, 4)
    im[192] = to_image(g32, 6)
    im[256] = to_image(g32, 8)
    im[512] = to_image(g32, 16)
    return (g16, g24, g32), im


def write(preview=None):
    (g16, g24, g32), im = sizes()
    os.makedirs(PUBLIC, exist_ok=True)
    with open(os.path.join(PUBLIC, "favicon.svg"), "w") as f:
        f.write(svg(g16))
    for s in (16, 32, 48):
        im[s].save(os.path.join(PUBLIC, f"favicon-{s}.png"), optimize=True)
    save_ico(os.path.join(PUBLIC, "favicon.ico"), {s: im[s] for s in (16, 32, 48)})
    # apple-touch: opaque, full bleed (iOS rounds it): the 32 grid x5 on the sky colour
    touch = padded(to_image(g32, 5), 180, PAL["b"])
    touch.convert("RGB").save(os.path.join(PUBLIC, "apple-touch-icon.png"), optimize=True)
    for s in (192, 512):
        im[s].save(os.path.join(PUBLIC, f"icon-{s}.png"), optimize=True)
    ico_sizes = [16, 20, 24, 32, 40, 48, 64, 256]
    save_ico(os.path.join(PACKAGING, "helper.ico"), {s: im[s] for s in ico_sizes})
    for state in DOT:
        d16, d24, d32 = with_dot(g16, state), with_dot(g24, state), with_dot(g32, state)
        tray = {16: d16, 20: padded(d16, 20), 24: d24, 32: d32,
                40: padded(d16.resize((32, 32), Image.Resampling.NEAREST), 40), 48: d24.resize((48, 48), Image.Resampling.NEAREST)}
        save_ico(os.path.join(PACKAGING, f"helper-{state}.ico"), tray)
    if preview:
        os.makedirs(preview, exist_ok=True)
        sheet = Image.new("RGBA", (16 * 12 + 24 * 8 + 32 * 6 + 80, 400), (240, 240, 240, 255))
        x = 10
        for g, k in ((g16, 12), (g24, 8), (g32, 6)):
            sheet.paste(to_image(g, k), (x, 10))
            x += len(g) * k + 20
        x = 10
        for bg in ((240, 240, 240), (32, 33, 36)):
            for s in (16, 32, 48):
                sheet.paste(Image.new("RGBA", (s + 8, s + 8), bg + (255,)), (x - 4, 236))
                sheet.paste(im[s], (x, 240), im[s])
                x += s + 16
        for bg in ((240, 240, 240), (32, 33, 36)):
            for state in DOT:
                for gg in (g16, g24):
                    d = with_dot(gg, state)
                    sheet.paste(Image.new("RGBA", (d.width + 8, d.width + 8), bg + (255,)), (x - 4, 236))
                    sheet.paste(d, (x, 240), d)
                    x += d.width + 14
        sheet.save(os.path.join(preview, "mark-sheet.png"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", help="also write a contact sheet of the grids and sizes here")
    write(ap.parse_args().preview)
