"""Content text: brand tokens and the small markdown subset (paragraphs, bullets, bold, footnotes).

Every renderer consumes the parsed form, so the PDF, PPTX and DOCX carry the same words. Text is
kept as plain strings here; each renderer escapes for its own output format.
"""

import re
from dataclasses import dataclass
from typing import Literal

from sitewatch.docs.model import Brand, BuildError

_TOKEN = re.compile(r"\{\{\s*([\w:-]+)\s*\}\}")
_INLINE = re.compile(r"(\*\*.+?\*\*|\[\^[\w-]+\])")
_BULLET = re.compile(r"^\s*[-*]\s+")
_ASCII_WS = re.compile(r"[ \t\r\n\f\v]+")
COMPANY_TOKENS = ("legal_name", "website", "email", "phone", "address")
PLACEHOLDERS = ("[Company legal name]", "[Website]", "[Email]", "[Phone]", "[Address]")


@dataclass(frozen=True)
class Run:
    text: str
    bold: bool = False
    sup: bool = False


Runs = tuple[Run, ...]


@dataclass(frozen=True)
class Para:
    runs: Runs
    kind: Literal["para"] = "para"


@dataclass(frozen=True)
class Bullets:
    items: tuple[Runs, ...]
    kind: Literal["bullets"] = "bullets"


@dataclass(frozen=True)
class Card:
    title: str
    subtitle: str
    blocks: tuple["Para | Bullets", ...]


@dataclass(frozen=True)
class Cards:
    cards: tuple[Card, ...]
    kind: Literal["cards"] = "cards"


Block = Para | Bullets | Cards


def placeholders_in_text(text: str) -> list[str]:
    """The known placeholder strings (PLACEHOLDERS, any case) that appear in ``text``."""
    folded = " ".join(text.split()).casefold()
    return [p for p in PLACEHOLDERS if p.casefold() in folded]


def unresolved_placeholders(brand: Brand) -> list[str]:
    """Known placeholders still left in the company data, in PLACEHOLDERS order."""
    return placeholders_in_text("\n".join(brand.company.model_dump().values()))


def feature_label(brand: Brand, key: str, where: str) -> str:
    feature = brand.features.get(key)
    if feature is None:
        raise BuildError(f"{where}: unknown feature {key!r}")
    if feature.status == "coming_soon":
        return f"{feature.name} ({brand.coming_soon_label})"
    return feature.name


def resolve_tokens(text: str, brand: Brand, where: str) -> str:
    """Replace ``{{legal_name}}``-style and ``{{feature:key}}`` tokens with brand values."""

    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name.startswith("feature:"):
            return feature_label(brand, name.removeprefix("feature:"), where)
        if name in COMPANY_TOKENS:
            return str(getattr(brand.company, name))
        if name == "product":
            return brand.product
        if name == "pricing":
            return brand.pricing_label
        raise BuildError(f"{where}: unknown token {{{{{name}}}}}")

    return _TOKEN.sub(sub, text)


class Footnotes:
    """Numbers footnote keys in order of first use across one document."""

    def __init__(self, texts: dict[str, str]) -> None:
        self._texts = texts
        self.order: list[str] = []

    def number(self, key: str, where: str) -> int:
        if key not in self._texts:
            raise BuildError(f"{where}: unknown footnote [^{key}]")
        if key not in self.order:
            self.order.append(key)
        return self.order.index(key) + 1

    def text(self, number: int) -> str:
        return self._texts[self.order[number - 1]]


def parse_inline(text: str, brand: Brand, notes: Footnotes, where: str) -> Runs:
    runs: list[Run] = []
    # Collapse ASCII whitespace only, so non-breaking spaces (U+00A0) survive.
    for piece in _INLINE.split(_ASCII_WS.sub(" ", text).strip(" ")):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            runs.append(Run(resolve_tokens(piece[2:-2], brand, where), bold=True))
        elif piece.startswith("[^"):
            runs.append(Run(str(notes.number(piece[2:-1], where)), sup=True))
        else:
            runs.append(Run(resolve_tokens(piece, brand, where)))
    return tuple(runs)


def _chunk_lines(chunk: str) -> list[tuple[bool, str]]:
    """(is_bullet, text) per logical line; indented lines continue the bullet above."""
    lines: list[tuple[bool, str]] = []
    for line in chunk.splitlines():
        if not line.strip():
            continue
        if _BULLET.match(line):
            lines.append((True, _BULLET.sub("", line)))
        elif lines and lines[-1][0] and line.startswith((" ", "\t")):
            lines[-1] = (True, f"{lines[-1][1]} {line.strip()}")
        else:
            lines.append((False, line.strip()))
    return lines


def parse_body(text: str, brand: Brand, notes: Footnotes, where: str) -> list[Para | Bullets]:
    """Blank lines separate paragraphs; ``- `` or ``* `` lines are bullets; **bold**; [^key]."""
    blocks: list[Para | Bullets] = []
    for chunk in re.split(r"\n\s*\n", text.strip()):
        group: list[str] = []
        group_is_bullets = False
        for is_bullet, line in [*_chunk_lines(chunk), (False, "")]:  # sentinel flushes
            if group and (is_bullet != group_is_bullets or not line):
                if group_is_bullets:
                    items = tuple(parse_inline(i, brand, notes, where) for i in group)
                    blocks.append(Bullets(items))
                else:
                    blocks.append(Para(parse_inline(" ".join(group), brand, notes, where)))
                group = []
            if line:
                group.append(line)
                group_is_bullets = is_bullet
    return blocks


def plain(runs: Runs) -> str:
    return "".join(r.text for r in runs)
