"""Self-built image captcha: SVG strokes, no readable text, one-time, 2 minutes."""

from __future__ import annotations

import base64
import math
import secrets

ALPHABET = "2345679ACEFHKMNPRTUWXY"
LENGTH = 4
TTL = 120

# Polylines on a 10 x 14 grid (y down).
GLYPHS = {
    "2": [[(0, 3), (2, 0), (8, 0), (10, 3), (10, 5), (0, 14), (10, 14)]],
    "3": [[(0, 1), (10, 0), (4, 6), (10, 8), (10, 12), (7, 14), (0, 13)]],
    "4": [[(8, 14), (8, 0), (0, 10), (10, 10)]],
    "5": [[(10, 0), (1, 0), (0, 6), (7, 5), (10, 8), (10, 12), (7, 14), (0, 13)]],
    "6": [[(9, 0), (3, 2), (0, 8), (1, 13), (5, 14), (9, 12), (10, 9), (6, 7), (0, 9)]],
    "7": [[(0, 0), (10, 0), (3, 14)]],
    "9": [[(10, 5), (4, 7), (0, 5), (1, 1), (5, 0), (10, 2), (10, 8), (6, 14), (1, 14)]],
    "A": [[(0, 14), (5, 0), (10, 14)], [(2, 9), (8, 9)]],
    "C": [[(10, 1), (5, 0), (1, 3), (0, 7), (1, 11), (5, 14), (10, 13)]],
    "E": [[(10, 0), (0, 0), (0, 14), (10, 14)], [(0, 7), (7, 7)]],
    "F": [[(10, 0), (0, 0), (0, 14)], [(0, 7), (7, 7)]],
    "H": [[(0, 0), (0, 14)], [(10, 0), (10, 14)], [(0, 7), (10, 7)]],
    "K": [[(0, 0), (0, 14)], [(10, 0), (0, 8)], [(3, 6), (10, 14)]],
    "M": [[(0, 14), (0, 0), (5, 8), (10, 0), (10, 14)]],
    "N": [[(0, 14), (0, 0), (10, 14), (10, 0)]],
    "P": [[(0, 14), (0, 0), (8, 0), (10, 2), (10, 5), (8, 7), (0, 7)]],
    "R": [[(0, 14), (0, 0), (8, 0), (10, 2), (10, 5), (8, 7), (0, 7)], [(5, 7), (10, 14)]],
    "T": [[(0, 0), (10, 0)], [(5, 0), (5, 14)]],
    "U": [[(0, 0), (0, 11), (3, 14), (7, 14), (10, 11), (10, 0)]],
    "W": [[(0, 0), (2, 14), (5, 5), (8, 14), (10, 0)]],
    "X": [[(0, 0), (10, 14)], [(10, 0), (0, 14)]],
    "Y": [[(0, 0), (5, 7), (10, 0)], [(5, 7), (5, 14)]],
}
assert set(GLYPHS) == set(ALPHABET)

WIDTH, HEIGHT = 160, 60


def _rand(low: float, high: float) -> float:
    return low + (high - low) * secrets.randbelow(10_000) / 10_000


def answer() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))


def render(text: str) -> str:
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}"><rect width="100%" height="100%" fill="#f4f1ea"/>'
    ]
    for _ in range(6):  # noise curves
        x1, y1, x2, y2 = _rand(0, 40), _rand(0, HEIGHT), _rand(120, WIDTH), _rand(0, HEIGHT)
        cx, cy = _rand(40, 120), _rand(-20, HEIGHT + 20)
        parts.append(
            f'<path d="M{x1:.1f} {y1:.1f} Q{cx:.1f} {cy:.1f} {x2:.1f} {y2:.1f}" '
            f'stroke="#{secrets.randbelow(0x666666) + 0x777777:06x}" '
            'stroke-width="1.4" fill="none"/>'
        )
    for index, char in enumerate(text):
        scale = _rand(2.4, 3.0)
        angle = math.radians(_rand(-22, 22))
        ox = 14 + index * 36 + _rand(-3, 3)
        oy = 8 + _rand(-4, 6)
        cos, sin = math.cos(angle), math.sin(angle)
        colour = f"#{secrets.randbelow(0x555555):06x}"
        for stroke in GLYPHS[char]:
            points = []
            for x, y in stroke:
                x, y = (x - 5) * scale + _rand(-1.2, 1.2), (y - 7) * scale + _rand(-1.2, 1.2)
                px = ox + 15 + x * cos - y * sin
                py = oy + 21 + x * sin + y * cos
                points.append(f"{px:.1f} {py:.1f}")
            parts.append(
                f'<path d="M{" L".join(points)}" stroke="{colour}" '
                f'stroke-width="{_rand(2.6, 3.6):.1f}" '
                'fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
            )
    for _ in range(40):  # speckles
        parts.append(
            f'<circle cx="{_rand(0, WIDTH):.1f}" cy="{_rand(0, HEIGHT):.1f}" '
            f'r="{_rand(0.6, 1.6):.1f}" '
            f'fill="#{secrets.randbelow(0x999999):06x}"/>'
        )
    parts.append("</svg>")
    return "data:image/svg+xml;base64," + base64.b64encode("".join(parts).encode()).decode()


def normalize(value: str) -> str:
    return "".join(value.split()).upper()
