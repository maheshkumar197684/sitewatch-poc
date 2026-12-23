"""PPTX output (16:9, editable): a title slide, then one slide per content slide.

Shapes are plain text boxes and pictures on the blank layout, with explicit IBM Plex Sans runs and
no auto-size, so ``checks.check_pptx_fit`` can verify that text fits its frame.
"""

from pathlib import Path
from typing import Any, cast

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.oxml.ns import qn
from pptx.slide import Slide
from pptx.text.text import TextFrame, _Paragraph  # pyright: ignore[reportPrivateUsage]
from pptx.util import Emu, Inches, Pt

from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.prepare import Figure, PSlide, prepare
from sitewatch.docs.text import Card, Para, Run, Runs

SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.6)
TITLE_TOP, TITLE_H = Inches(0.45), Inches(0.9)
BODY_TOP = Inches(1.5)
FOOTER_TOP, FOOTER_H = Inches(7.0), Inches(0.35)
SOURCES_H = Inches(0.5)
BLANK_LAYOUT = 6


def _rgb(hex_color: str) -> RGBColor:
    value = hex_color.lstrip("#")
    return RGBColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


class _Deck:
    def __init__(self, brand: Brand) -> None:
        self.brand = brand
        self.prs = Presentation()
        self.prs.slide_width = SLIDE_W
        self.prs.slide_height = SLIDE_H

    def new_slide(self) -> Slide:
        return self.prs.slides.add_slide(self.prs.slide_layouts[BLANK_LAYOUT])

    def frame(self, slide: Slide, left: int, top: int, width: int, height: int) -> TextFrame:
        box = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
        tf = box.text_frame
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
        return tf

    def runs(
        self, para: _Paragraph, runs: Runs, size: float, color: str, bold: bool = False
    ) -> None:
        for r in runs:
            run = para.add_run()
            run.text = r.text
            font = run.font
            font.name = self.brand.font.family
            font.size = Pt(size * 0.6 if r.sup else size)
            font.bold = bold or r.bold
            font.color.rgb = _rgb(color)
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
    ) -> None:
        """Write one paragraph per line; ``append`` adds after text already in the frame."""
        for i, line in enumerate(lines):
            para = tf.add_paragraph() if append or i else tf.paragraphs[0]
            if space_after:
                para.space_after = Pt(space_after)
            if bullet:
                _bullet(para, size)
            self.runs(para, line, size, color, bold)

    def footer(self, slide: Slide, text: str) -> None:
        tf = self.frame(slide, MARGIN, FOOTER_TOP, SLIDE_W - 2 * MARGIN, FOOTER_H)
        self.text(tf, [_plain(text)], 10, self.brand.colors.muted)

    def picture(
        self, slide: Slide, fig: Figure, left: int, top: int, width: int, height: int
    ) -> None:
        cap_h = Inches(0.45)
        with Image.open(fig.path) as img:
            px_w, px_h = img.size
        box_h = height - cap_h
        scale = min(width / px_w, box_h / px_h)
        w, h = int(px_w * scale), int(px_h * scale)
        pic = slide.shapes.add_picture(str(fig.path), Emu(left), Emu(top), Emu(w), Emu(h))
        pic.line.color.rgb = _rgb(self.brand.colors.line)
        tf = self.frame(slide, left, top + h + Inches(0.05), w, cap_h - Inches(0.05))
        self.text(tf, [_plain(fig.caption)], 11, self.brand.colors.muted)


def _plain(text: str) -> Runs:
    return (Run(text),)


def _bullet(para: _Paragraph, size: float) -> None:
    """A real bullet (a:buChar), so the deck stays editable in PowerPoint."""
    ppr: Any = cast(Any, para)._p.get_or_add_pPr()
    indent = int(Pt(size * 1.1))
    ppr.set("marL", str(indent))
    ppr.set("indent", str(-indent))
    ppr.append(ppr.makeelement(qn("a:buChar"), {"char": "•"}))


def _title_slide(deck: _Deck, title: str, subtitle: str, footer: str) -> None:
    colors = deck.brand.colors
    slide = deck.new_slide()
    band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(0), Emu(0), SLIDE_W, Inches(5.2))
    band.fill.solid()
    band.fill.fore_color.rgb = _rgb(colors.navy)
    band.line.fill.background()
    tf = deck.frame(slide, MARGIN, Inches(1.2), SLIDE_W - 2 * MARGIN, Inches(0.6))
    deck.text(tf, [_plain(deck.brand.product.upper())], 16, colors.white, bold=True)
    tf = deck.frame(slide, MARGIN, Inches(1.9), SLIDE_W - 2 * MARGIN, Inches(1.8))
    deck.text(tf, [_plain(title)], 40, colors.white, bold=True)
    if subtitle:
        tf = deck.frame(slide, MARGIN, Inches(3.8), SLIDE_W - 2 * MARGIN, Inches(1.0))
        deck.text(tf, [_plain(subtitle)], 20, colors.white)
    deck.footer(slide, footer)


def _cards(deck: _Deck, slide: Slide, cards: tuple[Card, ...], top: int, height: int) -> None:
    colors = deck.brand.colors
    gap = Inches(0.25)
    width = (SLIDE_W - 2 * MARGIN - gap * (len(cards) - 1)) // max(1, len(cards))
    for i, card in enumerate(cards):
        left = MARGIN + i * (width + gap)
        rule = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Emu(left), Emu(top), Emu(width), Inches(0.08)
        )
        rule.fill.solid()
        rule.fill.fore_color.rgb = _rgb(colors.navy)
        rule.line.fill.background()
        tf = deck.frame(slide, left, top + Inches(0.15), width, height - Inches(0.15))
        deck.text(tf, [_plain(card.title)], 20, colors.navy, bold=True)
        deck.text(tf, [_plain(card.subtitle)], 13, colors.muted, append=True)
        for block in card.blocks:
            if isinstance(block, Para):
                deck.text(tf, [block.runs], 14, colors.ink, space_after=4, append=True)
            else:
                deck.text(tf, list(block.items), 14, colors.ink, bullet=True, append=True)


def _content_slide(deck: _Deck, s: PSlide, footer: str) -> None:
    colors = deck.brand.colors
    slide = deck.new_slide()
    tf = deck.frame(slide, MARGIN, TITLE_TOP, SLIDE_W - 2 * MARGIN, TITLE_H)
    deck.text(tf, [_plain(s.title)], 30, colors.navy, bold=True)
    bottom = FOOTER_TOP - Inches(0.1) - (SOURCES_H if s.sources else 0)
    body_h = bottom - BODY_TOP
    full_w = SLIDE_W - 2 * MARGIN
    text_w = full_w if s.figure is None else int(full_w * 0.42)
    if s.cards is not None:
        _cards(deck, slide, s.cards.cards, BODY_TOP, body_h)
    elif s.bullets:
        tf = deck.frame(slide, MARGIN, BODY_TOP, text_w, body_h)
        deck.text(tf, s.bullets, 20, colors.ink, bullet=True, space_after=8)
    if s.figure is not None:
        left = MARGIN + text_w + Inches(0.3)
        deck.picture(slide, s.figure, left, BODY_TOP, MARGIN + full_w - left, body_h)
    if s.sources:
        tf = deck.frame(slide, MARGIN, bottom, full_w, SOURCES_H)
        deck.text(tf, [_plain(src) for src in s.sources], 10, colors.muted)
    if s.notes:
        notes = slide.notes_slide.notes_text_frame
        if notes is not None:
            notes.text = s.notes
    deck.footer(slide, footer)


def write_pptx(doc: DocContent, brand: Brand, screens_dir: Path, out: Path) -> None:
    prepared = prepare(doc, brand, screens_dir)
    deck = _Deck(brand)
    _title_slide(deck, prepared.title, prepared.subtitle, prepared.footer)
    for s in prepared.slides:
        _content_slide(deck, s, prepared.footer)
    deck.prs.core_properties.title = prepared.title
    out.parent.mkdir(parents=True, exist_ok=True)
    deck.prs.save(str(out))
