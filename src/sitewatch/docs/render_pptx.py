"""PPTX output (16:9, editable): a navy title slide, then one slide per content slide.

Every slide uses the master's Title Only layout (``pptx_master``), which draws the short navy
accent rule and the footer rule; the slide fills the title placeholder and the footer and
slide-number placeholders. Below the title: an optional statement, then the body (package cards,
a diagram, a table, headed panels, feature tiles or bullets, with a screenshot right of the
bullets or below them when it is wide), balanced a little above the middle of the room it has;
then small print, the sources line and the footer. ``layout: statement`` makes the statement the
hero under a smaller title; ``layout: closing`` is the navy contact slide. Shapes come from
``pptx_kit`` (explicit brand colors, IBM Plex Sans runs, no auto-size), and frames are sized
with the same metrics ``checks.check_pptx_fit`` uses.
"""

import io
from pathlib import Path
from typing import Any, cast

from PIL import Image
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.slide import Slide
from pptx.util import Emu, Inches, Pt

from sitewatch.docs.metrics import FILL, text_width
from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.pptx_diagrams import DIAGRAMS
from sitewatch.docs.pptx_kit import (
    FULL_W,
    MARGIN,
    TITLE_PT,
    TITLE_TOP,
    Deck,
    Paragraph,
    bullet_indent,
    lines_height,
    plain_runs,
    rgb,
    text_height,
)
from sitewatch.docs.prepare import Figure, PSlide, PTable, prepare
from sitewatch.docs.text import Bullets, Card, Para, Runs, plain

BODY_BOTTOM = Inches(6.85)
GAP = Inches(0.2)
STATEMENT_PT, BULLET_PT, BULLET_AFTER = 24, 20, 10
SMALL_PT, SOURCE_PT, CAPTION_PT = 12, 10, 12
TABLE_SIZES, LEAD_PT = (18, 16, 15, 14), 28
HERO_PT, KICKER_PT = 36, 20  # layout: statement
PANEL_HEAD_PT = 22
DIAGRAM_H = {"site-flow": Inches(2.2)}  # diagrams with a natural height; others fill the room
WIDE_FIGURE = 2.2  # crops wider than this (width / height) go below the text, full width
BALANCE = 0.4  # a body block sits this far down its spare room: a little above the middle


def _balanced(top: int, bottom: int, block: int) -> int:
    return top + max(0, int((bottom - top - block) * BALANCE))


# --- pictures ----------------------------------------------------------------------------------


def _figure_size(fig: Figure) -> tuple[int, int]:
    if fig.crop is not None:
        return fig.crop[2], fig.crop[3]
    with Image.open(fig.path) as img:
        return img.size


def _image_stream(fig: Figure) -> io.BytesIO:
    """The screenshot cropped in memory, so the deck embeds only what the slide shows."""
    stream = io.BytesIO()
    with Image.open(fig.path) as img:
        if fig.crop is not None:
            x, y, w, h = fig.crop
            img.crop((x, y, x + w, y + h)).save(stream, format="PNG", optimize=True)
        else:
            img.save(stream, format="PNG", optimize=True)
    stream.seek(0)
    return stream


def _picture_box(fig: Figure, width: int, height: int) -> tuple[int, int, int, int]:
    """(picture width, picture height, caption width, caption height) inside a box.

    The caption is at least 90% of the box wide; a narrower caption wraps to more lines, so the
    picture is scaled again for the caption's final height.
    """
    px_w, px_h = _figure_size(fig)
    cap_h = text_height([(fig.caption, CAPTION_PT, 0)], width)
    while True:
        scale = max(0.01, min(width / px_w, (height - cap_h - Inches(0.05)) / px_h))
        w, h = int(px_w * scale), int(px_h * scale)
        cap_w = max(w, int(width * 0.9)) if w < width else w
        new_h = text_height([(fig.caption, CAPTION_PT, 0)], cap_w)
        if new_h <= cap_h:  # cap_h only grows and is bounded, so this settles
            return w, h, cap_w, cap_h
        cap_h = new_h


def _picture(deck: Deck, slide: Slide, fig: Figure, left: int, top: int, width: int, height: int
             ) -> int:  # fmt: skip
    """The cropped screenshot scaled into the box, with its caption; returns the height used."""
    c = deck.colors
    w, h, cap_w, cap_h = _picture_box(fig, width, height)
    pic = slide.shapes.add_picture(_image_stream(fig), Emu(left), Emu(top), Emu(w), Emu(h))
    pic.name = "Picture"
    pic.line.color.rgb = rgb(c.line)
    pic.line.width = Pt(0.75)
    tf = deck.frame(slide, left, top + h + Inches(0.05), cap_w, cap_h, "Caption")
    deck.text(tf, [plain_runs(fig.caption)], CAPTION_PT, c.muted)
    return h + Inches(0.05) + cap_h


# --- slide frame -------------------------------------------------------------------------------


def _notes(slide: Slide, text: str) -> None:
    if text:
        notes = slide.notes_slide.notes_text_frame
        if notes is not None:
            notes.text = text
            for para in notes.paragraphs:
                for run in para.runs:
                    cast(Any, run)._r.get_or_add_rPr().set("lang", "en-US")


def _title(deck: Deck, slide: Slide, text: str, size: float, color: str, bold: bool,
           top: int = TITLE_TOP, width: int = FULL_W) -> int:  # fmt: skip
    """Fill the title placeholder; returns its height."""
    height = text_height([(text, size, 0)], width, bold=bold)
    tf = deck.title(slide, MARGIN, top, width, height)
    deck.text(tf, [plain_runs(text)], size, color, bold=bold)
    return height


def _title_slide(deck: Deck, title: str, subtitle: str, footer: str, notes: str) -> None:
    c = deck.colors
    slide = deck.new_slide(navy=True)
    tf = deck.frame(slide, MARGIN, Inches(0.8), FULL_W, Inches(0.5), "Product")
    deck.text(tf, [plain_runs(deck.brand.product.upper())], 16, c.white, bold=True)
    run_pr: Any = tf.paragraphs[0].runs[0]._r.get_or_add_rPr()  # pyright: ignore[reportPrivateUsage]
    run_pr.set("spc", "300")  # letter spacing for the wordmark
    deck.rect(slide, MARGIN, Inches(2.35), Inches(0.9), Inches(0.07), "Title rule", c.white)
    title_w = int(FULL_W * 0.82)
    title_h = _title(deck, slide, title, 44, c.white, True, Inches(2.6), title_w)
    if subtitle:
        top = Inches(2.6) + title_h + Inches(0.2)
        tf = deck.frame(
            slide, MARGIN, top, title_w, text_height([(subtitle, 22, 0)], title_w), "Subtitle"
        )
        deck.text(tf, [plain_runs(subtitle)], 22, c.line)
    deck.footer(slide, footer, None, c.line)
    _notes(slide, notes)


# --- body parts --------------------------------------------------------------------------------


def _bullet_paras(items: list[Runs], size: float = BULLET_PT) -> list[Paragraph]:
    return [(i, size, BULLET_AFTER) for i in items]


def _bullets_height(items: list[Runs], width: int, size: float = BULLET_PT) -> int:
    return text_height(_bullet_paras(items, size), width, indent=bullet_indent(size))


def _bullets(
    deck: Deck, slide: Slide, items: list[Runs], left: int, top: int, width: int, height: int,
    name: str = "Body",
) -> None:  # fmt: skip
    tf = deck.frame(slide, left, top, width, height, name)
    deck.text(tf, items, BULLET_PT, deck.colors.ink, bullet=True, space_after=BULLET_AFTER)


def _columns_height(items: list[Runs], columns: int, width: int) -> int:
    per = -(-len(items) // columns)
    col_w = (width - GAP * (columns - 1)) // columns
    return max(_bullets_height(items[i * per : (i + 1) * per], col_w) for i in range(columns))


def _bullet_columns(
    deck: Deck, slide: Slide, items: list[Runs], columns: int, top: int, width: int, height: int
) -> None:
    per = -(-len(items) // columns)
    col_w = (width - GAP * (columns - 1)) // columns
    for i in range(columns):
        chunk = items[i * per : (i + 1) * per]
        if chunk:
            name = "Body" if i == 0 else f"Body {i + 1}"
            _bullets(deck, slide, chunk, MARGIN + i * (col_w + GAP), top, col_w, height, name)


def _cell_borders(cell: Any, color: str) -> None:
    """A hairline under each cell and no other borders (a:tcPr wants lnL, lnR, lnT, lnB first)."""
    tcpr = cell._tc.get_or_add_tcPr()
    for index, tag in enumerate(("a:lnL", "a:lnR", "a:lnT", "a:lnB")):
        bottom = tag == "a:lnB"
        ln = tcpr.makeelement(qn(tag), {"w": "9525" if bottom else "0"})
        if bottom:
            fill = ln.makeelement(qn("a:solidFill"), {})
            fill.append(fill.makeelement(qn("a:srgbClr"), {"val": color.lstrip("#")}))
            ln.append(fill)
        else:
            ln.append(ln.makeelement(qn("a:noFill"), {}))
        tcpr.insert(index, ln)


class _TableLayout:
    """Column widths, the font size and row heights for a table in ``room`` EMU of height."""

    PAD_X, PAD_Y = Inches(0.1), Inches(0.05)

    def __init__(self, t: PTable, room: int) -> None:
        self.rows = [t.columns, *t.rows]
        self.ncols = len(t.columns)
        self.size = next(
            (pt for pt in TABLE_SIZES if self._one_line(pt) and self._fits(pt, room)), None
        ) or next((pt for pt in TABLE_SIZES if self._fits(pt, room)), TABLE_SIZES[-1])
        self.widths = self._col_widths(self.size)
        self.heights = self._row_heights(self.size, self.widths)

    def _one_line_widths(self, size: float) -> list[int]:
        """Each column wide enough for its longest cell on one line (bold: header, first col)."""
        widths: list[int] = []
        for i in range(self.ncols):
            text = max(
                _runs_width(row[i], size, bold=r == 0 or i == 0) for r, row in enumerate(self.rows)
            )
            widths.append(int(Pt(text / FILL)) + 2 * self.PAD_X + Inches(0.05))
        return widths

    def _one_line(self, size: float) -> bool:
        return sum(self._one_line_widths(size)) <= FULL_W

    def _col_widths(self, size: float) -> list[int]:
        """One line per cell when the longest cells fit; else widths by text length."""
        one_line = self._one_line_widths(size)
        spare = FULL_W - sum(one_line)
        if spare >= 0:
            widths = [w + spare * w // sum(one_line) for w in one_line]
        else:
            total = sum(one_line)
            widths = [max(int(FULL_W * 0.2), FULL_W * w // total) for w in one_line]
        widths[-1] = FULL_W - sum(widths[:-1])
        return widths

    def _row_heights(self, size: float, widths: list[int]) -> list[int]:
        return [
            max(
                lines_height([(cell, size, 0)], widths[i] - 2 * self.PAD_X, bold=r == 0 or i == 0)
                + 2 * self.PAD_Y
                + Inches(0.02)
                for i, cell in enumerate(row)
            )
            for r, row in enumerate(self.rows)
        ]

    def _fits(self, size: float, room: int) -> bool:
        return sum(self._row_heights(size, self._col_widths(size))) <= room

    @property
    def height(self) -> int:
        return sum(self.heights)


def _runs_width(runs: Runs, size: float, bold: bool) -> float:
    return sum(text_width(r.text, size * 0.6 if r.sup else size, bold or r.bold) for r in runs)


def _table(deck: Deck, slide: Slide, t: PTable, layout: _TableLayout, top: int, height: int
           ) -> None:  # fmt: skip
    """A plain table: navy header row, hairlines between rows, the largest font that fits."""
    c = deck.colors
    rows = layout.rows
    frame = slide.shapes.add_table(
        len(rows), layout.ncols, Emu(MARGIN), Emu(top), Emu(FULL_W), Emu(height)
    )
    frame.name = "Table"
    # no table style: every cell has explicit brand fills and borders
    tbl_pr: Any = cast(Any, frame).element.graphic.graphicData.tbl.tblPr
    style: Any = tbl_pr.find(qn("a:tableStyleId"))
    if style is not None:
        tbl_pr.remove(style)
    table = frame.table
    table.first_row = True
    table.horz_banding = False
    for i, w in enumerate(layout.widths):
        table.columns[i].width = Emu(w)
    for r, row in enumerate(rows):
        table.rows[r].height = Emu(layout.heights[r])
        for i, runs in enumerate(row):
            cell = table.cell(r, i)
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb(c.navy if r == 0 else c.white)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = cell.margin_right = layout.PAD_X
            cell.margin_top = cell.margin_bottom = layout.PAD_Y
            tf = cell.text_frame
            tf.word_wrap = True
            color = c.white if r == 0 else (c.navy if i == 0 else c.ink)
            deck.runs(tf.paragraphs[0], runs, layout.size, color, bold=r == 0 or i == 0)
            _cell_borders(cell, c.line)
    # Row heights resized the frame; keep it at the room it was given, so the fit check can tell
    # when the rows (which grow to fit their text) would run past it.
    frame.height = Emu(height)


CARD_INSET, CARD_TOP, CARD_GAP = Inches(0.2), Inches(0.25), Inches(0.3)
CARD_NAME_PT, CARD_MODE_PT, CARD_ITEM_PT, CARD_PRICE_PT = 22, 14, 16, 16


def _card_parts(card: Card) -> tuple[list[Runs], Para]:
    includes = [i for b in card.blocks if isinstance(b, Bullets) for i in b.items]
    # The last block is the pricing label; the summary paragraph stays in the catalogue.
    price = card.blocks[-1]
    assert isinstance(price, Para)
    return includes, price


def _card_text_h(card: Card, width: int) -> int:
    includes, _ = _card_parts(card)
    return (
        lines_height([(card.title, CARD_NAME_PT, 2)], width, bold=True)
        + lines_height([(card.subtitle, CARD_MODE_PT, 12)], width)
        + lines_height(
            [(i, CARD_ITEM_PT, 6) for i in includes], width, indent=bullet_indent(CARD_ITEM_PT)
        )
        + text_height([], width)
    )


def _cards_layout(cards: tuple[Card, ...]) -> tuple[int, int, int, int]:
    """(card width, text frame height, price frame height, card height), the same for all."""
    width = (FULL_W - CARD_GAP * (len(cards) - 1)) // max(1, len(cards))
    inner = width - 2 * CARD_INSET
    text_h = max(_card_text_h(card, inner) for card in cards)
    price_h = max(
        text_height([(plain(_card_parts(card)[1].runs), CARD_PRICE_PT, 0)], inner, bold=True)
        for card in cards
    )
    return width, text_h, price_h, CARD_TOP + text_h + Inches(0.1) + price_h + CARD_INSET


def _cards(deck: Deck, slide: Slide, cards: tuple[Card, ...], top: int, room: int) -> None:
    """Package cards: name, mode, what is included, and the pricing label right under the list."""
    c = deck.colors
    width, _, price_h, height = _cards_layout(cards)
    height = min(height, room)
    inner = width - 2 * CARD_INSET
    for n, card in enumerate(cards, 1):
        left = MARGIN + (n - 1) * (width + CARD_GAP)
        includes, price = _card_parts(card)
        deck.rect(slide, left, top, width, height, f"Card {n} panel", fill=c.panel)
        deck.rect(slide, left, top, width, Inches(0.08), f"Card {n} rule", fill=c.navy)
        # each card's own text height, so its price follows its own list
        text_h = min(
            _card_text_h(card, inner), height - CARD_TOP - Inches(0.1) - price_h - CARD_INSET
        )
        tf = deck.frame(slide, left + CARD_INSET, top + CARD_TOP, inner, text_h, f"Card {n} text")
        deck.text(tf, [plain_runs(card.title, bold=True)], CARD_NAME_PT, c.navy, space_after=2)
        deck.text(tf, [plain_runs(card.subtitle)], CARD_MODE_PT, c.muted, space_after=12,
                  append=True)  # fmt: skip
        deck.text(tf, includes, CARD_ITEM_PT, c.ink, bullet=True, space_after=6, append=True)
        price_top = top + CARD_TOP + text_h + Inches(0.1)
        tf = deck.frame(slide, left + CARD_INSET, price_top, inner, price_h, f"Card {n} price")
        deck.text(tf, [price.runs], CARD_PRICE_PT, c.navy, bold=True)


PANEL_INSET, PANEL_GAP = Inches(0.3), Inches(0.35)


def _panel_paras(items: list[Runs]) -> tuple[list[Paragraph], int]:
    """Bullets when a panel lists several items; one item reads as a plain line."""
    if len(items) == 1:
        return [(items[0], BULLET_PT, 0)], 0
    return _bullet_paras(items), bullet_indent(BULLET_PT)


def _panels_layout(panels: list[tuple[str, list[Runs]]]) -> tuple[int, int]:
    """(panel width, panel height), the same for all panels."""
    width = (FULL_W - PANEL_GAP * (len(panels) - 1)) // len(panels)
    inner = width - 2 * PANEL_INSET
    text_h = 0
    for heading, items in panels:
        paras, indent = _panel_paras(items)
        need = lines_height([(heading, PANEL_HEAD_PT, 14)], inner, bold=True) + lines_height(
            paras, inner, indent=indent
        )
        text_h = max(text_h, need)
    return width, text_h + text_height([], inner) + 2 * PANEL_INSET


def _panels(deck: Deck, slide: Slide, panels: list[tuple[str, list[Runs]]], top: int, room: int
            ) -> None:  # fmt: skip
    """Headed columns side by side ("You provide" / "You get"), each on a light panel."""
    c = deck.colors
    width, height = _panels_layout(panels)
    height = min(height, room)
    for n, (heading, items) in enumerate(panels, 1):
        left = MARGIN + (n - 1) * (width + PANEL_GAP)
        deck.rect(slide, left, top, width, height, f"Panel {n}", fill=c.panel)
        deck.rect(slide, left, top, width, Inches(0.08), f"Panel {n} rule", fill=c.navy)
        tf = deck.frame(
            slide, left + PANEL_INSET, top + PANEL_INSET, width - 2 * PANEL_INSET,
            height - 2 * PANEL_INSET, f"Panel {n} text",
        )  # fmt: skip
        deck.text(tf, [plain_runs(heading, bold=True)], PANEL_HEAD_PT, c.navy, space_after=14)
        if len(items) == 1:
            deck.text(tf, items, BULLET_PT, c.ink, append=True)
        else:
            deck.text(tf, items, BULLET_PT, c.ink, bullet=True, space_after=BULLET_AFTER,
                      append=True)  # fmt: skip


TILE_COLS, TILE_H = 3, Inches(1.0)


def _tiles_height(count: int) -> int:
    rows = -(-count // TILE_COLS)
    return rows * TILE_H + (rows - 1) * GAP


def _feature_tiles(deck: Deck, slide: Slide, tiles: list[Runs], top: int) -> None:
    """Coming-soon features as a grid of tiles (name, then the label)."""
    c = deck.colors
    tile_w = (FULL_W - GAP * (TILE_COLS - 1)) // TILE_COLS
    for i, runs in enumerate(tiles):
        row, col = divmod(i, TILE_COLS)
        x = MARGIN + col * (tile_w + GAP)
        y = top + row * (TILE_H + GAP)
        deck.rect(slide, x, y, Inches(0.07), TILE_H, f"Feature tile {i + 1} rule", fill=c.navy)
        shape = deck.rect(
            slide, x + Inches(0.07), y, tile_w - Inches(0.07), TILE_H, f"Feature tile {i + 1}",
            fill=c.panel,
        )  # fmt: skip
        name, label = runs[0], runs[1]
        lines: list[tuple[Runs, float, str]] = [(plain_runs(name.text, bold=True), 17, c.navy)]
        if label.text:
            lines.append((plain_runs(label.text), 13, c.muted))
        deck.box_text(shape, lines, align=PP_ALIGN.LEFT, inset=Inches(0.2))


# --- slides ------------------------------------------------------------------------------------


def _bottom_stack(deck: Deck, slide: Slide, s: PSlide) -> int:
    """Sources and small print above the footer; returns the bottom of the body room."""
    c = deck.colors
    bottom = BODY_BOTTOM
    if s.sources:
        src_h = text_height([(src, SOURCE_PT, 0) for src in s.sources], FULL_W)
        bottom -= src_h
        tf = deck.frame(slide, MARGIN, bottom, FULL_W, src_h, "Sources")
        deck.text(tf, [plain_runs(src) for src in s.sources], SOURCE_PT, c.muted)
    if s.small_print:
        sp_h = text_height([(s.small_print, SMALL_PT, 0)], FULL_W)
        bottom -= sp_h + Inches(0.05)
        tf = deck.frame(slide, MARGIN, bottom, FULL_W, sp_h, "Small print")
        deck.text(tf, [s.small_print], SMALL_PT, c.ink_2)
    return bottom - Inches(0.1)


def _content_slide(deck: Deck, s: PSlide, footer: str, number: int) -> None:
    c = deck.colors
    slide = deck.new_slide()
    hero = s.layout == "statement"
    if hero:  # a quieter title: the statement carries the slide
        title_h = _title(deck, slide, s.title, KICKER_PT, c.ink_2, True)
    else:
        title_h = _title(deck, slide, s.title, TITLE_PT, c.navy, True)
    top = TITLE_TOP + title_h + Inches(0.15)
    bottom = _bottom_stack(deck, slide, s)

    text_only = (
        s.figure is None and s.cards is None and s.table is None and not s.features
        and not s.panels and s.diagram is None
    )  # fmt: skip
    if text_only:
        _statement_and_bullets(deck, slide, s, top, bottom, HERO_PT if hero else LEAD_PT)
    else:
        _body(deck, slide, s, top, bottom)
    deck.footer(slide, footer, number, c.muted)
    _notes(slide, s.notes)


def _statement_block(s: PSlide, width: int) -> int:
    if not s.statement:
        return 0
    return text_height([(s.statement, STATEMENT_PT, 0)], width, bold=True) + GAP


def _body(deck: Deck, slide: Slide, s: PSlide, top: int, bottom: int) -> None:
    """The body of a slide with a figure, cards, a diagram, a table, panels or tiles."""
    c = deck.colors
    right_figure = s.figure is not None and not _is_wide(s.figure) and not s.features
    st_w = int(FULL_W * 0.46) if right_figure else FULL_W
    st_block = _statement_block(s, st_w)

    def statement(y: int) -> int:
        if s.statement:
            st_h = st_block - GAP
            tf = deck.frame(slide, MARGIN, y, st_w, st_h, "Statement")
            deck.text(tf, [s.statement], STATEMENT_PT, c.navy, bold=True)
        return y + st_block

    room = bottom - top
    if s.cards is not None:
        block = st_block + _cards_layout(s.cards.cards)[3]
        y = statement(_balanced(top, bottom, block))
        _cards(deck, slide, s.cards.cards, y, bottom - y)
    elif s.diagram is not None:
        below = _bullets_height(s.bullets, FULL_W) if s.bullets else 0
        height = min(
            room - st_block - below - 2 * GAP * bool(below), DIAGRAM_H.get(s.diagram, room)
        )
        block = st_block + height + (2 * GAP + below if below else 0)
        y = statement(_balanced(top, bottom, block))
        DIAGRAMS[s.diagram](deck, slide, MARGIN, y, FULL_W, height)
        if s.bullets:
            _bullets(deck, slide, s.bullets, MARGIN, y + height + GAP * 2, FULL_W, below)
    elif s.table is not None:
        layout = _TableLayout(s.table, room - st_block)
        block = st_block + layout.height
        y = statement(_balanced(top, bottom, block))
        _table(deck, slide, s.table, layout, y, min(layout.height, bottom - y))
    elif s.panels:
        block = st_block + _panels_layout(s.panels)[1]
        y = statement(_balanced(top, bottom, block))
        _panels(deck, slide, s.panels, y, bottom - y)
    elif s.features:
        tiles = _tiles_height(len(s.features))
        fig_h = 0
        if s.figure is not None:
            _, h, _, cap_h = _picture_box(s.figure, FULL_W, room - st_block - tiles - 2 * GAP)
            fig_h = 2 * GAP + h + Inches(0.05) + cap_h
        y = statement(_balanced(top, bottom, st_block + tiles + fig_h))
        _feature_tiles(deck, slide, s.features, y)
        if s.figure is not None:
            y += tiles + 2 * GAP
            _picture(deck, slide, s.figure, MARGIN, y, FULL_W, bottom - y)
    elif s.figure is not None and _is_wide(s.figure):
        text_h = _columns_height(s.bullets, s.columns, FULL_W) if s.bullets else 0
        text_block = text_h + GAP if s.bullets else 0
        _, h, _, cap_h = _picture_box(s.figure, FULL_W, room - st_block - text_block)
        y = statement(_balanced(top, bottom, st_block + text_block + h + Inches(0.05) + cap_h))
        if s.bullets:
            _bullet_columns(deck, slide, s.bullets, s.columns, y, FULL_W, text_h)
        y += text_block
        _picture(deck, slide, s.figure, MARGIN, y, FULL_W, bottom - y)
    elif s.figure is not None:
        text_w = int(FULL_W * 0.4)
        left = MARGIN + text_w + Inches(0.4)
        fig_w = MARGIN + FULL_W - left
        _, h, _, cap_h = _picture_box(s.figure, fig_w, room)
        fig_h = h + Inches(0.05) + cap_h
        fig_top = _balanced(top, bottom, fig_h)
        _picture(deck, slide, s.figure, left, fig_top, fig_w, bottom - fig_top)
        text_h = st_block + (_bullets_height(s.bullets, text_w) if s.bullets else 0)
        # the text sits level with the middle of the picture (not its caption)
        y = max(top, min(fig_top + (h - text_h) // 2, bottom - text_h))
        y = statement(y)
        if s.bullets:
            _bullets(deck, slide, s.bullets, MARGIN, y, text_w, min(bottom - y, text_h - st_block))


def _statement_and_bullets(
    deck: Deck, slide: Slide, s: PSlide, top: int, bottom: int, lead_pt: float
) -> None:
    """A text-only slide: the statement and bullets as one block, a little above the middle."""
    c = deck.colors
    st_h = text_height([(s.statement, lead_pt, 0)], FULL_W, bold=True) if s.statement else 0
    bl_h = _columns_height(s.bullets, s.columns, FULL_W) if s.bullets else 0
    between = Inches(0.4) if st_h and bl_h else 0
    y = _balanced(top, bottom, st_h + between + bl_h)
    if s.statement:
        tf = deck.frame(slide, MARGIN, y, FULL_W, st_h, "Statement")
        deck.text(tf, [s.statement], lead_pt, c.navy, bold=True)
        y += st_h + between
    if s.bullets:
        # sized to the text, but never past the room: text that runs past it fails the fit check
        _bullet_columns(deck, slide, s.bullets, s.columns, y, FULL_W, min(bl_h, bottom - y))


def _is_wide(fig: Figure) -> bool:
    w, h = _figure_size(fig)
    return w / h > WIDE_FIGURE


def _closing_slide(deck: Deck, s: PSlide, footer: str, number: int) -> None:
    """Navy contact slide: title, the statement, then plain lines (no bullets)."""
    c = deck.colors
    slide = deck.new_slide(navy=True)
    deck.rect(slide, MARGIN, Inches(1.55), Inches(0.9), Inches(0.07), "Title rule", c.white)
    title_h = _title(deck, slide, s.title, 40, c.white, True, Inches(1.8))
    top = Inches(1.8) + title_h + Inches(0.2)
    if s.statement:
        width = FULL_W
        st_h = text_height([(s.statement, 26, 0)], width)
        tf = deck.frame(slide, MARGIN, top, width, st_h, "Statement")
        deck.text(tf, [s.statement], 26, c.white)
        top += st_h + Inches(0.45)
    if s.bullets:
        paras: list[Paragraph] = [(line, 20, 8) for line in s.bullets]
        tf = deck.frame(slide, MARGIN, top, FULL_W, text_height(paras, FULL_W, bold=True), "Body")
        for i, line in enumerate(s.bullets):
            bold = any(r.bold for r in line)
            deck.text(tf, [line], 20, c.white if bold else c.line, space_after=8, append=bool(i))
    deck.footer(slide, footer, number, c.line)
    _notes(slide, s.notes)


def write_pptx(doc: DocContent, brand: Brand, screens_dir: Path, out: Path) -> None:
    prepared = prepare(doc, brand, screens_dir)
    deck = Deck(brand, prepared.footer)
    _title_slide(deck, prepared.title, prepared.subtitle, prepared.footer, prepared.title_notes)
    for number, s in enumerate(prepared.slides, 2):
        if s.layout == "closing":
            _closing_slide(deck, s, prepared.footer, number)
        else:
            _content_slide(deck, s, prepared.footer, number)
    deck.prs.core_properties.title = prepared.title
    out.parent.mkdir(parents=True, exist_ok=True)
    deck.prs.save(str(out))
