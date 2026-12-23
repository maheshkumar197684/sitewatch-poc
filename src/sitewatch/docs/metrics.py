"""IBM Plex Sans text metrics from the console's own font files, for sizing and checking slides.

PowerPoint sets single-spaced text at the font's line height, which for Plex is
(usWinAscent + usWinDescent) / unitsPerEm = 1.30 em, and wraps a paragraph word by word at the
frame width. Both are measured here from the glyph advances, so the deck renderer
(``pptx_kit.text_height``) and the fit check (``checks.check_pptx_fit``) agree, and both stay a
little conservative: lines wrap at FILL of the width, so a line that fills a frame almost
exactly counts as two (renderers differ by a few percent in kerning and justification).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

from fontTools.ttLib import TTFont  # pyright: ignore[reportMissingTypeStubs]

from sitewatch.docs.render_pdf import FONTS_DIR

FILL = 0.95  # a line may use at most this share of the frame width

# (text, size in points, bold) for each run of a paragraph
Segment = tuple[str, float, bool]


@dataclass(frozen=True)
class _Face:
    advances: dict[int, float]  # code point -> advance in em
    fallback: float
    line_height: float  # em


@cache
def _face(bold: bool) -> _Face:
    name = "Bold" if bold else "Regular"
    font: Any = TTFont(str(FONTS_DIR / f"IBMPlexSans-{name}.woff2"), lazy=True)
    upm = font["head"].unitsPerEm
    metrics = font["hmtx"].metrics
    advances = {cp: metrics[glyph][0] / upm for cp, glyph in font.getBestCmap().items()}
    os2 = font["OS/2"]
    face = _Face(
        advances=advances,
        fallback=advances.get(ord("M"), 0.6),
        line_height=(os2.usWinAscent + os2.usWinDescent) / upm,
    )
    font.close()
    return face


def line_height() -> float:
    """PowerPoint's single line spacing for IBM Plex Sans, in em (1.30)."""
    return _face(False).line_height


def text_width(text: str, size: float, bold: bool = False) -> float:
    """Width in points of ``text`` set in IBM Plex Sans at ``size`` points."""
    face = _face(bold)
    return sum(face.advances.get(ord(ch), face.fallback) for ch in text) * size


def _words(segments: Iterable[Segment]) -> list[tuple[float, float]]:
    """(width of the word, width of the space before it) for each word, across runs."""
    words: list[tuple[float, float]] = []
    pending_space = 0.0
    current = 0.0
    for text, size, bold in segments:
        for i, part in enumerate(text.split(" ")):
            if i:  # a space: close the word in progress
                if current:
                    words.append((current, pending_space))
                    current, pending_space = 0.0, 0.0
                pending_space += text_width(" ", size, bold)
            if part:
                current += text_width(part, size, bold)
    if current:
        words.append((current, pending_space))
    return words


def line_widths(segments: Sequence[Segment], width: float) -> list[float]:
    """Greedy word wrap at FILL x ``width`` points: the width of each line, in points."""
    avail = width * FILL
    lines: list[float] = []
    current = 0.0
    for word, space in _words(segments):
        if current and current + space + word > avail:
            lines.append(current)
            current = word
        else:
            current += (space if current else 0.0) + word
    lines.append(current)
    return lines


def count_lines(segments: Sequence[Segment], width: float) -> int:
    return len(line_widths(segments, width))
