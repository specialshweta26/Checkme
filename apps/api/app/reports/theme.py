"""Colours and type shared by decks and reports. The chart colours pass a colour-blind check in this order."""

from __future__ import annotations

INK = "0B1F3A"  # titles, dark surfaces
TEXT = "1F2A3C"
MUTED = "5B6779"
RULE = "D5DBE4"
GRID = "E6EAF0"
TINT = "F2F5F9"
REST = "B4BFCE"  # what isn't highlighted
WHITE = "FFFFFF"
ACCENT = "1D5FD1"
SERIES = [ACCENT, "0E9F8E", "D97706", "8B5CF6", "BE3A6B"]
TONE = {"good": "12805C", "bad": "C0362C", "watch": "B45309", "": MUTED}
LEVEL = {"low": "12805C", "medium": "B45309", "high": "C0362C"}
SCORE = {"low": 1, "medium": 2, "high": 3}
HEAD = "Georgia"
BODY = "Arial"


def rgb(color: str) -> tuple[int, int, int]:
    return int(color[:2], 16), int(color[2:4], 16), int(color[4:], 16)


def light(color: str) -> bool:
    r, g, b = rgb(color)
    return 0.299 * r + 0.587 * g + 0.114 * b > 150


def mix(color: str, share: float, other: str = WHITE) -> str:
    return "".join(f"{round(a * share + b * (1 - share)):02X}" for a, b in zip(rgb(color), rgb(other), strict=True))


def series_colors(accent: str = "") -> list[str]:
    """The brand's colour first, when one is given and dark enough to read on white."""
    if not accent or light(accent):
        return list(SERIES)
    return [accent, *[c for c in SERIES[1:] if c != accent]]


def severity(likelihood: str, impact: str) -> str:
    score = SCORE[likelihood] * SCORE[impact]
    return "high" if score >= 6 else "medium" if score >= 3 else "low"
