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
from sitewatch.docs.text import placeholders_in_text as placeholders_in_text  # re-export
from sitewatch.docs.text import unresolved_placeholders as unresolved_placeholders  # re-export

LABEL_WINDOW = 30  # max characters between a coming-soon mention and its label
PLEX_PREFIX = "IBMPlex"
AVG_CHAR_EM = 0.55  # average glyph advance of IBM Plex Sans, in em, a little generous
LINE_SPACING = 1.2
DEFAULT_PPTX_PT = 18.0


# --- brand -------------------------------------------------------------------------------------


def coming_soon_violations(text: str, brand: Brand) -> list[str]:
    """Mentions of a ``coming_soon`` feature (name or alias) that lack their own label.

    Whitespace is collapsed and case ignored. Each "Coming soon" label (brand
    ``coming_soon_label``) satisfies one mention only: the first unlabeled mention it follows
    within LABEL_WINDOW characters ("Live video (Coming soon)"), else the next mention within
    LABEL_WINDOW characters after it (a "Coming soon" badge before a heading). Another mention in
    between breaks the pairing.
    """
    flat = " ".join(text.split())
    folded = flat.casefold()
    label = brand.coming_soon_label.casefold()
    mentions: dict[int, tuple[int, str, str]] = {}  # start -> (end, key, matched text)
    for key, feature in brand.features.items():
        if feature.status != "coming_soon":
            continue
        for name in (feature.name, *feature.aliases):
            words = r"\s+".join(re.escape(w) for w in name.casefold().split())
            for m in re.finditer(rf"(?<!\w){words}(?!\w)", folded):
                # "Alert routing" inside "Alert routing editor" is one mention: keep the longest
                if m.start() not in mentions or mentions[m.start()][0] < m.end():
                    mentions[m.start()] = (m.end(), key, flat[m.start() : m.end()])
    labels = [m.start() for m in re.finditer(re.escape(label), folded)]
    order = sorted(mentions)
    used: set[int] = set()
    labeled: set[int] = set()

    def between(lo: int, hi: int) -> bool:
        return any(lo < start < hi for start in order)

    for start in order:  # label after the mention
        end = mentions[start][0]
        for lab in labels:
            if lab not in used and end <= lab <= end + LABEL_WINDOW and not between(start, lab):
                used.add(lab)
                labeled.add(start)
                break
    for start in order:  # label before the mention
        if start in labeled:
            continue
        for lab in labels:
            lab_end = lab + len(label)
            near = start - LABEL_WINDOW <= lab_end <= start
            if lab not in used and near and not between(lab, start):
                used.add(lab)
                labeled.add(start)
                break
    problems: list[str] = []
    for start in order:
        if start in labeled:
            continue
        end, key, matched = mentions[start]
        context = flat[max(0, start - 30) : end + 30]
        problems.append(
            f'"{brand.features[key].name}" ({key}) is coming soon but "{matched}"'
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


def font_problems(name: str, font: DictionaryObject) -> list[str]:
    """Problems with one PDF font dictionary: not IBM Plex, or not embedded."""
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


def _resource_fonts(
    resources: DictionaryObject | None, visited: set[int]
) -> Iterable[tuple[str, DictionaryObject]]:
    """(name, font) for a resources dict, recursing into Form XObjects and their resources.

    ``visited`` holds the object numbers of Form XObjects already walked (guards cycles).
    """
    if resources is None:
        return
    fonts = _dict(resources.get("/Font"))
    if fonts is not None:
        for name, ref in fonts.items():
            font = _dict(ref)
            if font is not None:
                yield str(name), font
    xobjects = _dict(resources.get("/XObject"))
    if xobjects is None:
        return
    for ref in xobjects.values():
        if isinstance(ref, IndirectObject):
            if ref.idnum in visited:
                continue
            visited.add(ref.idnum)
        xobject = _dict(ref)
        if xobject is not None and xobject.get("/Subtype") == "/Form":
            yield from _resource_fonts(_dict(xobject.get("/Resources")), visited)


def check_pdf_fonts(path: Path) -> list[str]:
    """Problems if any font in the PDF (pages and Form XObjects) is not embedded IBM Plex."""
    problems: list[str] = []
    seen: set[str] = set()
    visited: set[int] = set()
    for page in PdfReader(path).pages:
        for name, font in _resource_fonts(_dict(page.get("/Resources")), visited):
            for problem in font_problems(name, font):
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


def _text_need(tf: TextFrame, width: float) -> float:
    """Estimated text height in points for a frame (or table cell) ``width`` points wide."""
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
    return need


def _table_problems(path: Path, index: int, shape: GraphicFrame) -> list[str]:
    """A table grows row by row to fit its text: flag one that would outgrow its frame."""
    table = shape.table
    widths = [int(col.width) for col in table.columns]
    total = 0.0
    for row in table.rows:
        need = 0.0
        for i, cell in enumerate(row.cells):
            width = Emu(widths[i] - cell.margin_left - cell.margin_right).pt
            pad = Emu(cell.margin_top + cell.margin_bottom).pt
            need = max(need, _text_need(cell.text_frame, width) + pad)
        total += max(Emu(int(row.height)).pt, need)
    height = Emu(int(shape.height or 0)).pt
    if total <= height + 0.5:  # rounding: row heights are whole EMUs
        return []
    return [
        f"{path.name}: slide {index}: table {shape.name!r} needs about {total / 72:.2f} in"
        f" but the frame is {height / 72:.2f} in"
    ]


def check_pptx_fit(path: Path) -> list[str]:
    """Problems for text frames, and tables, whose estimated text height exceeds the frame.

    Frames with auto-size (shrink text or grow shape) are skipped. The estimate wraps each
    paragraph at frame width / (font size x AVG_CHAR_EM) characters and stacks lines at
    font size x LINE_SPACING plus paragraph spacing. Table rows are sized the same way.
    """
    problems: list[str] = []
    for index, slide in enumerate(open_pptx(str(path)).slides, 1):
        for shape in _shapes(slide.shapes):
            if isinstance(shape, GraphicFrame) and shape.has_table:
                problems += _table_problems(path, index, shape)
        for shape, tf in _text_frames(slide):
            if tf.auto_size in (MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT, MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE):
                continue
            if not tf.text.strip():
                continue
            width = Emu(int(shape.width or 0) - tf.margin_left - tf.margin_right).pt
            height = Emu(int(shape.height or 0) - tf.margin_top - tf.margin_bottom).pt
            need = _text_need(tf, width)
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
