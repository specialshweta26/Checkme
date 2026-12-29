"""How much room text takes, so it can be sized to its box. PowerPoint only shrinks text once someone edits it, and the
server has no fonts installed, so widths come from Arial's own metrics (1/1000 em)."""

from __future__ import annotations

import unicodedata

_W = {
    " ": 278, "!": 278, '"': 355, "#": 556, "$": 556, "%": 889, "&": 667, "'": 191, "(": 333, ")": 333, "*": 389, "+": 584,
    ",": 278, "-": 333, ".": 278, "/": 278, ":": 278, ";": 278, "<": 584, "=": 584, ">": 584, "?": 556, "@": 1015,
    "A": 667, "B": 667, "C": 722, "D": 722, "E": 667, "F": 611, "G": 778, "H": 722, "I": 278, "J": 500, "K": 667, "L": 556,
    "M": 833, "N": 722, "O": 778, "P": 667, "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722, "V": 667, "W": 944, "X": 667,
    "Y": 667, "Z": 611, "f": 278, "i": 222, "j": 222, "k": 500, "l": 222, "m": 833, "r": 333, "s": 500, "t": 278, "v": 500,
    "w": 722, "x": 500, "y": 500, "z": 500, "c": 500, "–": 556, "—": 1000, "·": 333, "•": 350, "₹": 556, "−": 584,
}  # fmt: skip
LEADING = 1.2


def width(text: str, size: float, bold: bool = False, serif: bool = False) -> float:
    """Inches."""
    total = 0
    for ch in text:
        if ch in _W:
            total += _W[ch]
        elif unicodedata.combining(ch):
            continue
        elif unicodedata.east_asian_width(ch) in "WF":
            total += 1000
        else:
            total += 556 if ord(ch) < 0x250 else 620
    return total / 1000 * size / 72 * (1.07 if bold else 1.0) * (1.08 if serif else 1.0)


def lines(text: str, size: float, wide: float, bold: bool = False, serif: bool = False) -> int:
    count = 0
    for para in (text or "").split("\n"):
        used, rows = 0.0, 1
        for word in para.split(" "):
            w = width(word, size, bold, serif)
            gap = width(" ", size, bold, serif) if used else 0
            if used and used + gap + w > wide:
                rows, used = rows + 1, w
            else:
                used += gap + w
            while used > wide > 0:  # one word longer than the line
                rows, used = rows + 1, used - wide
        count += rows
    return count


def height(text: str, size: float, wide: float, bold: bool = False, serif: bool = False) -> float:
    return lines(text, size, wide, bold, serif) * size * LEADING / 72


def longest(text: str, size: float, bold: bool = False, serif: bool = False) -> float:
    """The widest word: a word cut in two reads as a mistake."""
    return max((width(word, size, bold, serif) for word in (text or "").split()), default=0.0)


def fit(text: str, wide: float, tall: float, most: float, least: float, bold: bool = False, serif: bool = False) -> tuple[float, bool]:
    """(the largest size that fits, whether it fits at all)."""
    def fits(size: float) -> bool:
        return height(text, size, wide, bold, serif) <= tall and longest(text, size, bold, serif) <= wide

    size = most
    while size > least:
        if fits(size):
            return size, True
        size -= 0.5
    return least, fits(least)
