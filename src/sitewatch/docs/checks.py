"""Post-render checks on built documents, and text extraction used by the checks and tests."""

import math
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from docx import Document as open_docx
from pptx import Presentation as open_pptx
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.shapes.base import BaseShape
from pptx.shapes.graphfrm import GraphicFrame
from pptx.shapes.group import GroupShape
from pptx.slide import Slide
from pptx.text.text import TextFrame, _Run  # pyright: ignore[reportPrivateUsage]
from pptx.util import Emu, Length, Pt
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

from sitewatch.docs.model import Brand

_PLACEHOLDER = re.compile(r"\[[^\[\]]+\]")
LABEL_WINDOW = 80  # characters either side of a coming-soon feature mention
PLEX_PREFIX = "IBMPlex"
AVG_CHAR_EM = 0.55  # average glyph advance of IBM Plex Sans, in em, a little generous
LINE_SPACING = 1.2
DEFAULT_PPTX_PT = 18.0


# --- brand -------------------------------------------------------------------------------------


def unresolved_placeholders(brand: Brand) -> list[str]:
    """Every bracketed placeholder still left in the company data, in field order."""
    found: list[str] = []
    for value in brand.company.model_dump().values():
        found.extend(_PLACEHOLDER.findall(str(value)))
    return found


def coming_soon_violations(text: str, brand: Brand) -> list[str]:
    """Mentions of a ``coming_soon`` feature (name or alias) with no label close by.

    The label (brand ``coming_soon_label``) counts if it appears within LABEL_WINDOW characters
    before or after the mention, after whitespace is collapsed; matching ignores case.
    """
    flat = " ".join(text.split())
    folded = flat.casefold()
    label = brand.coming_soon_label.casefold()
    problems: list[str] = []
    for key, feature in brand.features.items():
        if feature.status != "coming_soon":
            continue
        seen: set[int] = set()  # "Alert routing" inside "Alert routing editor" is one mention
        for name in (feature.name, *feature.aliases):
            words = r"\s+".join(re.escape(w) for w in name.casefold().split())
            for m in re.finditer(rf"(?<!\w){words}(?!\w)", folded):
                if m.start() in seen:
                    continue
                seen.add(m.start())
                lo, hi = max(0, m.start() - LABEL_WINDOW), m.end() + LABEL_WINDOW
                if label in folded[lo:hi]:
                    continue
                context = flat[max(0, m.start() - 30) : m.end() + 30]
                problems.append(
                    f'"{feature.name}" ({key}) is coming soon but "{flat[m.start() : m.end()]}"'
                    f' has no "{brand.coming_soon_label}" label: ...{context}...'
                )
    return problems


# --- PDF ---------------------------------------------------------------------------------------


def pdf_text(path: Path) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


def _dict(obj: object) -> DictionaryObject | None:
    if isinstance(obj, IndirectObject):
        obj = obj.get_object()
    return obj if isinstance(obj, DictionaryObject) else None


def _font_problems(name: str, font: DictionaryObject) -> list[str]:
    base = str(font.get("/BaseFont", "")).lstrip("/")
    subtype = str(font.get("/Subtype", ""))
    if not base:
        return [f"font {name} ({subtype}) is not IBM Plex"]
    family = base.split("+", 1)[-1]
    problems: list[str] = []
    if not family.startswith(PLEX_PREFIX):
        problems.append(f"font {family} is not IBM Plex")
    holders = [font]
    descendants = font.get("/DescendantFonts")
    if isinstance(descendants, IndirectObject):
        descendants = descendants.get_object()
    if isinstance(descendants, ArrayObject):
        holders += [d for d in (_dict(x) for x in descendants) if d is not None]
    descriptors = [d for d in (_dict(h.get("/FontDescriptor")) for h in holders) if d is not None]
    embedded = any(k in d for d in descriptors for k in ("/FontFile", "/FontFile2", "/FontFile3"))
    if not embedded:
        problems.append(f"font {family} is not embedded")
    return problems


def check_pdf_fonts(path: Path) -> list[str]:
    """Problems if any font in the PDF is not an embedded IBM Plex face (i.e. a fallback)."""
    problems: list[str] = []
    seen: set[str] = set()
    for page in PdfReader(path).pages:
        resources = _dict(page.get("/Resources"))
        fonts = _dict(resources.get("/Font")) if resources is not None else None
        if fonts is None:
            continue
        for name, ref in fonts.items():
            font = _dict(ref)
            if font is None:
                continue
            for problem in _font_problems(str(name), font):
                if problem not in seen:
                    seen.add(problem)
                    problems.append(f"{path.name}: {problem}")
    return problems


def check_page_count(path: Path, target: int, tol: int = 2) -> list[str]:
    """Problem if the PDF page count (or PPTX slide count) is outside target ± tol."""
    if path.suffix == ".pptx":
        count, unit = len(open_pptx(str(path)).slides), "slide"
    else:
        count, unit = len(PdfReader(path).pages), "page"
    if abs(count - target) <= tol:
        return []
    plural = "" if count == 1 else "s"
    return [f"{path.name}: {count} {unit}{plural}, target {target} ±{tol}"]


# --- PPTX --------------------------------------------------------------------------------------


def _shapes(shapes: Iterable[BaseShape]) -> list[BaseShape]:
    flat: list[BaseShape] = []
    for shape in shapes:
        if isinstance(shape, GroupShape):
            flat.extend(_shapes(shape.shapes))
        else:
            flat.append(shape)
    return flat


def _text_frames(slide: Slide) -> list[tuple[BaseShape, TextFrame]]:
    found: list[tuple[BaseShape, TextFrame]] = []
    for shape in _shapes(slide.shapes):
        if shape.has_text_frame:
            frame: TextFrame = cast(Any, shape).text_frame
            found.append((shape, frame))
    return found


def pptx_text(path: Path) -> str:
    """All slide text, including tables and speaker notes."""
    out: list[str] = []
    for slide in open_pptx(str(path)).slides:
        out.extend(frame.text for _, frame in _text_frames(slide))
        for shape in _shapes(slide.shapes):
            if isinstance(shape, GraphicFrame) and shape.has_table:
                for row in shape.table.rows:
                    out.extend(cell.text for cell in row.cells)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            out.append(notes.text if notes is not None else "")
    return "\n".join(out)


def _font_pt(run: _Run) -> float | None:
    size: Length | None = cast(Any, run).font.size
    return None if size is None else size.pt


def check_pptx_fit(path: Path) -> list[str]:
    """Problems for text frames whose estimated text height exceeds the frame.

    Frames with auto-size (shrink text or grow shape) are skipped. The estimate wraps each
    paragraph at frame width / (font size x AVG_CHAR_EM) characters and stacks lines at
    font size x LINE_SPACING plus paragraph spacing.
    """
    problems: list[str] = []
    for index, slide in enumerate(open_pptx(str(path)).slides, 1):
        for shape, tf in _text_frames(slide):
            if tf.auto_size in (MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT, MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE):
                continue
            if not tf.text.strip():
                continue
            width = Emu(int(shape.width or 0) - tf.margin_left - tf.margin_right).pt
            height = Emu(int(shape.height or 0) - tf.margin_top - tf.margin_bottom).pt
            need = 0.0
            for para in tf.paragraphs:
                sizes = [pt for pt in (_font_pt(r) for r in para.runs) if pt is not None]
                size = max(sizes) if sizes else (para.font.size or Pt(DEFAULT_PPTX_PT)).pt
                per_line = max(1, int(width / (size * AVG_CHAR_EM)))
                lines = max(1, math.ceil(len(para.text) / per_line))
                need += lines * size * LINE_SPACING
                for spacing in (para.space_before, para.space_after):
                    if spacing is not None:
                        need += spacing.pt
            if need > height:
                problems.append(
                    f"{path.name}: slide {index}: text in {shape.name!r} needs about"
                    f" {need / 72:.2f} in but the frame is {height / 72:.2f} in"
                )
    return problems


# --- DOCX --------------------------------------------------------------------------------------


def docx_text(path: Path) -> str:
    """Body paragraphs, table cells, and every header and footer."""
    doc = open_docx(str(path))
    out = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            out.extend(cell.text for cell in row.cells)
    for section in doc.sections:
        for part in (section.header, section.footer):
            out.extend(p.text for p in part.paragraphs)
    return "\n".join(out)
