"""Plain-text cleaning shared by the console and the enricher (no web dependencies)."""

import re
import unicodedata

DESCRIPTION_MAX = 1000  # characters of AI description the console accepts
_SPACE = re.compile(r"\s+")


def clean_text(text: str) -> str:
    """Line breaks and tabs become spaces; every other control or format character (C0, DEL,
    C1, zero-width, bidi overrides) is dropped; whitespace is collapsed."""
    out: list[str] = []
    for ch in text:
        if ch in "\t\n\r\v\f":
            out.append(" ")
        elif unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"):
            out.append(ch)
    return _SPACE.sub(" ", "".join(out)).strip()
