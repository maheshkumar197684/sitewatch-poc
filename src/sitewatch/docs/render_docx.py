"""DOCX output: the styled, editable twin of the PDF (same headings, text and screenshots)."""

from pathlib import Path
from typing import Any, cast

from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.styles.style import ParagraphStyle
from docx.text.paragraph import Paragraph

from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.prepare import prepare
from sitewatch.docs.text import Block, Bullets, Para, Run, Runs

PAGE_W, PAGE_H = Inches(8.5), Inches(11)
MARGIN = Inches(0.75)
CONTENT_W = PAGE_W - 2 * MARGIN


def _rgb(hex_color: str) -> RGBColor:
    value = hex_color.lstrip("#")
    return RGBColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def _style(doc: DocxDocument, name: str) -> ParagraphStyle:
    names = [s.name for s in doc.styles]
    if name not in names:
        return cast(ParagraphStyle, doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH))  # pyright: ignore[reportUnknownMemberType]
    return cast(ParagraphStyle, doc.styles[name])


def _force_font(rpr: Any, family: str) -> None:
    """Name ``family`` for every script and drop theme fonts, which Word would prefer."""
    fonts: Any = rpr.get_or_add_rFonts()
    for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        fonts.attrib.pop(qn(f"w:{attr}"), None)
    for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(f"w:{attr}"), family)


def _styles(doc: DocxDocument, brand: Brand) -> None:
    family, colors = brand.font.family, brand.colors
    sizes = {
        "Normal": 10.5,
        "Title": 26,
        "Subtitle": 13,
        "Heading 1": 16,
        "Heading 2": 12,
        "List Bullet": 10.5,
        "Caption": 8.5,
    }
    for name, size in sizes.items():
        font = _style(doc, name).font
        font.name = family
        font.size = Pt(size)
        font.italic = False
        font.bold = name.startswith("Heading") or name == "Title"
        ink = {"Normal": colors.ink, "List Bullet": colors.ink, "Caption": colors.muted}
        cast(Any, font.color).rgb = _rgb(ink.get(name, colors.navy))
        _force_font(cast(Any, _style(doc, name).element).get_or_add_rPr(), family)
    # Every other style with its own fonts (Heading 3, table styles, ...) and the defaults too,
    # so text a reader adds in Word is IBM Plex Sans as well.
    root: Any = doc.styles.element
    for rpr in root.xpath("w:docDefaults/w:rPrDefault/w:rPr | .//w:rPr[w:rFonts]"):
        _force_font(rpr, family)


def _runs(para: Paragraph, runs: Runs) -> None:
    for r in runs:
        run = para.add_run(r.text)
        run.bold = r.bold or None
        if r.sup:
            run.font.superscript = True


def _block(doc: DocxDocument, block: Block) -> None:
    if isinstance(block, Para):
        _runs(doc.add_paragraph(), block.runs)
    elif isinstance(block, Bullets):
        for item in block.items:
            _runs(doc.add_paragraph(style="List Bullet"), item)
    else:
        for card in block.cards:
            doc.add_heading(card.title, level=2)
            _runs(doc.add_paragraph(), (Run(card.subtitle),))
            for inner in card.blocks:
                _block(doc, inner)


def write_docx(doc: DocContent, brand: Brand, screens_dir: Path, out: Path) -> None:
    prepared = prepare(doc, brand, screens_dir)
    word = Document()
    section = word.sections[0]
    section.page_width, section.page_height = PAGE_W, PAGE_H
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, MARGIN)
    _styles(word, brand)
    word.core_properties.title = prepared.title
    footer = section.footer.paragraphs[0]
    footer.text = prepared.footer
    footer.style = _style(word, "Caption")

    word.add_paragraph(brand.product.upper(), style="Subtitle")
    word.add_heading(prepared.title, level=0)
    if prepared.subtitle:
        word.add_paragraph(prepared.subtitle, style="Subtitle")
    for s in prepared.sections:
        word.add_heading(s.heading, level=1)
        for block in s.blocks:
            _block(word, block)
        if s.figure is not None:
            word.add_picture(str(s.figure.path), width=CONTENT_W)
            word.add_paragraph(s.figure.caption, style="Caption")
    if prepared.footnotes:
        word.add_heading("Sources", level=1)
        for n, note in enumerate(prepared.footnotes, 1):
            word.add_paragraph(f"{n}. {note}", style="Caption")
    out.parent.mkdir(parents=True, exist_ok=True)
    word.save(str(out))
