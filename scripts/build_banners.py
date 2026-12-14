#!/usr/bin/env python3
"""Emit the two README banners.

    python3 scripts/build_banners.py

The banner is the word on a slab printed in relief, the one silica-agent's
README carries (owner, 2026-12-14), with this distribution's name in its label.
Until then it was the hexagon mark beside SILICA | CORE in Lato Light. Nothing
is filled: the slab, its bevel and its shadow are one-bit dots of the theme's
ink, and the second ink is whatever page embeds the file, which is what makes
the slab stand off that page and not off a ground of its own. The word is
"silica" in Host Grotesk with both i-dots in the signal, sapphire and no longer
the teal of the old mark, so the two repositories read as one product.

An SVG loaded as an image (which is what the README does, through GitHub's camo
proxy) runs in secure static mode and cannot fetch external resources or fonts,
so each banner carries its word as outlines and its print as one path, which is
why the banners are generated and not hand-edited.

The mark's files stay in assets/ (silica-mark.svg and its favicon cut), but
nothing here reads them any more. The jobs that copied them into the GUI, the
site and the tabs went with the old banner: none of those folders exists in
this repository, so they had only ever skipped.

ponytail: everything under the themes is a copy of silica-agent's
assets/build_banners.py, kept in step by hand, and the two drift the first
time one is edited alone. Two copies is the ceiling: when a third repository
needs this banner, the generator moves to one place and each repository runs
it from there.
"""

import math
import random
from pathlib import Path

ASSETS = Path(__file__).parent.parent / "assets"

# The identity's two inks and its one hue at two stops: no single chromatic
# value clears AA on both a near-white and a near-black ground. The i-dots carry
# the signal, the word and the print carry the ink.
# The rest is the banner's relief. `relief` is the side of the engraving that
# prints: each theme has one ink, so graphite can only print the slopes that
# face the light and paper only those that face away. Both read as one stone
# lit from the top left. `grain` is the faint tone of the slab's face, which
# Atkinson prints as a scatter: on graphite it is what tells the face from the
# page along the two edges that print nothing. `cast` is the strength of the
# shadow the slab throws on the page, and graphite has none because no ink of
# its is darker than a dark page.
PAPER = dict(file="banner-light.svg", ink="#0E1A33", sig="#0F52BA", relief=-1, grain=0.05, cast=0.42)
GRAPHITE = dict(file="banner.svg", ink="#F4F5F7", sig="#8DB3FF", relief=1, grain=0.07, cast=0.0)

# Host Grotesk 1.003 (SIL OFL 1.1), outlined at 100 units with fontTools, no
# kerning, so the word never falls back on someone else's machine: "silica" at
# weight 560, tracked -0.01em, pen at 0 on the baseline.
WORD = "M25 1.2Q15.5 1.2 9.2 -3.3Q3 -7.8 2.1 -15.7H14Q14.7 -12.1 17.8 -10Q20.9 -7.9 25.4 -7.9Q30.1 -7.9 32.5 -9.7Q35 -11.5 35 -14.2Q35 -16.3 33.3 -17.5Q31.7 -18.7 27.4 -19.3Q25.7 -19.6 23.4 -20Q21.1 -20.4 19.4 -20.7Q15.6 -21.4 12.2 -23.1Q8.8 -24.9 6.7 -27.9Q4.6 -30.8 4.6 -35.3Q4.6 -41.9 9.6 -46.3Q14.5 -50.8 23.6 -50.8Q32.7 -50.8 38.2 -46.8Q43.7 -42.7 44.4 -35H33.1Q32.8 -38.4 30.1 -40.1Q27.4 -41.7 23.6 -41.7Q19.6 -41.7 17.3 -40.1Q15 -38.5 15 -36Q15 -31.8 22.1 -30.5Q23.1 -30.4 24.7 -30.1Q26.2 -29.9 27.7 -29.6Q29.3 -29.4 30.4 -29.2Q33.1 -28.8 35.8 -27.9Q38.5 -27.1 40.8 -25.5Q43.1 -24 44.5 -21.5Q45.8 -19 45.8 -15.2Q45.8 -10.4 43.4 -6.7Q40.9 -3 36.3 -0.9Q31.7 1.2 25 1.2ZM53.3 0V-49.6H64.9V0ZM53.2 -58.3V-70.3H65.2V-58.3ZM73.5 0V-72H85.1V0ZM93.7 0V-49.6H105.3V0ZM93.6 -58.3V-70.3H105.6V-58.3ZM137.2 1.2Q129.8 1.2 124 -2.1Q118.2 -5.4 114.9 -11.3Q111.6 -17.1 111.6 -24.8Q111.6 -32.5 114.9 -38.3Q118.2 -44.2 124 -47.5Q129.8 -50.8 137.2 -50.8Q146.5 -50.8 152.8 -45.9Q159.2 -41.1 161 -32.7H148.8Q147.9 -36.5 144.7 -38.7Q141.5 -40.9 137.1 -40.9Q133.5 -40.9 130.3 -39Q127.2 -37.1 125.3 -33.5Q123.4 -30 123.4 -24.8Q123.4 -19.7 125.3 -16.1Q127.2 -12.5 130.3 -10.6Q133.5 -8.7 137.1 -8.7Q141.5 -8.7 144.7 -10.8Q147.9 -13 148.8 -16.9H161Q159.3 -8.8 152.9 -3.8Q146.5 1.2 137.2 1.2ZM184.2 1.2Q178.5 1.2 174.4 -0.8Q170.4 -2.9 168.3 -6.3Q166.2 -9.7 166.2 -13.7Q166.2 -21.6 171.9 -25.8Q177.6 -30.1 186.8 -30.1Q191.1 -30.1 194.3 -29.5Q197.5 -28.9 199.6 -28.2V-30.5Q199.6 -36.1 196.5 -38.8Q193.4 -41.5 188.4 -41.5Q184.6 -41.5 181.8 -40Q178.9 -38.5 178.2 -34.6H167Q167.6 -39.9 170.6 -43.5Q173.6 -47.1 178.3 -49Q182.9 -50.8 188.4 -50.8Q199.3 -50.8 205.2 -45.4Q211.2 -40 211.2 -30.5V-18Q211.2 -14.3 211.6 -12.5Q212.1 -10.7 213.1 -10.3Q214.2 -9.8 215.9 -9.8H216.4V0H213.9Q208.8 0 205.4 -1.5Q202 -2.9 200.6 -7.3Q198.2 -3.6 194.1 -1.2Q190 1.2 184.2 1.2ZM186.6 -7.8Q190.2 -7.8 192.8 -9.5Q195.4 -11.2 197 -14.1Q198.6 -17 199 -20.4Q196.9 -21 193.9 -21.6Q191 -22.2 188 -22.2Q183.1 -22.2 180.5 -20.1Q177.9 -18 177.9 -14.6Q177.9 -11.6 180.2 -9.7Q182.5 -7.8 186.6 -7.8Z"
# the ink's right edge, the l's ascender and how far the round letters dip under the baseline
WORD_X1, ASCENDER, OVERSHOOT = 216.4, 72.0, 1.2

# The banner is drawn at the size the README shows it, so one dither cell is
# 2 CSS px there and lands on whole device pixels at 1x and 2x. 720 and not the
# 900 of the overview under it: GitHub's README column narrows with the window,
# and a banner wider than its column is scaled, which blurs every dot.
BANNER_W, BANNER_H, CELL = 720, 204, 2
SLAB_X0, SLAB_Y0, SLAB_X1, SLAB_Y1 = 14, 10, 706, 194  # 10px of page over and under it; the shadow takes 8
SLAB_RADIUS = 14
BEVEL = 9  # the slab rises 9px over its outer 9px, a 45-degree edge
SHADOW_DX, SHADOW_DY = 5, 8  # thrown down and right, away from the light
# A 12-unit i-dot becomes 16px, eight cells. The word stands in the middle of
# the slab, because the print leaves it both ways.
WORD_K = 4 / 3
WORD_X, WORD_BASELINE = (BANNER_W - WORD_X1 * WORD_K) / 2, 148
# The print is what a struck flint carries, ripples leaving the point of
# percussion, and here the stone was struck twice, on the two i-dots (their
# centres, measured off the outlines). The ripples widen as they travel and
# start 10px clear of the word's box, so no dot lands under a letter.
DOT_CENTRES = ((59.2, -64.3), (99.6, -64.3))
LIGHT_X, LIGHT_Y, LIGHT_Z = -0.52, -0.62, 0.59  # from the top left


def word_and_dots() -> tuple[str, str]:
    """The word without its two i-dots, and the dots, so each takes its own ink."""
    parts = ["M" + p for p in WORD.split("M") if p]
    dots = [p for p in parts if "-58.3V-70.3H" in p]
    assert len(dots) == 2, dots  # the two square dots of the i's, or the split is wrong
    return "".join(p for p in parts if p not in dots), "".join(dots)


def smoothstep(low: float, high: float, x: float) -> float:
    t = min(1.0, max(0.0, (x - low) / (high - low)))
    return t * t * (3 - 2 * t)


def depth_inside_slab(x: float, y: float, dx: float = 0, dy: float = 0) -> float:
    """Distance from the slab's rounded edge, positive inside it; (dx, dy) moves the slab."""
    qx = abs(x - (SLAB_X0 + SLAB_X1) / 2 - dx) - (SLAB_X1 - SLAB_X0) / 2 + SLAB_RADIUS
    qy = abs(y - (SLAB_Y0 + SLAB_Y1) / 2 - dy) - (SLAB_Y1 - SLAB_Y0) / 2 + SLAB_RADIUS
    return -(math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - SLAB_RADIUS)


def value_noise(seed: int):
    """Smooth noise in 0..1 from a seeded lattice, so two runs write one file."""
    rnd = random.Random(seed)
    lattice = [[rnd.random() for _ in range(64)] for _ in range(64)]

    def at(x: float, y: float) -> float:
        xi, yi = math.floor(x), math.floor(y)
        fx, fy = smoothstep(0, 1, x - xi), smoothstep(0, 1, y - yi)
        a, b = lattice[yi % 64][xi % 64], lattice[yi % 64][(xi + 1) % 64]
        c, d = lattice[(yi + 1) % 64][xi % 64], lattice[(yi + 1) % 64][(xi + 1) % 64]
        return a + (b - a) * fx + (c - a) * fy + (a - b - c + d) * fx * fy

    return at


def relief_cells(t: dict) -> list[list[bool]]:
    """The slab and its ripples as lit cells: a height field, shaded from the
    top left, printed by Atkinson error diffusion, which is how the identity
    prints an engraving (the Written tier), and not through a Bayer screen,
    which would say Proposed."""
    noise = value_noise(7)
    strikes = [(WORD_X + x * WORD_K, WORD_BASELINE + y * WORD_K) for x, y in DOT_CENTRES]
    word_x1, word_y0, word_y1 = WORD_X + WORD_X1 * WORD_K, WORD_BASELINE - ASCENDER * WORD_K, WORD_BASELINE + OVERSHOOT * WORD_K

    def from_word(x: float, y: float) -> float:
        return math.hypot(max(WORD_X - x, 0, x - word_x1), max(word_y0 - y, 0, y - word_y1))

    def height(x: float, y: float) -> float:
        depth = depth_inside_slab(x, y)
        h = BEVEL * smoothstep(0, BEVEL, depth)
        # flat beside the word, and flat again before the bevel so the edge stays a clean line
        swell = smoothstep(10, 74, from_word(x, y)) * smoothstep(2, 26, depth)
        # a struck stone's ripple is not a compass circle: the noise bends each by up to 7px,
        # the two strikes' in opposite senses so they do not print as one ring drawn twice
        bend = 14 * (noise(x / 90, y / 90) - 0.5)
        for (sx, sy), sense in zip(strikes, (-1, 1)):
            r = math.hypot(x - sx, y - sy) + bend * sense
            h += swell * 5.2 / (1 + r / 150) * math.cos(2 * math.pi * r / (17 + r / 26))
        return h

    cols, rows = BANNER_W // CELL, BANNER_H // CELL
    grey = [[0.0] * cols for _ in range(rows)]
    for gy in range(rows):
        for gx in range(cols):
            x, y = gx * CELL + CELL / 2, gy * CELL + CELL / 2
            depth = depth_inside_slab(x, y)
            hx = (height(x + 1, y) - height(x - 1, y)) / 2
            hy = (height(x, y + 1) - height(x, y - 1)) / 2
            more_light_than_flat = (-hx * LIGHT_X - hy * LIGHT_Y + LIGHT_Z) * (1 / math.sqrt(hx * hx + hy * hy + 1)) - LIGHT_Z
            face = smoothstep(0, 3, depth) * smoothstep(8, 60, from_word(x, y))  # no grain within 8px of the word
            value = t["grain"] * face + max(0, t["relief"] * more_light_than_flat) * 1.25
            if t["cast"]:
                # the page the moved slab covers and the slab itself does not
                under_moved_slab = 1 - smoothstep(-16, 2, -depth_inside_slab(x, y, SHADOW_DX, SHADOW_DY))
                on_the_page = (1 - smoothstep(-1, 1, depth)) * smoothstep(0, 1, -depth + 0.5)
                value += t["cast"] * under_moved_slab * on_the_page
            grey[gy][gx] = min(1, value) ** 0.9
    lit = [[False] * cols for _ in range(rows)]
    for gy in range(rows):
        for gx in range(cols):
            lit[gy][gx] = grey[gy][gx] > 0.5
            error = (grey[gy][gx] - lit[gy][gx]) / 8  # Atkinson passes on 6/8 of the error
            for ox, oy in ((1, 0), (2, 0), (-1, 1), (0, 1), (1, 1), (0, 2)):
                if 0 <= gx + ox < cols and gy + oy < rows:
                    grey[gy + oy][gx + ox] += error
    return lit


def cells_path(lit: list[list[bool]]) -> str:
    """One path for every lit cell, each row's runs merged: a rect per cell
    would be five times the file."""
    out = []
    for gy, row in enumerate(lit):
        gx = 0
        while gx < len(row):
            if not row[gx]:
                gx += 1
                continue
            start = gx
            while gx < len(row) and row[gx]:
                gx += 1
            out.append(f"M{start * CELL} {gy * CELL}h{(gx - start) * CELL}v{CELL}h{(start - gx) * CELL}z")
    return "".join(out)


def banner(t: dict) -> str:
    """The banner is embedded as an <img>, so currentColor has nothing to
    inherit and each theme states its own ink: on the other theme's page the
    whole banner disappears, as the lockup before it did."""
    word, dots = word_and_dots()
    place = f'transform="translate({WORD_X:.2f} {WORD_BASELINE}) scale({WORD_K:.4f})"'
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {BANNER_W} {BANNER_H}" width="{BANNER_W}" '
            f'height="{BANNER_H}" role="img" aria-label="Silica Core"><title>Silica Core</title>'
            f'<path fill="{t["ink"]}" d="{cells_path(relief_cells(t))}"/>'
            f'<path {place} fill="{t["ink"]}" d="{word}"/><path {place} fill="{t["sig"]}" d="{dots}"/></svg>\n')


def main() -> None:
    for theme in (GRAPHITE, PAPER):
        path = ASSETS / theme["file"]
        before = path.read_text() if path.exists() else ""
        after = banner(theme)
        path.write_text(after)
        print(f"{theme['file']}: {'unchanged' if after == before else 'updated'} ({len(after) // 1024} KB)")


if __name__ == "__main__":
    main()
