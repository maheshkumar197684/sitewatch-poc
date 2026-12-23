"""DOCX output: the styled, editable twin of the PDF (same headings, text and screenshots).

Word styles carry the look: Title, Subtitle, Heading 1-3, List Bullet, List Number (each list
of steps has its own numbering), Note, Code, Caption and a contents field (TOC) that Word fills
in when the document opens. Tables are real Word tables; cropped screenshots are cropped in
memory, so only the part shown is embedded.
"""

import io
from pathlib import Path
from typing import Any, cast

import docx.oxml as _oxml
from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_BREAK, WD_TAB_ALIGNMENT
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.styles.style import ParagraphStyle
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph

from sitewatch.docs.assets import MONO_FAMILY
from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.prepare import Figure, Prepared, PTable, prepare
from sitewatch.docs.text import Block, Bullets, Code, Note, Para, Run, Runs, Steps


def OxmlElement(tag: str) -> Any:  # noqa: N802 - python-docx's own name; typed as Any here
    """A new WordprocessingML element (python-docx ships this factory untyped)."""
    return cast(Any, _oxml).OxmlElement(tag)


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
        "Heading 2": 12.5,
        "Heading 3": 11,
        "List Bullet": 10.5,
        "List Number": 10.5,
        "Caption": 8.5,
        "Note": 10,
        "Code": 8.5,
        "TOC Heading": 13,
        "toc 1": 10.5,
        "toc 2": 9.5,
    }
    for name, size in sizes.items():
        font = _style(doc, name).font
        font.name = family
        font.size = Pt(size)
        font.italic = False
        font.bold = name.startswith("Heading") or name in ("Title", "TOC Heading", "toc 1")
        body = (colors.ink, ("Normal", "List Bullet", "List Number", "Note", "Code", "toc 2"))
        ink = {n: body[0] for n in body[1]} | {"Caption": colors.muted}
        cast(Any, font.color).rgb = _rgb(ink.get(name, colors.navy))
        _force_font(cast(Any, _style(doc, name).element).get_or_add_rPr(), family)
    _style_details(doc, brand)
    # Every other style with its own fonts (Heading 3, table styles, ...) and the defaults too,
    # so text a reader adds in Word is IBM Plex Sans as well.
    root: Any = doc.styles.element
    for rpr in root.xpath("w:docDefaults/w:rPrDefault/w:rPr | .//w:rPr[w:rFonts]"):
        _force_font(rpr, family)


def _shade(ppr_or_tcpr: Any, fill: str) -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill.lstrip("#"))
    ppr_or_tcpr.append(shd)


def _border(parent: Any, tag: str, sides: dict[str, tuple[int, str]]) -> None:
    """``sides``: side -> (eighths of a point, color)."""
    box = OxmlElement(tag)
    for side, (size, color) in sides.items():
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:sz"), str(size))
        edge.set(qn("w:space"), "4")
        edge.set(qn("w:color"), color.lstrip("#"))
        box.append(edge)
    parent.append(box)


def _style_details(doc: DocxDocument, brand: Brand) -> None:
    """Spacing, the Note panel, the Code block and the contents styles."""
    colors = brand.colors
    for name, before, after in (
        ("Heading 1", 18, 6), ("Heading 2", 12, 4), ("Heading 3", 9, 3), ("Caption", 3, 10),
        ("List Number", 0, 3), ("List Bullet", 0, 3), ("Note", 4, 8), ("Code", 4, 8),
        ("toc 1", 6, 1), ("toc 2", 0, 1), ("TOC Heading", 0, 6),
    ):  # fmt: skip
        fmt = _style(doc, name).paragraph_format
        fmt.space_before, fmt.space_after = Pt(before), Pt(after)
    for name in ("Heading 1", "Heading 2", "Heading 3"):
        _style(doc, name).paragraph_format.keep_with_next = True
    for name in ("Note", "Code"):
        style = _style(doc, name)
        style.base_style = _style(doc, "Normal")
        ppr: Any = cast(Any, style.element).get_or_add_pPr()
        if name == "Note":
            _border(ppr, "w:pBdr", {"left": (18, colors.navy)})
        else:
            edge = (4, colors.line)
            _border(ppr, "w:pBdr", {s: edge for s in ("top", "left", "bottom", "right")})
        _shade(ppr, colors.panel)
        style.paragraph_format.left_indent = Inches(0.08)
        style.paragraph_format.right_indent = Inches(0.08)
    _style(doc, "Code").paragraph_format.keep_together = True
    _style(doc, "Code").paragraph_format.line_spacing = 1.1
    _force_font(cast(Any, _style(doc, "Code").element).get_or_add_rPr(), MONO_FAMILY)
    _style(doc, "toc 2").paragraph_format.left_indent = Inches(0.25)
    for name in ("toc 1", "toc 2", "Note", "Code"):
        _style(doc, name).base_style = _style(doc, "Normal")


def _mono(run: Any) -> None:
    run.font.name = MONO_FAMILY
    _force_font(run._r.get_or_add_rPr(), MONO_FAMILY)  # pyright: ignore[reportPrivateUsage]


def _runs(para: Paragraph, runs: Runs) -> None:
    for r in runs:
        run = para.add_run(r.text)
        run.bold = r.bold or None
        if r.sup:
            run.font.superscript = True
        if r.code:
            _mono(run)


class _Numbering:
    """Gives each list of steps its own Word numbering instance, starting at its first number."""

    def __init__(self, doc: DocxDocument) -> None:
        self._root: Any = doc.part.numbering_part.element
        style: Any = cast(Any, _style(doc, "List Number").element)
        base = style.pPr.numPr.numId.val
        num = self._root.xpath(f'w:num[@w:numId="{base}"]')[0]
        self._abstract = num.xpath("w:abstractNumId")[0].get(qn("w:val"))

    def restart(self, first: int = 1) -> int:
        ids = [int(n.get(qn("w:numId"))) for n in self._root.xpath("w:num")]
        num_id = max(ids) + 1
        num = OxmlElement("w:num")
        num.set(qn("w:numId"), str(num_id))
        abstract = OxmlElement("w:abstractNumId")
        abstract.set(qn("w:val"), self._abstract)
        num.append(abstract)
        override = OxmlElement("w:lvlOverride")
        override.set(qn("w:ilvl"), "0")
        start = OxmlElement("w:startOverride")
        start.set(qn("w:val"), str(first))
        override.append(start)
        num.append(override)
        self._root.append(num)
        return num_id


def _set_num(para: Paragraph, num_id: int) -> None:
    ppr: Any = para._p.get_or_add_pPr()  # pyright: ignore[reportPrivateUsage]
    numpr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), "0")
    nid = OxmlElement("w:numId")
    nid.set(qn("w:val"), str(num_id))
    numpr.append(ilvl)
    numpr.append(nid)
    ppr.insert(1, numpr)


def _code(doc: DocxDocument, text: str) -> None:
    para = doc.add_paragraph(style="Code")
    for i, line in enumerate(text.split("\n")):
        if i:
            para.add_run().add_break(WD_BREAK.LINE)
        _mono(para.add_run(line))


def _block(doc: DocxDocument, block: Block, numbering: _Numbering | None = None) -> None:
    if isinstance(block, Para):
        _runs(doc.add_paragraph(), block.runs)
    elif isinstance(block, Bullets):
        for item in block.items:
            _runs(doc.add_paragraph(style="List Bullet"), item)
    elif isinstance(block, Steps):
        num_id = (numbering or _Numbering(doc)).restart(block.start)
        for item in block.items:
            para = doc.add_paragraph(style="List Number")
            _set_num(para, num_id)
            _runs(para, item)
    elif isinstance(block, Note):
        _runs(doc.add_paragraph(style="Note"), block.runs)
    elif isinstance(block, Code):
        _code(doc, block.text)
    else:
        for card in block.cards:
            doc.add_heading(card.title, level=2)
            _runs(doc.add_paragraph(), (Run(card.subtitle),))
            for inner in card.blocks:
                _block(doc, inner, numbering)


def _cell(cell: Any, runs: Runs, header: bool, brand: Brand) -> None:
    para = cell.paragraphs[0]
    _runs(para, runs)
    for run in para.runs:
        run.font.size = Pt(9)
        if header:
            run.bold = True
            run.font.color.rgb = _rgb(brand.colors.navy)
    para.paragraph_format.space_after = Pt(0)


def _table(doc: DocxDocument, t: PTable, brand: Brand) -> DocxTable:
    """A ruled table: shaded header row (repeated on each page), light lines between rows."""
    table = doc.add_table(rows=1 + len(t.rows), cols=len(t.columns))
    tblpr: Any = cast(Any, table)._tbl.tblPr
    line = (4, brand.colors.line)
    _border(tblpr, "w:tblBorders", {"top": line, "bottom": line, "insideH": line})
    for i, c in enumerate(t.columns):
        cell = table.rows[0].cells[i]
        _cell(cell, c, True, brand)
        _shade(cast(Any, cell)._tc.get_or_add_tcPr(), brand.colors.panel)
    header: Any = table.rows[0]._tr.get_or_add_trPr()  # pyright: ignore[reportPrivateUsage]
    repeat = OxmlElement("w:tblHeader")
    header.append(repeat)
    for r, row in enumerate(t.rows, 1):
        cant = OxmlElement("w:cantSplit")
        cast(Any, table.rows[r])._tr.get_or_add_trPr().append(cant)
        for i, c in enumerate(row):
            _cell(table.rows[r].cells[i], c, False, brand)
            if i == 0:
                for run in table.rows[r].cells[i].paragraphs[0].runs:
                    run.bold = True
    if t.source is not None:
        _runs(doc.add_paragraph(style="Caption"), t.source)
    else:
        doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return table


def _picture(doc: DocxDocument, f: Figure, guide: bool) -> None:
    width = Inches(f.display_width_in()) if guide else CONTENT_W
    doc.add_picture(io.BytesIO(f.png_bytes()), width=width)
    pic_para = doc.paragraphs[-1]
    pic_para.paragraph_format.keep_with_next = True
    doc.add_paragraph(f.caption, style="Caption")


def _add_el(para: Paragraph, el: Any) -> None:
    """Appends a raw element (field character or instruction) inside a new run."""
    cast(Any, para.add_run())._r.append(el)


def _field(para: Paragraph, instruction: str, cached: str = "") -> None:
    """A complex field (PAGE, TOC...) with an optional cached result."""

    def char(kind: str) -> None:
        el = OxmlElement("w:fldChar")
        el.set(qn("w:fldCharType"), kind)
        _add_el(para, el)

    char("begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {instruction} "
    _add_el(para, instr)
    char("separate")
    para.add_run(cached)
    char("end")


def _contents(word: DocxDocument, prepared: Prepared) -> None:
    """A TOC field over Heading 1-2. Its cached text lists the headings; Word adds the page
    numbers when it updates the field on opening (settings: updateFields)."""
    word.add_paragraph("Contents", style="TOC Heading")
    entries = [(s.level, s.heading) for s in prepared.sections if s.level <= 2]
    if prepared.footnotes:
        entries.append((1, "Sources"))
    first = word.add_paragraph(style=f"toc {entries[0][0]}")
    begin_runs = OxmlElement("w:fldChar")
    begin_runs.set(qn("w:fldCharType"), "begin")
    _add_el(first, begin_runs)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-2" \\h \\z \\u '
    _add_el(first, instr)
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    _add_el(first, sep)
    first.add_run(entries[0][1])
    last = first
    for level, heading in entries[1:]:
        last = word.add_paragraph(heading, style=f"toc {level}")
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    _add_el(last, end)
    settings: Any = word.settings.element
    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    settings.append(update)
    last.add_run().add_break(WD_BREAK.PAGE)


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
    guide = doc.kind == "guide"
    if guide:
        # "Page N" at a right tab on the margin (Caption has no Footer tab stops of its own)
        tabs: Any = footer.paragraph_format.tab_stops  # python-docx leaves position untyped
        tabs.add_tab_stop(CONTENT_W, WD_TAB_ALIGNMENT.RIGHT)
        footer.add_run("\tPage ")
        _field(footer, "PAGE", "1")

    word.add_paragraph(brand.product.upper(), style="Subtitle")
    word.add_heading(prepared.title, level=0)
    if prepared.subtitle:
        word.add_paragraph(prepared.subtitle, style="Subtitle")
    if doc.contents and prepared.sections:
        _contents(word, prepared)
    numbering = _Numbering(word)
    for i, s in enumerate(prepared.sections):
        heading = word.add_heading(s.heading, level=s.level)
        if s.new_page and i > 0:
            heading.paragraph_format.page_break_before = True
        for block in s.blocks:
            _block(word, block, numbering)
        if s.table is not None:
            _table(word, s.table, brand)
        for f in s.all_figures:
            _picture(word, f, guide)
    if prepared.footnotes:
        sources = word.add_heading("Sources", level=1)
        if guide:
            sources.paragraph_format.page_break_before = True
        for n, note in enumerate(prepared.footnotes, 1):
            word.add_paragraph(f"{n}. {note}", style="Caption")
    out.parent.mkdir(parents=True, exist_ok=True)
    word.save(str(out))
