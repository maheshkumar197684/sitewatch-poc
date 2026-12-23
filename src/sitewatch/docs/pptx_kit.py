"""Drawing helpers for the decks: slide geometry, text frames, boxes, arrows and placeholders.

Every shape gets explicit brand colors and IBM Plex Sans runs (US English). Autoshape and
connector theme styles (``p:style``) are removed, so no theme fill, shadow or font color leaks
in, and text frames never auto-size, so ``checks.check_pptx_fit`` can verify that text fits.
Frame heights come from ``text_height``, which measures text with the same IBM Plex Sans
metrics as the fit check (``metrics``). The master and its two layouts are in ``pptx_master``.
"""

import uuid
from typing import Any, cast

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.shapes.autoshape import Shape
from pptx.slide import Slide
from pptx.text.text import TextFrame, _Paragraph  # pyright: ignore[reportPrivateUsage]
from pptx.util import Emu, Inches, Pt

from sitewatch.docs.metrics import Segment, count_lines, line_height
from sitewatch.docs.model import Brand
from sitewatch.docs.text import Run, Runs

# 16:9 widescreen, exactly as PowerPoint sizes it (13.333 x 7.5 in)
SLIDE_W, SLIDE_H = Emu(12192000), Emu(6858000)
MARGIN = Inches(0.7)
FULL_W = SLIDE_W - 2 * MARGIN
RULE_TOP, RULE_W, RULE_H = Inches(0.55), Inches(0.6), Inches(0.06)
TITLE_TOP = Inches(0.68)
FOOTER_TOP, FOOTER_H = Inches(7.02), Inches(0.32)
NUMBER_W = Inches(1.0)
TITLE_PT, FOOTER_PT = 30, 10
INSET_Y = Inches(0.05)  # top and bottom text inset; free text boxes have no side inset
SLACK = Inches(0.06)
LANG = "en-US"
LAYOUT_TITLE_ONLY, LAYOUT_BLANK = "Title Only", "Blank"

# (text or runs, size pt, space after pt) for each paragraph of a frame
Paragraph = tuple[str | Runs, float, float]


def rgb(hex_color: str) -> RGBColor:
    value = hex_color.lstrip("#")
    return RGBColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def plain_runs(text: str, bold: bool = False) -> Runs:
    return (Run(text, bold=bold),)


def _segments(text: str | Runs, size: float, bold: bool) -> list[Segment]:
    if isinstance(text, str):
        return [(text, size, bold)]
    return [(r.text, size * 0.6 if r.sup else size, bold or r.bold) for r in text]


def lines_height(paras: list[Paragraph], width: int, bold: bool = False, indent: int = 0) -> int:
    """Height (EMU) of the paragraphs' lines and spacing in a frame ``width`` EMU wide.

    ``indent`` is the bullet indent (marL) of every paragraph. Lines are measured as the fit
    check measures them, so a frame sized from this passes it.
    """
    usable = Emu(width - indent).pt
    lh = line_height()
    need = 0.0
    for text, size, after in paras:
        need += count_lines(_segments(text, size, bold), usable) * size * lh + after
    return int(Pt(need))


def text_height(paras: list[Paragraph], width: int, bold: bool = False, indent: int = 0) -> int:
    """Frame height (EMU) for the paragraphs: their lines, the frame insets and a little slack."""
    return lines_height(paras, width, bold, indent) + 2 * INSET_Y + SLACK


def _drop_style(shape: Any) -> None:
    style = shape._element.find(qn("p:style"))
    if style is not None:
        shape._element.remove(style)


def _set_frame(tf: TextFrame, side: int = 0) -> None:
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    cast(Any, tf).margin_left = cast(Any, tf).margin_right = side
    tf.margin_top = tf.margin_bottom = INSET_Y


def _next_id(slide: Slide) -> int:
    tree: Any = slide.shapes._spTree  # pyright: ignore[reportPrivateUsage]
    ids = [int(e.get("id")) for e in tree.iter(qn("p:cNvPr")) if e.get("id", "").isdigit()]
    return max(ids, default=1) + 1


class Deck:
    def __init__(self, brand: Brand, footer: str = "") -> None:
        from sitewatch.docs.pptx_master import brand_master  # it imports this module

        self.brand = brand
        self.colors = brand.colors
        self.prs = Presentation()
        brand_master(self.prs, brand, footer)

    def new_slide(self, navy: bool = False) -> Slide:
        """A slide on the Title Only layout (accent rule, title, footer rule). A navy slide
        hides the layout's rules and gets a navy background."""
        layout = next(x for x in self.prs.slide_layouts if x.name == LAYOUT_TITLE_ONLY)
        slide = self.prs.slides.add_slide(layout)
        if navy:
            cast(Any, slide).element.set("showMasterSp", "0")
            fill = slide.background.fill
            fill.solid()
            fill.fore_color.rgb = rgb(self.colors.navy)
        return slide

    # --- text --------------------------------------------------------------------------------

    def frame(
        self, slide: Slide, left: int, top: int, width: int, height: int, name: str
    ) -> TextFrame:
        box = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
        box.name = name
        tf = box.text_frame
        _set_frame(tf)  # no side inset: text lines up with the shapes at the margin
        return tf

    def title(self, slide: Slide, left: int, top: int, width: int, height: int) -> TextFrame:
        """The slide's title placeholder, placed and sized like a frame."""
        shape: Any = slide.shapes.title
        assert shape is not None, "the Title Only layout has a title placeholder"
        shape.name = "Title"
        shape.left, shape.top, shape.width, shape.height = (
            Emu(left), Emu(top), Emu(width), Emu(height)
        )  # fmt: skip
        tf: TextFrame = shape.text_frame
        _set_frame(tf)
        tf.vertical_anchor = MSO_ANCHOR.TOP
        return tf

    def footer(self, slide: Slide, text: str, number: int | None, color: str) -> None:
        """Footer and slide number placeholders; the number is a slidenum field."""
        tf = self._placeholder(
            slide, "ftr", 11, "Footer", MARGIN, FOOTER_TOP, FULL_W - NUMBER_W, FOOTER_H
        )
        self.text(tf, [plain_runs(text)], FOOTER_PT, color)
        if number is None:
            return
        tf = self._placeholder(
            slide, "sldNum", 12, "Slide number", MARGIN + FULL_W - NUMBER_W, FOOTER_TOP,
            NUMBER_W, FOOTER_H,
        )  # fmt: skip
        para = tf.paragraphs[0]
        para.alignment = PP_ALIGN.RIGHT
        p: Any = cast(Any, para)._p
        fld: Any = cast(Any, parse_xml)(
            f'<a:fld {nsdecls("a")} id="{{{str(uuid.uuid5(uuid.NAMESPACE_OID, "slidenum"))}}}"'
            f' type="slidenum"><a:rPr lang="{LANG}" sz="{FOOTER_PT * 100}"><a:solidFill>'
            f'<a:srgbClr val="{color.lstrip("#").upper()}"/></a:solidFill>'
            f'<a:latin typeface="{self.brand.font.family}"/></a:rPr><a:t>{number}</a:t></a:fld>'
        )
        p.append(fld)

    def _placeholder(
        self, slide: Slide, kind: str, idx: int, name: str, left: int, top: int, width: int,
        height: int,
    ) -> TextFrame:  # fmt: skip
        """A slide placeholder of the layout's ``kind`` (footer, slide number) at a position."""
        sp: Any = cast(Any, parse_xml)(
            f'<p:sp {nsdecls("a", "p")}><p:nvSpPr><p:cNvPr id="{_next_id(slide)}"'
            f' name="{name}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr>'
            f'<p:ph type="{kind}" sz="quarter" idx="{idx}"/></p:nvPr></p:nvSpPr><p:spPr>'
            f'<a:xfrm><a:off x="{left}" y="{top}"/><a:ext cx="{width}" cy="{height}"/></a:xfrm>'
            "</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>"
        )
        tree: Any = slide.shapes._spTree  # pyright: ignore[reportPrivateUsage]
        tree.append(sp)
        shape: Any = next(s for s in slide.shapes if s.name == name)
        tf: TextFrame = shape.text_frame
        _set_frame(tf)
        tf.vertical_anchor = MSO_ANCHOR.TOP
        return tf

    def runs(
        self, para: _Paragraph, runs: Runs, size: float, color: str, bold: bool = False
    ) -> None:
        previous_sup = False
        for r in runs:
            run = para.add_run()
            # adjacent footnote marks read "2,3", not "23"
            run.text = f",{r.text}" if r.sup and previous_sup else r.text
            previous_sup = r.sup
            font = run.font
            font.name = self.brand.font.family
            font.size = Pt(size * 0.6 if r.sup else size)
            font.bold = bold or r.bold
            font.color.rgb = rgb(color)
            rpr: Any = run._r.get_or_add_rPr()  # pyright: ignore[reportPrivateUsage]
            rpr.set("lang", LANG)
            if r.sup:
                rpr.set("baseline", "30000")

    def text(
        self,
        tf: TextFrame,
        lines: list[Runs],
        size: float,
        color: str,
        bold: bool = False,
        bullet: bool = False,
        space_after: float = 0,
        append: bool = False,
        align: PP_ALIGN | None = None,
    ) -> None:
        """Write one paragraph per line; ``append`` adds after text already in the frame."""
        for i, line in enumerate(lines):
            para = tf.add_paragraph() if append or i else tf.paragraphs[0]
            if space_after:
                para.space_after = Pt(space_after)
            if align is not None:
                para.alignment = align
            if bullet:
                self.bullet(para, size)
            self.runs(para, line, size, color, bold)

    def bullet(self, para: _Paragraph, size: float) -> None:
        """A real bullet (a:buChar) in navy, so the deck stays editable in PowerPoint."""
        ppr: Any = cast(Any, para)._p.get_or_add_pPr()
        indent = bullet_indent(size)
        ppr.set("marL", str(indent))
        ppr.set("indent", str(-indent))
        clr = ppr.makeelement(qn("a:buClr"), {})
        clr.append(clr.makeelement(qn("a:srgbClr"), {"val": self.colors.navy.lstrip("#")}))
        ppr.append(clr)
        ppr.append(ppr.makeelement(qn("a:buChar"), {"char": "•"}))

    # --- shapes ------------------------------------------------------------------------------

    def rect(
        self,
        slide: Slide,
        left: int,
        top: int,
        width: int,
        height: int,
        name: str,
        fill: str | None = None,
        line: str | None = None,
    ) -> Shape:
        shape = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Emu(left), Emu(top), Emu(width), Emu(height)
        )
        _drop_style(shape)
        shape.name = name
        if fill is None:
            shape.fill.background()
        else:
            shape.fill.solid()
            shape.fill.fore_color.rgb = rgb(fill)
        if line is None:
            shape.line.fill.background()
        else:
            shape.line.color.rgb = rgb(line)
            shape.line.width = Pt(1)
        tf = shape.text_frame
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
        return shape

    def box_text(
        self,
        shape: Shape,
        lines: list[tuple[Runs, float, str]],
        anchor: MSO_ANCHOR = MSO_ANCHOR.MIDDLE,
        align: PP_ALIGN = PP_ALIGN.CENTER,
        inset: int = Inches(0.12),
    ) -> None:
        """Text inside a shape: (runs, size, color) per paragraph."""
        tf = shape.text_frame
        tf.vertical_anchor = anchor
        cast(Any, tf).margin_left = cast(Any, tf).margin_right = inset
        tf.margin_top = tf.margin_bottom = Inches(0.06)
        for i, (runs, size, color) in enumerate(lines):
            para = tf.add_paragraph() if i else tf.paragraphs[0]
            para.alignment = align
            if i:
                para.space_before = Pt(2)
            self.runs(para, runs, size, color)

    def arrow(self, slide: Slide, x1: int, y1: int, x2: int, y2: int, name: str) -> None:
        conn = slide.shapes.add_connector(
            MSO_CONNECTOR.STRAIGHT, Emu(x1), Emu(y1), Emu(x2), Emu(y2)
        )
        _drop_style(conn)
        conn.name = name
        conn.line.color.rgb = rgb(self.colors.ink_2)
        conn.line.width = Pt(1.75)
        ln: Any = cast(Any, conn.line)._get_or_add_ln()
        ln.append(ln.makeelement(qn("a:tailEnd"), {"type": "triangle", "w": "med", "len": "med"}))


def bullet_indent(size: float) -> int:
    return int(Pt(size * 1.1))
