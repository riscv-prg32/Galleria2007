#!/usr/bin/env python3
"""Generate Galleria 2007 graphics and math tables (deterministic).

Outputs ``src/gen/assets_data.h`` with:
  * the cartridge's own 256-entry palette (``g_palette565``), tuned so that
    every colour is *exact* on every PRG32 host (see "Palette" below);
  * eleven 64x64 4-bit luminance texture patterns (2 cm per texel) with
    32x32 and 16x16 mip levels, all procedural and original;
  * 16-step colour ramps per material, as palette indices;
  * ``g_dim``: every palette colour darkened to 17 brightness levels
    (sprite shading, translucent panels);
  * original billboard sprites drawn with a tiny pure-Python rasteriser
    (4 bits per pixel, up to 4 animation frames, 16-entry palettes);
  * the 160x100 illustrated Naples background of the intro page;
  * row-reciprocal, fog and flashlight lookup tables.

All randomness uses fixed seeds, so repeated runs produce identical bytes.
No photograph is used. The script needs only the Python standard library
(Pillow is used, when present, for the preview sheets).

Palette
-------
PRG32 cartridges blit 8-bit strips with ``prg32_sprite_draw_indexed``. The
hosts resolve a descriptor colour differently: the ESP32-C6/QEMU firmware
quantises it to a cube *cell* (``16 + 36*(r5*5/31) + 6*(g6*5/63) + b5*5/31``)
and shows whatever colour that palette entry holds; PRG32-QT and PRG32-iOS
pick the *nearest* entry of the installed palette. Both agree exactly when
each cell holds one colour that lies inside that cell, and the descriptor
uses the same colours. So the cartridge owns 216 freely chosen colours, one
per cell: this script collects every colour the game wants (UI, material
ramps, sprites, the Naples page), assigns each to its cell and stores the
weighted mean of each cell. The validator re-checks the invariant.
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import g2007_ids as ids  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FOCAL = 176           # must match G2007_FOCAL in src/config.h
HORIZON = 100         # rows in the reciprocal table (>= rows above/below the horizon)
FOG_STEP_SHIFT = 6    # light tables are indexed by distance >> 6 (64 cm)
TEX = 64              # level-0 texture size (2 cm per texel)
LEVELS = 17           # brightness levels of g_dim (0..16)

# --------------------------------------------------------------------------
# Palette
# --------------------------------------------------------------------------

NAMED = [0x0000, 0xffff, 0xf800, 0x07e0, 0x001f, 0xffe0, 0x07ff, 0xf81f]


def to565(rgb):
    r, g, b = (max(0, min(255, int(round(c)))) for c in rgb)
    return ((r * 31 + 127) // 255, (g * 63 + 127) // 255, (b * 31 + 127) // 255)


def pack565(c):
    return (c[0] << 11) | (c[1] << 5) | c[2]


def rgb565_to_rgb888(c):
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return (r * 255 // 31, g * 255 // 63, b * 255 // 31)


def cell_of565(c):
    """Firmware quantisation (prg32_gfx_index_for_rgb565_unlocked)."""
    return 16 + (c[0] * 5 // 31) * 36 + (c[1] * 5 // 63) * 6 + c[2] * 5 // 31


def cell_of(rgb):
    return cell_of565(to565(rgb))


MID5 = [3, 9, 15, 21, 27, 31]    # middle of each 5-bit cell (component * 5 / 31)
MID6 = [6, 19, 31, 44, 56, 63]    # middle of each 6-bit cell (component * 5 / 63)


def cell_default565(i):
    v = i - 16
    return (MID5[v // 36], MID6[(v // 6) % 6], MID5[v % 6])


class Palette:
    """Collects wanted colours, then stores one weighted mean per cell."""

    def __init__(self):
        self.wants = {}

    def want(self, rgb, weight=1.0):
        c = to565(rgb)
        self.wants.setdefault(cell_of565(c), []).append((c, weight))
        return cell_of565(c)

    def build(self):
        pal = [0] * 256
        for i in range(8):
            pal[i] = NAMED[i]
        for i in range(16, 232):
            items = self.wants.get(i)
            if i == 16:
                c = (0, 0, 0)                      # pure black stays black
            elif items:
                tw = sum(w for _, w in items)
                c = tuple(int(sum(v[k] * w for v, w in items) / tw + 0.5) for k in range(3))
            else:
                c = cell_default565(i)
            assert cell_of565(c) == i, (i, c)
            pal[i] = pack565(c)
        self.pal = pal
        self.rgb = [rgb565_to_rgb888(c) for c in pal]
        return pal

    def nearest(self, rgb):
        best, bi = 1e18, 16
        for i in range(16, 232):
            r, g, b = self.rgb[i]
            d = 3 * (r - rgb[0]) ** 2 + 4 * (g - rgb[1]) ** 2 + 2 * (b - rgb[2]) ** 2
            if d < best:
                best, bi = d, i
        return bi


def lerp(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def ramp_colours(anchors, steps=16):
    """Colours interpolated through the anchors (first = black)."""
    out = []
    for k in range(steps):
        pos = k / (steps - 1) * (len(anchors) - 1)
        i = min(int(pos), len(anchors) - 2)
        out.append(lerp(anchors[i], anchors[i + 1], pos - i))
    return out


def luma(rgb):
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def ramp_wants(pal, anchors):
    """Sample the ramp's colour path finely: every cell it crosses gets the
    mean of the path inside it, so the ramp can use each of those cells."""
    cells = []
    for c in ramp_colours(anchors, 241):
        cell = pal.want(c, 10.0 / 15)
        if not cells or cells[-1] != cell:
            cells.append(cell)
    return cells


def pick_ramp(pal, anchors, cells):
    """16 steps: for each target luminance the crossed cell nearest to it,
    never darker than the previous step."""
    out, last = [], -1.0
    for c in ramp_colours(anchors):
        target = luma(c)
        best = min((abs(luma(pal.rgb[i]) - target), i) for i in cells
                   if luma(pal.rgb[i]) >= last - 0.5)[1]
        out.append(best)
        last = luma(pal.rgb[best])
    return out


# --------------------------------------------------------------------------
# Procedural texture patterns (values 0..15), generated at TEX x TEX
# --------------------------------------------------------------------------

def value_noise(rng, cells, n=TEX):
    grid = [[rng.random() for _ in range(cells)] for _ in range(cells)]

    def sample(x, y):
        fx, fy = x * cells / n, y * cells / n
        x0, y0 = int(fx) % cells, int(fy) % cells
        x1, y1 = (x0 + 1) % cells, (y0 + 1) % cells
        tx, ty = fx - int(fx), fy - int(fy)
        tx, ty = tx * tx * (3 - 2 * tx), ty * ty * (3 - 2 * ty)
        a = grid[y0][x0] * (1 - tx) + grid[y0][x1] * tx
        b = grid[y1][x0] * (1 - tx) + grid[y1][x1] * tx
        return a * (1 - ty) + b * ty
    return sample


def fbm(seed, octaves=((4, 0.45), (8, 0.27), (16, 0.17), (32, 0.11))):
    rng = random.Random(seed)
    layers = [(value_noise(rng, c), w) for c, w in octaves]
    return lambda x, y: sum(s(x, y) * w for s, w in layers)


def clamp15(v):
    return max(0, min(15, int(round(v))))


def grid(fn):
    return [[clamp15(fn(x, y)) for x in range(TEX)] for y in range(TEX)]


def pat_rough(seed=11):
    """Dug tuff: lumpy surface with diagonal pick marks."""
    n = fbm(seed)
    rng = random.Random(seed + 1)
    img = [[6 + n(x, y) * 9 for x in range(TEX)] for y in range(TEX)]
    for _ in range(34):                   # pick/chisel marks typical of dug tuff
        x, y = rng.randrange(TEX), rng.randrange(TEX)
        length, d = rng.randrange(4, 11), rng.choice((1, -1))
        for i in range(length):
            xx, yy = (x + i * d) % TEX, (y + i // 2) % TEX
            img[yy][xx] -= 4.5
            img[(yy + 1) % TEX][xx] += 1.5     # lit lower lip of the groove
    return [[clamp15(v) for v in row] for row in img]


def pat_strata(seed=91):
    """Yellow tuff with sedimentary bands, pumice and lithic inclusions."""
    n = fbm(seed)
    rng = random.Random(seed)
    bands = [rng.uniform(-2.2, 2.2) for _ in range(9)]
    img = []
    for y in range(TEX):
        row = []
        for x in range(TEX):
            wave = y + 2.5 * math.sin(x * 2 * math.pi / TEX + 1.3) + n(x, y) * 3
            b = bands[int(wave / TEX * 9) % 9]
            row.append(7 + b + n(x, y) * 6)
        img.append(row)
    for _ in range(40):                   # pumice (bright) and lithics (dark)
        x, y, r = rng.randrange(TEX), rng.randrange(TEX), rng.choice((1, 1, 2))
        v = rng.choice((4.5, -4.0))
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    img[(y + dy) % TEX][(x + dx) % TEX] += v
    return [[clamp15(v) for v in row] for row in img]


def pat_vault(seed=97):
    """Ceiling of a dug vault: long parallel tool strokes."""
    n = fbm(seed)
    rng = random.Random(seed)
    img = [[5 + n(x, y) * 8 for x in range(TEX)] for y in range(TEX)]
    for _ in range(22):
        x0 = rng.randrange(TEX)
        for y in range(TEX):
            x = int(x0 + y * 0.35) % TEX
            img[y][x] -= 3
            img[y][(x + 1) % TEX] += 1
    return [[clamp15(v) for v in row] for row in img]


def voronoi(seed, count, mortar, lo, hi, jitter=0.0):
    rng = random.Random(seed)
    pts = [(rng.random() * TEX, rng.random() * TEX, rng.randint(lo, hi)) for _ in range(count)]
    n = fbm(seed + 7)
    img = []
    for y in range(TEX):
        row = []
        for x in range(TEX):
            ds = []
            for px, py, v in pts:
                dx = min(abs(x - px), TEX - abs(x - px))
                dy = min(abs(y - py), TEX - abs(y - py))
                ds.append((dx * dx + dy * dy, v))
            ds.sort()
            d0, d1 = math.sqrt(ds[0][0]), math.sqrt(ds[1][0])
            if d1 - d0 < mortar:
                row.append(clamp15(2.5 + n(x, y) * 2))
            elif d1 - d0 < mortar + 1.2:
                row.append(clamp15(ds[0][1] - 2 + (n(x, y) - 0.5) * 3))   # bevelled edge
            else:
                row.append(clamp15(ds[0][1] + (n(x, y) - 0.5) * 3 - d0 * jitter))
        img.append(row)
    return img


def pat_blocks(seed=23, bw=32, bh=16, mortar=1):
    """Cut tuff blocks (tufelli) in running bond, lit from above."""
    n = fbm(seed)
    rng = random.Random(seed)
    tone = {}
    img = []
    for y in range(TEX):
        row = []
        for x in range(TEX):
            course = y // bh
            off = (bw // 2) if course % 2 else 0
            lx, ly = (x + off) % bw, y % bh
            key = (course, (x + off) // bw % (TEX // bw))
            t = tone.setdefault(key, rng.uniform(-1.5, 1.5))
            if ly >= bh - mortar or lx >= bw - mortar:
                row.append(clamp15(2.5 + n(x, y) * 2))
            elif ly == 0:
                row.append(clamp15(12 + t + n(x, y) * 2))
            elif ly == bh - mortar - 1 or lx == bw - mortar - 1:
                row.append(clamp15(5 + t + n(x, y) * 2))
            else:
                row.append(clamp15(7.5 + t + n(x, y) * 5))
        img.append(row)
    return img


def pat_basalt(seed=83):
    """Basoli: large worn lava-stone setts, polished in the middle."""
    n = fbm(seed)
    rng = random.Random(seed)
    bw, bh = 32, 21
    tone = {}
    img = []
    for y in range(TEX):
        row = []
        for x in range(TEX):
            course = y * 3 // TEX
            off = (bw // 2) if course % 2 else 0
            y0 = course * TEX // 3
            y1 = (course + 1) * TEX // 3
            lx, ly = (x + off) % bw, y - y0
            t = tone.setdefault((course, (x + off) // bw % 2), rng.uniform(-1.5, 1.5))
            if lx >= bw - 1 or y == y1 - 1:
                row.append(clamp15(1.5 + n(x, y)))
            else:
                cx, cy = (lx - bw / 2) / (bw / 2), (ly - (y1 - y0) / 2) / ((y1 - y0) / 2)
                polish = max(0.0, 1 - (cx * cx + cy * cy)) * 3
                row.append(clamp15(6 + t + polish + n(x, y) * 4))
        img.append(row)
    return img


def pat_plaster(seed=31):
    """Lime whitewash with damp streaks, flaking and a darker skirting."""
    n = fbm(seed)
    rng = random.Random(seed)
    img = [[11 + n(x, y) * 4 for x in range(TEX)] for y in range(TEX)]
    for _ in range(7):                    # damp streaks running down the lime
        x = rng.randrange(TEX)
        for y in range(rng.randrange(14, TEX)):
            img[y][x] -= 3
            img[y][(x + 1) % TEX] -= 1.5
    for _ in range(5):                    # flakes showing the tuff beneath
        x, y = rng.randrange(TEX), rng.randrange(TEX)
        for dy in range(-2, 3):
            for dx in range(-3, 4):
                if dx * dx / 9 + dy * dy / 4 <= 1:
                    img[(y + dy) % TEX][(x + dx) % TEX] -= 5
    for y in range(52, TEX):              # darker band near the floor
        for x in range(TEX):
            img[y][x] -= (y - 51) * 0.6
    return [[clamp15(v) for v in row] for row in img]


def pat_water(seed=41):
    n = fbm(seed)
    img = []
    for y in range(TEX):
        row = []
        for x in range(TEX):
            v = 6 + 3 * math.sin((y + 3 * math.sin(x * 2 * math.pi / TEX)) * 2 * math.pi / 16) + n(x, y) * 3
            row.append(clamp15(v))
        img.append(row)
    return img


def pat_metal(seed=53):
    n = fbm(seed)
    img = []
    for y in range(TEX):
        row = []
        for x in range(TEX):
            lx = x % 16
            if 4 <= lx <= 9:
                v = 10 + n(x, y) * 4 - (2 if lx == 9 else 0) + (2 if lx == 5 else 0)
            elif y % 32 in (0, 1, 2, 3):
                v = 9 + n(x, y) * 3 - (2 if y % 32 == 3 else 0)        # horizontal bar
            else:
                v = 1 + n(x, y) * 2                                  # gaps behind the bars
            row.append(clamp15(v))
        img.append(row)
    return img


def patterns():
    return {
        "ROUGH": pat_rough(),
        "BLOCKS": pat_blocks(),
        "PLASTER": pat_plaster(),
        "MASONRY": voronoi(61, 30, 1.2, 7, 12, 0.10),
        "RUBBLE": voronoi(71, 60, 0.9, 4, 12, 0.30),
        "SLABS": pat_blocks(83, bw=32, bh=32, mortar=1),
        "WATER": pat_water(),
        "METAL": pat_metal(),
        "STRATA": pat_strata(),
        "BASALT": pat_basalt(),
        "VAULT": pat_vault(),
    }


def downsample(img):
    n = len(img) // 2
    return [[(img[2 * y][2 * x] + img[2 * y][2 * x + 1] + img[2 * y + 1][2 * x] +
              img[2 * y + 1][2 * x + 1] + 2) // 4 for x in range(n)] for y in range(n)]


def pack4(img):
    out = []
    for row in img:
        for x in range(0, len(row), 2):
            out.append((row[x] << 4) | row[x + 1])
    return out


# --------------------------------------------------------------------------
# A tiny rasteriser for original sprite art
# --------------------------------------------------------------------------

class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.px = [["." for _ in range(w)] for _ in range(h)]

    def put(self, x, y, c):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[y][x] = c

    def rect(self, x0, y0, x1, y1, c):
        for y in range(int(y0), int(y1) + 1):
            for x in range(int(x0), int(x1) + 1):
                self.put(x, y, c)

    def ellipse(self, cx, cy, rx, ry, c):
        for y in range(self.h):
            for x in range(self.w):
                dx, dy = (x + 0.5 - cx) / rx, (y + 0.5 - cy) / ry
                if dx * dx + dy * dy <= 1.0:
                    self.px[y][x] = c

    def poly(self, pts, c):
        for y in range(self.h):
            yc = y + 0.5
            xs = []
            for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
                if (y0 <= yc < y1) or (y1 <= yc < y0):
                    xs.append(x0 + (yc - y0) * (x1 - x0) / (y1 - y0))
            xs.sort()
            for a, b in zip(xs[::2], xs[1::2]):
                for x in range(self.w):
                    if a <= x + 0.5 < b:
                        self.px[y][x] = c

    def line(self, x0, y0, x1, y1, c):
        steps = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
        for i in range(steps + 1):
            t = i / steps
            self.put(round(x0 + (x1 - x0) * t), round(y0 + (y1 - y0) * t), c)

    def rows(self):
        return ["".join(r) for r in self.px]


def figure(cv, frame, lamp_man):
    """A standing/walking figure, 24x56, facing the viewer."""
    sw = (0, 1, 0, -1)[frame % 4]                 # gait phase
    # legs
    for side, dx in ((-1, 9), (1, 14)):
        lift = max(0, side * sw) * 2
        cv.rect(dx - 1 + side * 0, 40, dx + 1, 52 - lift, "p")
        cv.rect(dx - 2, 53 - lift, dx + 2, 55 - lift, "b")
    if lamp_man:
        cv.poly([(6, 15), (18, 15), (20, 42), (4, 42)], "c")          # long coat
        cv.poly([(12, 16), (13, 16), (14, 41), (12, 41)], "C")        # front edge
        cv.rect(5, 16, 6, 36, "C")
        cv.rect(4, 17, 5, 33, "c")                                     # left arm
        cv.rect(4, 34, 5, 36, "s")                                     # hand
        cv.rect(18, 17, 20, 28, "c")                                   # right arm, forward
        cv.rect(19, 28, 21, 30, "s")
        sx = 20 + sw                                                   # lantern swing
        cv.line(20, 30, sx, 33, "h")
        cv.rect(sx - 2, 33, sx + 2, 40, "h")
        cv.rect(sx - 1, 34, sx + 1, 39, "y")
        cv.put(sx, 36, "W")
        cv.ellipse(12, 9, 4.6, 5.4, "s")                               # head
        cv.rect(9, 9, 15, 11, "S")                                     # shadowed eyes
        cv.put(10, 10, "e"); cv.put(14, 10, "e")
        cv.rect(7, 3, 17, 5, "a")                                      # brimmed hat
        cv.rect(9, 0, 15, 3, "a")
        cv.rect(10, 13, 14, 14, "S")                                   # beard shadow
    else:
        cv.poly([(6, 15), (18, 15), (19, 40), (5, 40)], "j")          # jacket (tint)
        cv.rect(11, 16, 12, 39, "g")                                   # zip
        cv.rect(4, 16, 5, 34, "j")
        cv.rect(19, 16, 20, 34, "j")
        cv.rect(4, 35, 5, 37, "s"); cv.rect(19, 35, 20, 37, "s")
        cv.rect(6, 22, 8, 24, "k")                                     # reflective band
        cv.rect(16, 22, 18, 24, "k")
        cv.ellipse(12, 9, 4.6, 5.4, "s")
        cv.put(10, 10, "e"); cv.put(14, 10, "e")
        cv.ellipse(12, 5, 6, 4, "k")                                   # helmet
        cv.rect(6, 6, 18, 6, "k")
        cv.rect(11, 2, 13, 4, "W")                                     # headlamp


def sprite_lampman():
    frames = []
    for f in range(4):
        cv = Canvas(24, 56)
        figure(cv, f, True)
        frames.append(cv.rows())
    return frames


def sprite_player():
    frames = []
    for f in range(2):
        cv = Canvas(24, 56)
        figure(cv, f * 1, False)
        frames.append(cv.rows())
    return frames


def car(w, h, body_pts, roof_pts, win_pts, wheels, bumpers):
    cv = Canvas(w, h)
    cv.poly(roof_pts, "a")
    cv.poly(body_pts, "a")
    for pts in win_pts:
        cv.poly(pts, "g")
    cv.line(body_pts[0][0] + 2, body_pts[0][1] + 1, body_pts[1][0] - 2, body_pts[1][1] + 1, "A")  # shoulder
    for (x0, x1, y) in bumpers:
        cv.rect(x0, y, x1, y + 1, "c")
    for cx in wheels:
        cv.ellipse(cx, h - 5, 5, 5, "k")
        cv.ellipse(cx, h - 5, 2.4, 2.4, "w")
        cv.put(cx - 0.5, h - 5.5, "c")
    cv.rect(2, h - 11, 4, h - 10, "d")                 # tail light
    return cv.rows()


def sprite_car_a():
    return [car(64, 28,
                [(3, 12), (60, 12), (62, 20), (61, 23), (2, 23), (1, 18)],
                [(16, 12), (22, 4), (44, 4), (52, 12)],
                [[(19, 11), (24, 6), (32, 6), (32, 11)], [(34, 11), (34, 6), (43, 6), (49, 11)]],
                [14, 50], [(0, 9, 20), (55, 63, 20)])]


def sprite_car_b():
    return [car(56, 26,
                [(4, 11), (52, 11), (54, 18), (53, 21), (2, 21), (2, 16)],
                [(12, 11), (18, 3), (36, 3), (44, 11)],
                [[(15, 10), (20, 5), (27, 5), (27, 10)], [(29, 10), (29, 5), (35, 5), (41, 10)]],
                [12, 44], [(0, 7, 18), (49, 55, 18)])]


def sprite_moto():
    cv = Canvas(40, 24)
    cv.ellipse(8, 18, 5.5, 5.5, "k"); cv.ellipse(8, 18, 3, 3, ".")
    cv.ellipse(31, 18, 5.5, 5.5, "k"); cv.ellipse(31, 18, 3, 3, ".")
    cv.poly([(8, 16), (14, 10), (27, 10), (31, 16), (24, 16), (20, 13), (14, 16)], "a")  # frame/tank
    cv.ellipse(19, 9, 6, 2.5, "a")                                     # tank
    cv.rect(10, 8, 15, 9, "s")                                         # saddle
    cv.line(27, 10, 31, 18, "m"); cv.line(28, 5, 30, 10, "m")          # fork
    cv.rect(26, 4, 31, 4, "m")                                         # handlebar
    cv.rect(31, 7, 33, 9, "c")                                         # headlamp
    cv.line(9, 15, 3, 13, "m")                                         # exhaust
    return [cv.rows()]


def sprite_mark():
    cv = Canvas(32, 16)
    cv.rect(0, 0, 31, 12, "l")
    cv.rect(1, 1, 30, 11, "L")
    for x in (3, 6, 9, 12, 16, 19, 22, 25, 28):                       # painted lettering
        cv.rect(x, 3, x + 1, 7, "t")
    cv.rect(3, 9, 28, 10, "r")
    cv.line(0, 13, 4, 15, "d"); cv.line(31, 13, 27, 15, "d")           # drips of paint
    return [cv.rows()]


def item(draw):
    cv = Canvas(16, 16)
    draw(cv)
    return [cv.rows()]


def draw_notebook(cv):
    cv.poly([(2, 9), (11, 6), (14, 10), (5, 14)], "b")
    cv.poly([(3, 9), (11, 7), (13, 10), (5, 13)], "p")
    cv.line(5, 10, 10, 8, "k"); cv.line(6, 11, 11, 9, "k")
    cv.line(2, 9, 5, 14, "B")


def draw_camera(cv):
    cv.rect(2, 7, 13, 13, "k")
    cv.rect(4, 5, 7, 6, "k")
    cv.ellipse(8, 10, 3, 3, "m")
    cv.ellipse(8, 10, 1.6, 1.6, "g")
    cv.rect(11, 8, 12, 8, "W")


def draw_rope(cv):
    for r, c in ((6, "r"), (4.5, "d"), (3.2, "r"), (1.8, "d")):
        cv.ellipse(8, 11, r, r * 0.55, c)
    cv.ellipse(8, 11, 0.9, 0.5, ".")
    cv.line(13, 11, 15, 8, "r")


def draw_battery(cv):
    cv.rect(5, 6, 10, 14, "k")
    cv.rect(6, 7, 9, 13, "g")
    cv.rect(6, 9, 9, 10, "G")
    cv.rect(7, 4, 8, 5, "m")


def draw_key(cv):
    cv.ellipse(4.5, 11, 3, 3, "y"); cv.ellipse(4.5, 11, 1.4, 1.4, ".")
    cv.rect(7, 10, 14, 11, "y")
    cv.rect(11, 12, 11, 13, "d"); cv.rect(13, 12, 13, 14, "d")
    cv.line(7, 12, 14, 12, "d")


def draw_tool(cv):
    cv.line(2, 14, 13, 6, "w")                                         # wooden handle
    cv.line(2, 13, 13, 5, "w")
    cv.poly([(10, 3), (15, 6), (14, 8), (9, 5)], "m")                  # iron head
    cv.line(9, 4, 7, 9, "m")


def draw_map(cv):
    cv.poly([(1, 9), (6, 7), (10, 9), (15, 7), (15, 13), (10, 15), (6, 13), (1, 15)], "p")
    cv.line(6, 7, 6, 13, "P"); cv.line(10, 9, 10, 15, "P")
    cv.line(2, 12, 5, 10, "k"); cv.line(7, 11, 9, 12, "k"); cv.line(11, 12, 14, 10, "r")


# Palette letters per sprite; 'j' (if present) must be the first key: it is
# palette entry 1, recoloured per remote player. z = height above the floor.
SPRITE_ART = {
    "LAMPMAN": dict(world=(60, 180), z=0, art=sprite_lampman, pal={
        "c": (46, 44, 44), "C": (78, 72, 64), "s": (176, 134, 104), "S": (96, 70, 56),
        "e": (20, 16, 14), "a": (58, 50, 42), "h": (150, 116, 60), "y": (255, 214, 110),
        "W": (255, 250, 226), "p": (36, 36, 44), "b": (24, 20, 18)}),
    "PLAYER": dict(world=(60, 175), z=0, art=sprite_player, pal={
        "j": (230, 120, 40), "g": (200, 200, 190), "k": (230, 200, 40), "W": (255, 250, 226),
        "s": (200, 150, 116), "e": (36, 28, 22), "p": (56, 58, 76), "b": (40, 32, 26)}),
    "CAR_A": dict(world=(380, 165), z=0, art=sprite_car_a, pal={
        "a": (72, 96, 102), "A": (120, 146, 150), "g": (26, 34, 40), "c": (176, 176, 166),
        "k": (18, 18, 18), "w": (120, 118, 112), "d": (150, 40, 30)}),
    "CAR_B": dict(world=(330, 155), z=0, art=sprite_car_b, pal={
        "a": (120, 52, 46), "A": (164, 88, 76), "g": (28, 32, 38), "c": (176, 176, 166),
        "k": (18, 18, 18), "w": (120, 118, 112), "d": (200, 150, 60)}),
    "MOTO": dict(world=(200, 120), z=0, art=sprite_moto, pal={
        "a": (96, 64, 42), "m": (150, 150, 146), "k": (20, 20, 20), "s": (60, 40, 30),
        "c": (230, 220, 170)}),
    "MARK": dict(world=(100, 50), z=110, art=sprite_mark, pal={
        "l": (226, 224, 212), "L": (200, 196, 182), "t": (36, 36, 36), "r": (156, 40, 30),
        "d": (140, 136, 124)}),
    "ITEM_NOTEBOOK": dict(world=(30, 30), z=0, art=lambda: item(draw_notebook), pal={
        "b": (40, 62, 124), "B": (24, 36, 80), "p": (234, 230, 210), "k": (40, 40, 60)}),
    "ITEM_CAMERA": dict(world=(30, 30), z=0, art=lambda: item(draw_camera), pal={
        "k": (34, 34, 36), "m": (150, 150, 150), "g": (90, 140, 200), "W": (240, 240, 230)}),
    "ITEM_ROPE": dict(world=(36, 30), z=0, art=lambda: item(draw_rope), pal={
        "r": (206, 176, 116), "d": (130, 100, 60)}),
    "ITEM_BATTERY": dict(world=(24, 30), z=0, art=lambda: item(draw_battery), pal={
        "g": (60, 164, 64), "G": (150, 220, 120), "k": (30, 30, 30), "m": (210, 210, 200)}),
    "ITEM_KEY": dict(world=(26, 26), z=0, art=lambda: item(draw_key), pal={
        "y": (214, 176, 66), "d": (130, 100, 40)}),
    "ITEM_TOOL": dict(world=(50, 30), z=0, art=lambda: item(draw_tool), pal={
        "m": (110, 110, 120), "w": (150, 100, 56)}),
    "ITEM_MAP": dict(world=(30, 26), z=0, art=lambda: item(draw_map), pal={
        "p": (224, 204, 156), "P": (180, 160, 116), "k": (110, 80, 40), "r": (170, 50, 40)}),
}


def build_sprites(pal: Palette):
    infos, pixels, pal_rgb = [], [], []
    for name in ids.SPRITES:
        spec = SPRITE_ART[name]
        frames = spec["art"]()
        h, w = len(frames[0]), len(frames[0][0])
        if w % 2 or any(len(r) != w for f in frames for r in f) or any(len(f) != h for f in frames):
            raise SystemExit(f"sprite {name}: frames must share one even width and height")
        keys = list(spec["pal"].keys())
        if "j" in keys and keys[0] != "j":
            raise SystemExit(f"sprite {name}: the tint slot 'j' must be the first colour")
        if len(keys) > 15:
            raise SystemExit(f"sprite {name}: at most 15 colours")
        used = {ch for f in frames for r in f for ch in r} - {"."}
        if used - set(keys):
            raise SystemExit(f"sprite {name}: colours {sorted(used - set(keys))} lack a palette entry")
        for k in keys:
            pal.want(spec["pal"][k], 3.0)
        info = dict(name=name, off=len(pixels), w=w, h=h, frames=len(frames),
                    ww=spec["world"][0], wh=spec["world"][1], z=spec["z"])
        for f in frames:
            img = [[0 if ch == "." else keys.index(ch) + 1 for ch in row] for row in f]
            pixels += pack4(img)
        infos.append(info)
        pal_rgb.append([spec["pal"][k] for k in keys])
    return infos, pixels, pal_rgb


# --------------------------------------------------------------------------
# Intro page: Naples at night from the sea (original illustration)
# --------------------------------------------------------------------------

BG_W, BG_H = 160, 100
BAYER4 = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]

NAPLES = [
    # Dark colours share few palette cells (every channel below ~50 is one
    # cell), so the night is built from colours that land in distinct cells:
    # black silhouettes against a blue-violet gradient.
    ("sky0", (12, 18, 64)), ("sky1", (34, 44, 112)), ("sky2", (74, 52, 124)),
    ("sky3", (130, 74, 112)), ("star", (210, 214, 236)), ("moon", (236, 232, 206)),
    ("mount", (0, 0, 0)), ("rim", (78, 58, 86)), ("city", (0, 0, 0)),
    ("light", (250, 180, 80)), ("light2", (255, 226, 150)), ("sea0", (0, 0, 0)),
    ("sea1", (12, 18, 64)), ("glint", (120, 120, 150)), ("hill", (0, 0, 0)),
]


def naples_background():
    """160x100 indices into NAPLES (night sky, Vesuvius, the bay, city lights)."""
    names = [n for n, _ in NAPLES]
    ix = {n: i for i, n in enumerate(names)}
    rng = random.Random(2007)
    img = [[0] * BG_W for _ in range(BG_H)]
    horizon = 66
    for y in range(horizon):                       # dithered sky gradient
        t = y / horizon * 3.0
        for x in range(BG_W):
            lvl = int(t + BAYER4[y & 3][x & 3] / 16.0)
            img[y][x] = ix["sky%d" % min(3, lvl)]
    for _ in range(46):
        x, y = rng.randrange(BG_W), rng.randrange(horizon - 22)
        img[y][x] = ix["star"]
    for y in range(BG_H):                          # the moon
        for x in range(BG_W):
            if (x - 128) ** 2 + (y - 16) ** 2 <= 20:
                img[y][x] = ix["moon"]

    def volcano(x):
        """Monte Somma (left, rounded) and the Gran Cono (right, truncated)."""
        somma = 33 + 0.0045 * (x - 58) ** 2
        cone = 25 + max(0, abs(x - 90) - 4) * 0.72
        return min(somma, cone, horizon)
    for x in range(BG_W):
        top = int(volcano(x))
        for y in range(top, horizon):
            img[y][x] = ix["mount"]
        if top < horizon - 1:
            img[top][x] = ix["rim"]
    for x in range(BG_W):                          # hills of the coast, the city
        hill = horizon - 4 - int(3 * math.sin(x / 13.0) + 2 * math.sin(x / 5.0 + 1))
        if x > 118:
            hill -= int((x - 118) * 0.35)          # Monte Echia / Pizzofalcone rises
        for y in range(max(0, hill), horizon + 3):
            img[y][x] = ix["hill"] if y < horizon else ix["city"]
    for _ in range(70):                            # windows and street lamps
        x = rng.randrange(BG_W)
        y = rng.randrange(horizon - 6 - (int((x - 118) * 0.35) if x > 118 else 0), horizon + 3)
        img[y][x] = ix["light"] if rng.random() < 0.8 else ix["light2"]
    for y in range(horizon + 3, BG_H):             # the bay with reflections
        for x in range(BG_W):
            t = (y - horizon - 3) / (BG_H - horizon - 3)
            img[y][x] = ix["sea1"] if t + BAYER4[y & 3][x & 3] / 24.0 < 0.55 else ix["sea0"]
    for x in range(BG_W):                          # lights reflected on the water
        if img[horizon + 1][x] in (ix["light"], ix["light2"]) or rng.random() < 0.06:
            for y in range(horizon + 4, min(BG_H, horizon + 4 + rng.randrange(3, 12)), 2):
                img[y][x] = ix["light"] if y < horizon + 9 else ix["glint"]
    for y in range(horizon + 4, BG_H, 3):          # moon path
        for x in range(124 + (y % 2), 133, 2):
            img[y][x] = ix["glint"]
    return img


# --------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------

def tables():
    sinq = [int(round(math.sin(i / 256 * math.pi / 2) * 4096)) for i in range(257)]
    recip = [0] + [min(65535, (FOCAL * 256) // k) for k in range(1, HORIZON + 1)]
    fog, flash = [], []
    for i in range(64):
        d = (i << FOG_STEP_SHIFT) + 32
        fog.append(max(0, min(16, int(round(16 * math.exp(-d / 1500.0))))))
        flash.append(max(0, min(16, int(round(16 * (1.0 - d / 2800.0) ** 1.5 if d < 2800 else 0)))))
    return sinq, recip, fog, flash


def c_array(ctype, name, values, per_line=16, size=None):
    size = size if size is not None else len(values)
    out = [f"static const {ctype} {name}[{size}] = {{"]
    for i in range(0, len(values), per_line):
        out.append("    " + ", ".join(str(v) for v in values[i:i + per_line]) + ",")
    out.append("};")
    return out


def previews(pats, ramps, pal, infos, pixels, sprite_pal, bg, bg_pal):
    try:
        from PIL import Image
    except ImportError:
        return
    rgb = pal.rgb
    tdir = ROOT / "assets/textures"
    tdir.mkdir(parents=True, exist_ok=True)
    sheet = Image.new("RGB", (len(ids.TEXTURES) * 68, 68 + 18), (0, 0, 0))
    for t, (name, pat, mat) in enumerate(ids.TEXTURES):
        img = pats[pat]
        r = ramps[ids.index(ids.MATERIALS, mat, "material")]
        for y in range(TEX):
            for x in range(TEX):
                sheet.putpixel((t * 68 + 2 + x, 2 + y), rgb[r[min(15, img[y][x] + 2)]])
        for k in range(16):
            for yy in range(70, 84):
                for xx in range(4):
                    sheet.putpixel((t * 68 + 2 + k * 4 + xx, yy), rgb[r[k]])
    sheet.resize((sheet.width * 2, sheet.height * 2), Image.NEAREST).save(tdir / "texture_sheet.png")
    sdir = ROOT / "assets/sprites"
    sdir.mkdir(parents=True, exist_ok=True)
    width = sum((i["w"] + 4) * i["frames"] for i in infos) + BG_W + 4
    sheet = Image.new("RGB", (width, max(BG_H, 60) + 4), (40, 40, 40))
    x0 = 0
    for info, sp in zip(infos, sprite_pal):
        for f in range(info["frames"]):
            base = info["off"] + f * info["w"] * info["h"] // 2
            for y in range(info["h"]):
                for x in range(info["w"]):
                    b = pixels[base + (y * info["w"] + x) // 2]
                    v = (b >> 4) if x % 2 == 0 else (b & 15)
                    if v:
                        sheet.putpixel((x0 + 2 + x, 2 + y), rgb[sp[v]])
            x0 += info["w"] + 4
    for y in range(BG_H):
        for x in range(BG_W):
            sheet.putpixel((x0 + 2 + x, 2 + y), rgb[bg_pal[bg[y][x]]])
    sheet.resize((sheet.width * 3, sheet.height * 3), Image.NEAREST).save(sdir / "sprite_sheet.png")


def main():
    pal = Palette()
    # 1. Wanted colours, most important first (weights decide shared cells).
    ui_cells = [(name, pal.want(rgb, 1000.0)) for name, rgb in ids.UI_COLORS]
    ramp_paths = [ramp_wants(pal, anchors) for _, anchors in ids.MATERIALS]
    for name, rgb in NAPLES:
        pal.want(rgb, 6.0)
    infos, pixels, sprite_rgb = build_sprites(pal)
    pal.build()
    for (name, rgb), (_, cell) in zip(ids.UI_COLORS, ui_cells):
        got = pal.rgb[cell]
        if max(abs(a - b) for a, b in zip(got, rgb)) > 24:
            raise SystemExit(f"UI colour {name} {rgb} shares its cell and became {got}")
    ramps = [pick_ramp(pal, anchors, cells) for (_, anchors), cells in zip(ids.MATERIALS, ramp_paths)]
    if "-v" in sys.argv:
        for (name, _), r in zip(ids.MATERIALS, ramps):
            print(f"  ramp {name:9s} {len(set(r)):2d} distinct cells")
        for cell, items in sorted(pal.wants.items()):
            if len(items) > 1:
                print(f"  cell {cell}: {len(items)} colours -> {pal.rgb[cell]}")
    sprite_pal = [[0] + [pal.nearest(c) for c in cols] + [0] * (15 - len(cols)) for cols in sprite_rgb]
    bg = naples_background()
    bg_pal = [pal.nearest(rgb) for _, rgb in NAPLES] + [16]
    dim = []
    for i in range(256):
        c = pal.rgb[i]
        dim.append([16 if l == 0 else pal.nearest(tuple(v * l / 16 for v in c)) for l in range(LEVELS)])

    pats = patterns()
    sinq, recip, fog, flash = tables()
    out = ["/* Generated by tools/build_assets.py. Do not edit by hand.",
           " * Procedural, original graphics: no photographs are embedded. */",
           "#ifndef G2007_GEN_ASSETS_DATA_H", "#define G2007_GEN_ASSETS_DATA_H", "",
           f"#define GEN_FOCAL {FOCAL}", f"#define GEN_HORIZON {HORIZON}",
           f"#define GEN_FOG_STEP_SHIFT {FOG_STEP_SHIFT}", f"#define GEN_TEX {TEX}",
           f"#define GEN_DIM_LEVELS {LEVELS}", f"#define GEN_BG_W {BG_W}", f"#define GEN_BG_H {BG_H}", ""]
    out += ['#include "palette_ids.h"', ""]
    ids_h = ["/* Generated by tools/build_assets.py. Do not edit.",
             " * Named entries of the cartridge palette (exact on every host). */",
             "#ifndef G2007_GEN_PALETTE_IDS_H", "#define G2007_GEN_PALETTE_IDS_H", ""]
    ids_h += [f"#define PAL_{name} {cell}" for name, cell in ui_cells] + ["", "#endif", ""]
    (ROOT / "src/gen/palette_ids.h").write_text("\n".join(ids_h), encoding="utf-8")
    out += ["/* The cartridge palette: entries 16..231 hold one colour inside each",
            " * firmware cube cell; 0..7 are the firmware's named colours. */"]
    out += c_array("uint16_t", "g_palette565", pal.pal, per_line=12, size="256") + [""]
    for level, size in ((0, TEX), (1, TEX // 2), (2, TEX // 4)):
        nbytes = size * size // 2
        out.append(f"static const uint8_t g_pat{size}[PAT_COUNT][{nbytes}] = {{")
        for name in ids.PATTERNS:
            img = pats[name]
            for _ in range(level):
                img = downsample(img)
            packed = pack4(img)
            out.append(f"    {{ /* {name} */")
            for i in range(0, nbytes, 32):
                out.append("        " + ",".join(str(v) for v in packed[i:i + 32]) + ",")
            out.append("    },")
        out += ["};", ""]
    means = [int(round(sum(sum(r) for r in pats[n]) / (TEX * TEX))) for n in ids.PATTERNS]
    out += c_array("uint8_t", "g_pat_mean", means, size="PAT_COUNT") + [""]
    out += ["static const uint8_t g_ramps[MAT_COUNT][16] = {"]
    for (name, _), r in zip(ids.MATERIALS, ramps):
        out.append(f"    {{{', '.join(str(v) for v in r)}}}, /* {name} */")
    out += ["};", ""]
    out += c_array("uint8_t", "g_tex_pattern",
                   [ids.PATTERNS.index(p) for _, p, _ in ids.TEXTURES], size="TEX_COUNT")
    out += c_array("uint8_t", "g_tex_material",
                   [ids.index(ids.MATERIALS, m, "material") for _, _, m in ids.TEXTURES],
                   size="TEX_COUNT") + [""]
    out += ["/* g_dim[index][level]: palette colour scaled by level/16. */",
            f"static const uint8_t g_dim[256][{LEVELS}] = {{"]
    for i in range(256):
        out.append("    {" + ",".join(str(v) for v in dim[i]) + "},")
    out += ["};", ""]
    out += ["static const SpriteInfo g_sprite_info[SPR_COUNT] = {",
            "    /* offset, w, h, world_w, world_h, z, frames */"]
    for i in infos:
        out.append(f"    {{{i['off']}, {i['w']}, {i['h']}, {i['ww']}, {i['wh']}, {i['z']}, {i['frames']}}}, /* {i['name']} */")
    out += ["};", ""]
    out += c_array("uint8_t", "g_sprite_pixels", pixels, per_line=24) + [""]
    out += ["static const uint8_t g_sprite_pal[SPR_COUNT][16] = {"]
    for i, p in zip(infos, sprite_pal):
        out.append(f"    {{{', '.join(str(v) for v in p)}}}, /* {i['name']} */")
    out += ["};", ""]
    out += c_array("uint8_t", "g_bg_pal", bg_pal, size="16")
    out += c_array("uint8_t", "g_bg_naples", pack4(bg), per_line=40, size="GEN_BG_W * GEN_BG_H / 2") + [""]
    out += c_array("uint16_t", "g_recip_row", recip, size="GEN_HORIZON + 1") + [""]
    out += c_array("uint8_t", "g_fog", fog, size="64")
    out += c_array("uint8_t", "g_flash", flash, size="64") + ["", "#endif", ""]
    (ROOT / "src/gen/assets_data.h").write_text("\n".join(out), encoding="utf-8")
    trig = ["/* Generated by tools/build_assets.py. Do not edit. */",
            "#ifndef G2007_GEN_TRIG_H", "#define G2007_GEN_TRIG_H", ""]
    trig += c_array("int16_t", "g_sin_quarter", sinq, size="257") + ["", "#endif", ""]
    (ROOT / "src/gen/trig_table.h").write_text("\n".join(trig), encoding="utf-8")
    previews(pats, ramps, pal, infos, pixels, sprite_pal, bg, bg_pal)
    tex_bytes = sum((s * s // 2) * len(ids.PATTERNS) for s in (TEX, TEX // 2, TEX // 4))
    used = sum(1 for i in range(17, 232) if i in pal.wants)
    print(f"assets: {len(ids.PATTERNS)} patterns ({tex_bytes} bytes with mips), {len(infos)} sprites "
          f"({len(pixels)} bytes), palette {used + 1}/216 cells tuned, dim table {256 * LEVELS} bytes")


if __name__ == "__main__":
    main()
