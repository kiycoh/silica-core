#!/usr/bin/env python3
"""Emit the two README banners.

    python3 scripts/build_banners.py

The banner is the word on a plate, the one silica-agent's README carries
(owner, 2026-12-14), with this distribution's name in its label. Until then it
was the hexagon mark beside SILICA | CORE in Lato Light. The floor around the
plate is transparent: the plate itself is opaque (see `ground`) and throws a
soft shadow on the embedding page, so it stands off that page, whatever the
page's colour is. A slab drawn in dots alone, with no fill,
was pushed first the same day and the owner came back to this one. The word is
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
# The rest is the banner's plate. `face` is the ink's opacity at the top and the
# foot of the plate and `edge` the same for its 1px rim: graphite is lit from
# above, so both fade downward, and paper has no lighter value than the page to
# light a rim with, so its rim and face darken toward the foot instead.
# `shadow` is the feColorMatrix that turns the plate's alpha into its shadow,
# the ink's hue on paper and black on graphite. `relief` is the side of the
# engraving that prints: each theme has one ink, so graphite can only print the
# slopes that face the light and paper only those that face away. Both read as
# one stone lit from the top left.
# `ground` is GitHub's default page for the theme, painted under the plate and
# nowhere else. The plate was translucent until 2026-12-14, when the owner saw
# the graphite file on a light page: a browser set to dark picks it by
# prefers-color-scheme whatever the page's own colour is, and a white word on a
# plate that takes the page's white is a grey slab. On its own ground the plate
# is pixel for pixel what it was; on the other it is a whole plate of its own
# theme. Around the plate the banner stays transparent.
PAPER = dict(file="banner-light.svg", ink="#0E1A33", sig="#0F52BA", face=(0.03, 0.06), edge=(0.10, 0.16), relief=-1, ground="#FFFFFF",
             shadow="0 0 0 0 .05  0 0 0 0 .1  0 0 0 0 .2  0 0 0 .26 0")
GRAPHITE = dict(file="banner.svg", ink="#F4F5F7", sig="#8DB3FF", face=(0.055, 0.03), edge=(0.30, 0.05), relief=1, ground="#0D1117",
                shadow="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 .55 0")

# Host Grotesk 1.003 (SIL OFL 1.1), outlined at 100 units with fontTools, no
# kerning, so the word never falls back on someone else's machine: "silica" at
# weight 560, tracked -0.01em, pen at 0 on the baseline.
WORD = "M25 1.2Q15.5 1.2 9.2 -3.3Q3 -7.8 2.1 -15.7H14Q14.7 -12.1 17.8 -10Q20.9 -7.9 25.4 -7.9Q30.1 -7.9 32.5 -9.7Q35 -11.5 35 -14.2Q35 -16.3 33.3 -17.5Q31.7 -18.7 27.4 -19.3Q25.7 -19.6 23.4 -20Q21.1 -20.4 19.4 -20.7Q15.6 -21.4 12.2 -23.1Q8.8 -24.9 6.7 -27.9Q4.6 -30.8 4.6 -35.3Q4.6 -41.9 9.6 -46.3Q14.5 -50.8 23.6 -50.8Q32.7 -50.8 38.2 -46.8Q43.7 -42.7 44.4 -35H33.1Q32.8 -38.4 30.1 -40.1Q27.4 -41.7 23.6 -41.7Q19.6 -41.7 17.3 -40.1Q15 -38.5 15 -36Q15 -31.8 22.1 -30.5Q23.1 -30.4 24.7 -30.1Q26.2 -29.9 27.7 -29.6Q29.3 -29.4 30.4 -29.2Q33.1 -28.8 35.8 -27.9Q38.5 -27.1 40.8 -25.5Q43.1 -24 44.5 -21.5Q45.8 -19 45.8 -15.2Q45.8 -10.4 43.4 -6.7Q40.9 -3 36.3 -0.9Q31.7 1.2 25 1.2ZM53.3 0V-49.6H64.9V0ZM53.2 -58.3V-70.3H65.2V-58.3ZM73.5 0V-72H85.1V0ZM93.7 0V-49.6H105.3V0ZM93.6 -58.3V-70.3H105.6V-58.3ZM137.2 1.2Q129.8 1.2 124 -2.1Q118.2 -5.4 114.9 -11.3Q111.6 -17.1 111.6 -24.8Q111.6 -32.5 114.9 -38.3Q118.2 -44.2 124 -47.5Q129.8 -50.8 137.2 -50.8Q146.5 -50.8 152.8 -45.9Q159.2 -41.1 161 -32.7H148.8Q147.9 -36.5 144.7 -38.7Q141.5 -40.9 137.1 -40.9Q133.5 -40.9 130.3 -39Q127.2 -37.1 125.3 -33.5Q123.4 -30 123.4 -24.8Q123.4 -19.7 125.3 -16.1Q127.2 -12.5 130.3 -10.6Q133.5 -8.7 137.1 -8.7Q141.5 -8.7 144.7 -10.8Q147.9 -13 148.8 -16.9H161Q159.3 -8.8 152.9 -3.8Q146.5 1.2 137.2 1.2ZM184.2 1.2Q178.5 1.2 174.4 -0.8Q170.4 -2.9 168.3 -6.3Q166.2 -9.7 166.2 -13.7Q166.2 -21.6 171.9 -25.8Q177.6 -30.1 186.8 -30.1Q191.1 -30.1 194.3 -29.5Q197.5 -28.9 199.6 -28.2V-30.5Q199.6 -36.1 196.5 -38.8Q193.4 -41.5 188.4 -41.5Q184.6 -41.5 181.8 -40Q178.9 -38.5 178.2 -34.6H167Q167.6 -39.9 170.6 -43.5Q173.6 -47.1 178.3 -49Q182.9 -50.8 188.4 -50.8Q199.3 -50.8 205.2 -45.4Q211.2 -40 211.2 -30.5V-18Q211.2 -14.3 211.6 -12.5Q212.1 -10.7 213.1 -10.3Q214.2 -9.8 215.9 -9.8H216.4V0H213.9Q208.8 0 205.4 -1.5Q202 -2.9 200.6 -7.3Q198.2 -3.6 194.1 -1.2Q190 1.2 184.2 1.2ZM186.6 -7.8Q190.2 -7.8 192.8 -9.5Q195.4 -11.2 197 -14.1Q198.6 -17 199 -20.4Q196.9 -21 193.9 -21.6Q191 -22.2 188 -22.2Q183.1 -22.2 180.5 -20.1Q177.9 -18 177.9 -14.6Q177.9 -11.6 180.2 -9.7Q182.5 -7.8 186.6 -7.8Z"
WORD_X1, ASCENDER = 216.4, 72.0  # the ink's right edge and the l's ascender, read off the outline

# The banner is drawn at the size the README shows it, so one dither cell is
# 2 CSS px there and lands on whole device pixels at 1x and
# 2x. 720 and not the 900 of the overview under it: GitHub's README column narrows
# with the window, and a banner wider than its column is scaled, which blurs
# every dot.
BANNER_W, BANNER_H, CELL = 720, 220, 2
PLATE_X0, PLATE_Y0, PLATE_X1, PLATE_Y1 = 14, 10, 706, 194  # 26px under it for the shadow
PLATE_RADIUS = 14
# A 12-unit i-dot becomes 16px, eight cells. The word's box then sits 40px from
# the plate's left edge and 42px under its top.
WORD_K = 4 / 3
WORD_X, WORD_BASELINE = 54, 148
# The shells are a struck flint's: they spread from a point of percussion off
# the plate's lower right corner, widen as they travel and die out before the
# word, so no dot lands under a letter.
STRIKE_X, STRIKE_Y = 700, 250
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


def depth_inside_plate(x: float, y: float) -> float:
    """Distance from the plate's rounded edge, positive inside it."""
    qx = abs(x - (PLATE_X0 + PLATE_X1) / 2) - (PLATE_X1 - PLATE_X0) / 2 + PLATE_RADIUS
    qy = abs(y - (PLATE_Y0 + PLATE_Y1) / 2) - (PLATE_Y1 - PLATE_Y0) / 2 + PLATE_RADIUS
    return -(math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - PLATE_RADIUS)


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


def shell_cells(relief: int) -> list[list[bool]]:
    """The flint's shells as lit cells: a height field, shaded from the top left,
    printed by Atkinson error diffusion, which is how the identity prints an
    engraving (the Written tier), and not through a Bayer screen, which would
    say Proposed. `relief` picks the slopes that print (see the themes)."""
    noise = value_noise(7)
    calm_until = WORD_X + WORD_X1 * WORD_K + 6  # 6px past the word's last letter

    def height(x: float, y: float) -> float:
        # a real shell is not a compass circle: the noise bends each one by up to 5px
        r = math.hypot(x - STRIKE_X, (y - STRIKE_Y) * 1.15) + 10 * (noise(x / 70, y / 70) - 0.5)
        swell = smoothstep(calm_until, calm_until + 144, x)
        return swell * 5.0 * math.cos(2 * math.pi * r / (13 + r / 16)) * (0.55 + 0.45 * noise(x / 120 + 9, y / 120))

    cols, rows = BANNER_W // CELL, BANNER_H // CELL
    grey = [[0.0] * cols for _ in range(rows)]
    for gy in range(rows):
        for gx in range(cols):
            x, y = gx * CELL + CELL / 2, gy * CELL + CELL / 2
            if depth_inside_plate(x, y) <= 3:  # the rim keeps 3px clear of print
                continue
            hx = (height(x + 1, y) - height(x - 1, y)) / 2
            hy = (height(x, y + 1) - height(x, y - 1)) / 2
            more_light_than_flat = (-hx * LIGHT_X - hy * LIGHT_Y + LIGHT_Z) / math.sqrt(hx * hx + hy * hy + 1) - LIGHT_Z
            grey[gy][gx] = min(1, max(0, relief * more_light_than_flat) * 1.5) ** 0.85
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


def plate(t: dict) -> str:
    """The ground, the shadow, the face over them and the rim. The shadow is
    not cut out under the face. The draft did cut it with a mask, but the preview the owner
    picked from (their screenshot, 2026-12-14) shows the shadow through the
    face, grey-blue on a white page, and that is the plate they chose."""
    w, h = PLATE_X1 - PLATE_X0, PLATE_Y1 - PLATE_Y0
    box = f'x="{PLATE_X0}" y="{PLATE_Y0}" width="{w}" height="{h}" rx="{PLATE_RADIUS}"'

    def fade(name: str, top: float, foot: float) -> str:
        return (f'<linearGradient id="{name}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{t["ink"]}" '
                f'stop-opacity="{top}"/><stop offset="1" stop-color="{t["ink"]}" stop-opacity="{foot}"/></linearGradient>')

    return (f'<defs>{fade("face", *t["face"])}{fade("edge", *t["edge"])}'
            f'<filter id="shadow" x="-5%" y="-10%" width="110%" height="140%"><feGaussianBlur in="SourceAlpha" '
            f'stdDeviation="9"/><feOffset dy="10"/><feColorMatrix values="{t["shadow"]}"/></filter></defs>'
            f'<rect {box} fill="{t["ground"]}"/><rect {box} filter="url(#shadow)"/><rect {box} fill="url(#face)"/>'
            f'<rect x="{PLATE_X0 + .5}" y="{PLATE_Y0 + .5}" width="{w - 1}" height="{h - 1}" rx="{PLATE_RADIUS - .5}" '
            f'fill="none" stroke="url(#edge)"/>')


def banner(t: dict) -> str:
    """The banner is embedded as an <img>, so currentColor has nothing to
    inherit and each theme states its own ink."""
    word, dots = word_and_dots()
    place = f'transform="translate({WORD_X} {WORD_BASELINE}) scale({WORD_K:.4f})"'
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {BANNER_W} {BANNER_H}" width="{BANNER_W}" '
            f'height="{BANNER_H}" role="img" aria-label="Silica Core"><title>Silica Core</title>{plate(t)}'
            f'<path fill="{t["ink"]}" d="{cells_path(shell_cells(t["relief"]))}"/>'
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
