"""Content text: brand tokens and the small markdown subset.

Paragraphs, ``- `` bullets, ``1. `` numbered steps, ``> `` notes, fenced code blocks, **bold**,
`code` and [^key] footnotes. Code is kept verbatim: no tokens, bold or footnotes inside it.

Every renderer consumes the parsed form, so the PDF, PPTX and DOCX carry the same words. Text is
kept as plain strings here; each renderer escapes for its own output format.
"""

import re
import textwrap
from dataclasses import dataclass
from typing import Literal

from sitewatch.docs.model import Brand, BuildError

_TOKEN = re.compile(r"\{\{\s*([\w:-]+)\s*\}\}")
_INLINE = re.compile(r"(`[^`]+`|\*\*.+?\*\*|\[\^[\w-]+\])")
_BULLET = re.compile(r"^\s*[-*]\s+")
_STEP = re.compile(r"^\s*\d+\.\s+")
_NOTE = re.compile(r"^\s*>\s?")
_FENCE = re.compile(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```[ \t]*$", re.MULTILINE | re.DOTALL)
_ASCII_WS = re.compile(r"[ \t\r\n\f\v]+")
COMPANY_TOKENS = ("legal_name", "website", "email", "phone", "address")
PLACEHOLDERS = ("[Company legal name]", "[Website]", "[Email]", "[Phone]", "[Address]")


@dataclass(frozen=True)
class Run:
    text: str
    bold: bool = False
    sup: bool = False
    code: bool = False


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
class Steps:
    """A numbered list of steps, numbered from ``start``. A list right after a code block
    continues the list before that block, so a procedure keeps its numbers around commands."""

    items: tuple[Runs, ...]
    start: int = 1
    kind: Literal["steps"] = "steps"


@dataclass(frozen=True)
class Note:
    """A short note set apart from the text, e.g. "What you'll see"."""

    runs: Runs
    kind: Literal["note"] = "note"


@dataclass(frozen=True)
class Code:
    """A block of commands or file contents, shown verbatim in a monospaced font."""

    text: str
    kind: Literal["code"] = "code"


@dataclass(frozen=True)
class Card:
    title: str
    subtitle: str
    blocks: tuple["Para | Bullets", ...]


@dataclass(frozen=True)
class Cards:
    cards: tuple[Card, ...]
    kind: Literal["cards"] = "cards"


Body = Para | Bullets | Steps | Note | Code
Block = Body | Cards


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
        if piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            runs.append(Run(piece[1:-1], code=True))
        elif piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            runs.append(Run(resolve_tokens(piece[2:-2], brand, where), bold=True))
        elif piece.startswith("[^"):
            runs.append(Run(str(notes.number(piece[2:-1], where)), sup=True))
        else:
            runs.append(Run(resolve_tokens(piece, brand, where)))
    return tuple(runs)


LineKind = Literal["para", "bullet", "step", "note"]


def _chunk_lines(chunk: str) -> list[tuple[LineKind, str]]:
    """(kind, text) per logical line; indented lines continue the bullet or step above."""
    lines: list[tuple[LineKind, str]] = []
    for line in chunk.splitlines():
        if not line.strip():
            continue
        if _BULLET.match(line):
            lines.append(("bullet", _BULLET.sub("", line)))
        elif _STEP.match(line):
            lines.append(("step", _STEP.sub("", line)))
        elif _NOTE.match(line):
            lines.append(("note", _NOTE.sub("", line)))
        elif lines and lines[-1][0] in ("bullet", "step") and line.startswith((" ", "\t")):
            lines[-1] = (lines[-1][0], f"{lines[-1][1]} {line.strip()}")
        else:
            lines.append(("para", line.strip()))
    return lines


def _group_block(
    kind: LineKind, group: list[str], brand: Brand, notes: Footnotes, where: str
) -> Body:
    if kind == "bullet":
        return Bullets(tuple(parse_inline(i, brand, notes, where) for i in group))
    if kind == "step":
        return Steps(tuple(parse_inline(i, brand, notes, where) for i in group))
    runs = parse_inline(" ".join(group), brand, notes, where)
    return Note(runs) if kind == "note" else Para(runs)


def _parse_prose(text: str, brand: Brand, notes: Footnotes, where: str) -> list[Body]:
    blocks: list[Body] = []
    for chunk in re.split(r"\n\s*\n", text.strip()):
        group: list[str] = []
        group_kind: LineKind = "para"
        sentinel: tuple[LineKind, str] = ("para", "")  # flushes the last group
        for kind, line in [*_chunk_lines(chunk), sentinel]:
            if group and (kind != group_kind or not line):
                blocks.append(_group_block(group_kind, group, brand, notes, where))
                group = []
            if line:
                group.append(line)
                group_kind = kind
    return blocks


def parse_body(text: str, brand: Brand, notes: Footnotes, where: str) -> list[Body]:
    """Blank lines separate paragraphs; ``- `` bullets; ``1. `` steps; ``> `` notes; fenced
    code blocks; **bold**; `code`; [^key]. Consecutive lines of one kind form one block."""
    blocks: list[Body] = []
    pos = 0
    for m in _FENCE.finditer(text):
        blocks += _parse_prose(text[pos : m.start()], brand, notes, where)
        blocks.append(Code(textwrap.dedent(m.group(1)).rstrip("\n")))
        pos = m.end()
    blocks += _parse_prose(text[pos:], brand, notes, where)
    return _continue_steps(blocks)


def _continue_steps(blocks: list[Body]) -> list[Body]:
    out: list[Body] = []
    for b in blocks:
        if isinstance(b, Steps) and len(out) >= 2 and isinstance(out[-1], Code):
            prev = out[-2]
            if isinstance(prev, Steps):
                b = Steps(b.items, start=prev.start + len(prev.items))
        out.append(b)
    return out


def plain(runs: Runs) -> str:
    return "".join(r.text for r in runs)
