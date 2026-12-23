"""Drawing helpers for the decks: text frames, boxes, arrows, pictures and the branded theme.

Every shape gets explicit brand colors and IBM Plex Sans runs. Autoshape and connector theme
styles (``p:style``) are removed, so no theme fill, shadow or font color leaks in, and text
frames never auto-size, so ``checks.check_pptx_fit`` can verify that text fits.
"""

import importlib
import math
from typing import Any, cast

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.shapes.autoshape import Shape
from pptx.slide import Slide
from pptx.text.text import TextFrame, _Paragraph  # pyright: ignore[reportPrivateUsage]
from pptx.util import Emu, Inches, Pt

from sitewatch.docs.model import Brand
from sitewatch.docs.text import Run, Runs

SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)
BLANK_LAYOUT = 6
# Same heuristic as checks.check_pptx_fit, so frames sized here pass the fit check.
AVG_CHAR_EM, LINE_SPACING = 0.55, 1.2
INSET_Y = Inches(0.05)  # top and bottom text inset; free text boxes have no side inset


def rgb(hex_color: str) -> RGBColor:
    value = hex_color.lstrip("#")
    return RGBColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def plain_runs(text: str, bold: bool = False) -> Runs:
    return (Run(text, bold=bold),)


def text_height(paras: list[tuple[str, float, float]], width: int) -> int:
    """Estimated frame height (EMU) for (text, size pt, space after pt) paragraphs."""
    usable = Emu(width).pt
    need = 0.0
    for text, size, after in paras:
        per_line = max(1, int(usable / (size * AVG_CHAR_EM)))
        lines = max(1, math.ceil(len(text) / per_line))
        need += lines * size * LINE_SPACING + after
    return int(Pt(need)) + 2 * INSET_Y + Inches(0.04)  # a little slack


def _drop_style(shape: Any) -> None:
    style = shape._element.find(qn("p:style"))
    if style is not None:
        shape._element.remove(style)


class Deck:
    def __init__(self, brand: Brand) -> None:
        self.brand = brand
        self.colors = brand.colors
        self.prs = Presentation()
        self.prs.slide_width = SLIDE_W
        self.prs.slide_height = SLIDE_H
        brand_theme(self.prs, brand)

    def new_slide(self) -> Slide:
        return self.prs.slides.add_slide(self.prs.slide_layouts[BLANK_LAYOUT])

    # --- text --------------------------------------------------------------------------------

    def frame(
        self, slide: Slide, left: int, top: int, width: int, height: int, name: str
    ) -> TextFrame:
        box = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
        box.name = name
        tf = box.text_frame
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
        # no side inset: text lines up with the shapes at the margin
        cast(Any, tf).margin_left = cast(Any, tf).margin_right = 0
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
            if r.sup:
                rpr: Any = run._r.get_or_add_rPr()  # pyright: ignore[reportPrivateUsage]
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
        indent = int(Pt(size * 1.1))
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


# --- theme (the deck master, generated here rather than kept as a binary template) -------------

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def brand_theme(prs: Any, brand: Brand) -> None:
    """Theme fonts IBM Plex Sans and theme colors from the brand, so slides a user adds later
    in PowerPoint start in the brand look."""
    etree: Any = importlib.import_module("lxml.etree")  # untyped; python-pptx depends on it
    part: Any = prs.slide_master.part.part_related_by(RT.THEME)
    root: Any = etree.fromstring(part.blob)
    c = brand.colors
    scheme = {
        "dk1": c.ink,
        "lt1": c.white,
        "dk2": c.navy,
        "lt2": c.panel,
        "accent1": c.navy,
        "accent2": c.ink_2,
        "accent3": c.muted,
        "accent4": c.line,
        "accent5": c.panel,
        "accent6": c.alert_red,
        "hlink": c.navy,
        "folHlink": c.muted,
    }
    clr: Any = root.find(f".//{{{_A}}}clrScheme")
    assert clr is not None
    clr.set("name", brand.product)
    for tag, value in scheme.items():
        slot: Any = clr.find(f"{{{_A}}}{tag}")
        assert slot is not None
        for child in list(slot):
            slot.remove(child)
        etree.SubElement(slot, f"{{{_A}}}srgbClr", val=value.lstrip("#").upper())
    fonts: Any = root.find(f".//{{{_A}}}fontScheme")
    assert fonts is not None
    fonts.set("name", brand.product)
    for tag in ("majorFont", "minorFont"):
        latin: Any = fonts.find(f"{{{_A}}}{tag}/{{{_A}}}latin")
        assert latin is not None
        latin.set("typeface", brand.font.family)
    part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
