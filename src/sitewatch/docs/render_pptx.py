"""PPTX output (16:9, editable): a navy title slide, then one slide per content slide.

Layout per content slide, top to bottom: a short navy rule and the title; an optional statement;
then the body (package cards, a diagram, a table, feature tiles or bullets, with a screenshot
right of the bullets or below them when it is wide); small print; the sources line; the footer.
``layout: closing`` is the navy contact slide. Shapes come from ``pptx_kit`` (explicit brand
colors, IBM Plex Sans runs, no auto-size), so ``checks.check_pptx_fit`` can verify the text fits.
"""

from pathlib import Path
from typing import Any, cast

from PIL import Image
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.slide import Slide
from pptx.util import Emu, Inches, Pt

from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.pptx_diagrams import DIAGRAMS
from sitewatch.docs.pptx_kit import SLIDE_H, SLIDE_W, Deck, plain_runs, rgb, text_height
from sitewatch.docs.prepare import Figure, PSlide, PTable, prepare
from sitewatch.docs.text import Bullets, Card, Para, Runs, plain

MARGIN = Inches(0.7)
FULL_W = SLIDE_W - 2 * MARGIN
RULE_TOP = Inches(0.55)
TITLE_TOP = Inches(0.68)
FOOTER_TOP, FOOTER_H = Inches(7.02), Inches(0.32)
BODY_BOTTOM = Inches(6.85)
GAP = Inches(0.2)
TITLE_PT, STATEMENT_PT, BULLET_PT, BULLET_AFTER = 30, 24, 20, 10
SMALL_PT, SOURCE_PT, CAPTION_PT, FOOTER_PT = 12, 10, 12, 10
TABLE_SIZES, LEAD_PT = (18, 16, 15, 14), 28
DIAGRAM_H = {"site-flow": Inches(2.2)}  # diagrams with a natural height; others fill the room
WIDE_FIGURE = 2.2  # crops wider than this (width / height) go below the text, full width


def _figure_size(fig: Figure) -> tuple[int, int]:
    if fig.crop is not None:
        return fig.crop[2], fig.crop[3]
    with Image.open(fig.path) as img:
        return img.size


def _footer(deck: Deck, slide: Slide, text: str, number: int | None, on_navy: bool) -> None:
    c = deck.colors
    color = c.line if on_navy else c.muted
    if not on_navy:
        deck.rect(slide, MARGIN, FOOTER_TOP - Inches(0.04), FULL_W, Pt(0.75), "Footer rule", c.line)
    tf = deck.frame(slide, MARGIN, FOOTER_TOP, FULL_W - Inches(1.0), FOOTER_H, "Footer")
    deck.text(tf, [plain_runs(text)], FOOTER_PT, color)
    if number is not None:
        tf = deck.frame(
            slide, MARGIN + FULL_W - Inches(1.0), FOOTER_TOP, Inches(1.0), FOOTER_H, "Slide number"
        )
        deck.text(tf, [plain_runs(str(number))], FOOTER_PT, color, align=PP_ALIGN.RIGHT)


def _notes(slide: Slide, text: str) -> None:
    if text:
        notes = slide.notes_slide.notes_text_frame
        if notes is not None:
            notes.text = text


def _background(deck: Deck, slide: Slide) -> None:
    deck.rect(slide, 0, 0, SLIDE_W, SLIDE_H, "Background", deck.colors.navy)


def _title_slide(deck: Deck, title: str, subtitle: str, footer: str, notes: str) -> None:
    c = deck.colors
    slide = deck.new_slide()
    _background(deck, slide)
    tf = deck.frame(slide, MARGIN, Inches(0.8), FULL_W, Inches(0.5), "Product")
    deck.text(tf, [plain_runs(deck.brand.product.upper())], 16, c.white, bold=True)
    run_pr: Any = tf.paragraphs[0].runs[0]._r.get_or_add_rPr()  # pyright: ignore[reportPrivateUsage]
    run_pr.set("spc", "300")  # letter spacing for the wordmark
    deck.rect(slide, MARGIN, Inches(2.35), Inches(0.9), Inches(0.07), "Title rule", c.white)
    title_w = int(FULL_W * 0.82)
    title_h = text_height([(title, 44, 0)], title_w)
    tf = deck.frame(slide, MARGIN, Inches(2.6), title_w, title_h, "Title")
    deck.text(tf, [plain_runs(title)], 44, c.white, bold=True)
    if subtitle:
        top = Inches(2.6) + title_h + Inches(0.2)
        tf = deck.frame(
            slide, MARGIN, top, title_w, text_height([(subtitle, 22, 0)], title_w), "Subtitle"
        )
        deck.text(tf, [plain_runs(subtitle)], 22, c.line)
    _footer(deck, slide, footer, None, on_navy=True)
    _notes(slide, notes)


# --- body parts --------------------------------------------------------------------------------


def _bullets(
    deck: Deck, slide: Slide, items: list[Runs], left: int, top: int, width: int, height: int,
    name: str = "Body",
) -> None:  # fmt: skip
    tf = deck.frame(slide, left, top, width, height, name)
    deck.text(tf, items, BULLET_PT, deck.colors.ink, bullet=True, space_after=BULLET_AFTER)


def _bullets_height(items: list[Runs], width: int) -> int:
    indent = int(Pt(BULLET_PT * 1.1))
    return text_height([(plain(i), BULLET_PT, BULLET_AFTER) for i in items], width - indent)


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


def _picture(
    deck: Deck, slide: Slide, fig: Figure, left: int, top: int, width: int, height: int
) -> None:
    """The screenshot (cropped in PowerPoint) scaled into the box, with its caption below."""
    c = deck.colors
    cap_h = text_height([(fig.caption, CAPTION_PT, 0)], width)
    px_w, px_h = _figure_size(fig)
    scale = max(0.01, min(width / px_w, (height - cap_h - Inches(0.05)) / px_h))
    w, h = int(px_w * scale), int(px_h * scale)
    pic = slide.shapes.add_picture(str(fig.path), Emu(left), Emu(top), Emu(w), Emu(h))
    pic.name = "Picture"
    if fig.crop is not None and fig.size is not None:
        x, y, cw, ch = fig.crop
        full_w, full_h = fig.size
        pic.crop_left = x / full_w
        pic.crop_right = (full_w - x - cw) / full_w
        pic.crop_top = y / full_h
        pic.crop_bottom = (full_h - y - ch) / full_h
    pic.line.color.rgb = rgb(c.line)
    pic.line.width = Pt(0.75)
    cap_w = max(w, int(width * 0.6)) if w < width else w
    cap_h = text_height([(fig.caption, CAPTION_PT, 0)], cap_w)
    tf = deck.frame(slide, left, top + h + Inches(0.05), cap_w, cap_h, "Caption")
    deck.text(tf, [plain_runs(fig.caption)], CAPTION_PT, c.muted)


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


def _table(deck: Deck, slide: Slide, t: PTable, top: int, height: int) -> None:
    """A plain table: navy header row, hairlines between rows, the largest font that fits."""
    c = deck.colors
    rows = [t.columns, *t.rows]
    cols = range(len(t.columns))
    lengths = [max(len(plain(row[i])) for row in rows) for i in cols]
    pad_x = Inches(0.1)

    def col_widths(size: float) -> list[int]:
        """One line per cell when the longest cells fit; else widths by text length."""
        one_line = [int(Pt(n * size * 0.55)) + 2 * pad_x + Inches(0.1) for n in lengths]
        spare = FULL_W - sum(one_line)
        if spare >= 0:
            widths = [w + spare * w // sum(one_line) for w in one_line]
        else:
            widths = [max(int(FULL_W * 0.2), FULL_W * n // sum(lengths)) for n in lengths]
        widths[-1] = FULL_W - sum(widths[:-1])
        return widths

    def row_heights(size: float, widths: list[int]) -> list[int]:
        return [
            max(
                text_height([(plain(cell), size, 0)], widths[i] - 2 * pad_x)
                for i, cell in enumerate(row)
            )
            for row in rows
        ]

    def one_line(size: float) -> bool:
        return sum(int(Pt(n * size * 0.55)) + 2 * pad_x + Inches(0.1) for n in lengths) <= FULL_W

    def fits(size: float) -> bool:
        return sum(row_heights(size, col_widths(size))) <= height

    # Prefer the largest size that keeps every cell on one line (even rows), then any that fits.
    size = next((pt for pt in TABLE_SIZES if one_line(pt) and fits(pt)), None) or next(
        (pt for pt in TABLE_SIZES if fits(pt)), TABLE_SIZES[-1]
    )
    widths = col_widths(size)
    heights = row_heights(size, widths)
    frame = slide.shapes.add_table(
        len(rows), len(t.columns), Emu(MARGIN), Emu(top), Emu(FULL_W), Emu(height)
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
    for i, w in enumerate(widths):
        table.columns[i].width = Emu(w)
    for r, row in enumerate(rows):
        table.rows[r].height = Emu(heights[r])
        for i, runs in enumerate(row):
            cell = table.cell(r, i)
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb(c.navy if r == 0 else c.white)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = cell.margin_right = pad_x
            cell.margin_top = cell.margin_bottom = Inches(0.05)
            tf = cell.text_frame
            tf.word_wrap = True
            color = c.white if r == 0 else (c.navy if i == 0 else c.ink)
            deck.runs(tf.paragraphs[0], runs, size, color, bold=r == 0 or i == 0)
            _cell_borders(cell, c.line)
    # Row heights resized the frame; keep it at the room it has, so the fit check can tell when
    # the rows (which grow to fit their text) would run past it.
    frame.height = Emu(height)


def _cards(deck: Deck, slide: Slide, cards: tuple[Card, ...], top: int, height: int) -> None:
    """Package cards: name, mode, what is included, and the pricing label at the foot."""
    c = deck.colors
    gap = Inches(0.3)
    width = (FULL_W - gap * (len(cards) - 1)) // max(1, len(cards))
    inset = Inches(0.2)
    for n, card in enumerate(cards, 1):
        left = MARGIN + (n - 1) * (width + gap)
        deck.rect(slide, left, top, width, height, f"Card {n} panel", fill=c.panel)
        deck.rect(slide, left, top, width, Inches(0.08), f"Card {n} rule", fill=c.navy)
        includes = [i for b in card.blocks if isinstance(b, Bullets) for i in b.items]
        # The last block is the pricing label; the summary paragraph stays in the catalogue.
        price = card.blocks[-1]
        assert isinstance(price, Para)
        price_h = text_height([(plain(price.runs), 16, 0)], width - 2 * inset)
        text_top = top + Inches(0.25)
        tf = deck.frame(
            slide, left + inset, text_top, width - 2 * inset,
            height - (text_top - top) - price_h - Inches(0.2), f"Card {n} text",
        )  # fmt: skip
        deck.text(tf, [plain_runs(card.title, bold=True)], 22, c.navy, space_after=2)
        deck.text(tf, [plain_runs(card.subtitle)], 14, c.muted, space_after=12, append=True)
        deck.text(tf, includes, 16, c.ink, bullet=True, space_after=6, append=True)
        tf = deck.frame(
            slide, left + inset, top + height - price_h - Inches(0.15), width - 2 * inset, price_h,
            f"Card {n} price",
        )  # fmt: skip
        deck.text(tf, [price.runs], 16, c.navy, bold=True)


def _feature_tiles(deck: Deck, slide: Slide, tiles: list[Runs], top: int) -> int:
    """Coming-soon features as a grid of tiles (name, then the label); returns the grid height."""
    c = deck.colors
    cols = 3
    gap = Inches(0.2)
    tile_w = (FULL_W - gap * (cols - 1)) // cols
    tile_h = Inches(1.0)
    for i, runs in enumerate(tiles):
        row, col = divmod(i, cols)
        x = MARGIN + col * (tile_w + gap)
        y = top + row * (tile_h + gap)
        deck.rect(slide, x, y, Inches(0.07), tile_h, f"Feature tile {i + 1} rule", fill=c.navy)
        shape = deck.rect(
            slide, x + Inches(0.07), y, tile_w - Inches(0.07), tile_h, f"Feature tile {i + 1}",
            fill=c.panel,
        )  # fmt: skip
        name, label = runs[0], runs[1]
        lines: list[tuple[Runs, float, str]] = [(plain_runs(name.text, bold=True), 17, c.navy)]
        if label.text:
            lines.append((plain_runs(label.text), 13, c.muted))
        deck.box_text(shape, lines, align=PP_ALIGN.LEFT, inset=Inches(0.2))
    rows = -(-len(tiles) // cols)
    return rows * tile_h + (rows - 1) * gap


def _content_slide(deck: Deck, s: PSlide, footer: str, number: int) -> None:
    c = deck.colors
    slide = deck.new_slide()
    deck.rect(slide, MARGIN, RULE_TOP, Inches(0.6), Inches(0.06), "Title rule", c.navy)
    title_h = text_height([(s.title, TITLE_PT, 0)], FULL_W)
    tf = deck.frame(slide, MARGIN, TITLE_TOP, FULL_W, title_h, "Title")
    deck.text(tf, [plain_runs(s.title)], TITLE_PT, c.navy, bold=True)
    top = TITLE_TOP + title_h + Inches(0.15)

    bottom = BODY_BOTTOM
    if s.sources:
        src_h = text_height([(src, SOURCE_PT, 0) for src in s.sources], FULL_W)
        bottom -= src_h
        tf = deck.frame(slide, MARGIN, bottom, FULL_W, src_h, "Sources")
        deck.text(tf, [plain_runs(src) for src in s.sources], SOURCE_PT, c.muted)
    if s.small_print:
        sp_h = text_height([(plain(s.small_print), SMALL_PT, 0)], FULL_W)
        bottom -= sp_h + Inches(0.05)
        tf = deck.frame(slide, MARGIN, bottom, FULL_W, sp_h, "Small print")
        deck.text(tf, [s.small_print], SMALL_PT, c.ink_2)
    bottom -= Inches(0.1)

    text_only = s.figure is None and s.cards is None and s.table is None and not s.features
    if text_only and s.diagram is None:
        _statement_and_bullets(deck, slide, s, top, bottom)
        _footer(deck, slide, footer, number, on_navy=False)
        _notes(slide, s.notes)
        return
    if s.statement:
        width = FULL_W if s.figure is None or _is_wide(s.figure) else int(FULL_W * 0.46)
        st_h = text_height([(plain(s.statement), STATEMENT_PT, 0)], width)
        tf = deck.frame(slide, MARGIN, top, width, st_h, "Statement")
        deck.text(tf, [s.statement], STATEMENT_PT, c.navy, bold=True)
        top += st_h + GAP

    if s.cards is not None:
        _cards(deck, slide, s.cards.cards, top, bottom - top)
    elif s.diagram is not None:
        below = _bullets_height(s.bullets, FULL_W) if s.bullets else 0
        room = bottom - top - below - GAP * 2 * bool(below)
        height = min(room, DIAGRAM_H.get(s.diagram, room))
        group = height + (GAP * 2 + below if below else 0)
        top += (bottom - top - group) // 3  # a little above center
        DIAGRAMS[s.diagram](deck, slide, MARGIN, top, FULL_W, height)
        if s.bullets:
            _bullets(deck, slide, s.bullets, MARGIN, top + height + GAP * 2, FULL_W, below)
    elif s.table is not None:
        _table(deck, slide, s.table, top, bottom - top)
    elif s.features:
        top += _feature_tiles(deck, slide, s.features, top) + GAP * 2
        if s.figure is not None:
            _picture(deck, slide, s.figure, MARGIN, top, FULL_W, bottom - top)
    elif s.figure is not None and _is_wide(s.figure):
        text_h = _bullets_height(s.bullets, FULL_W) if s.bullets else 0
        if s.bullets:
            _bullet_columns(deck, slide, s.bullets, s.columns, top, FULL_W, text_h)
        top += text_h + GAP
        _picture(deck, slide, s.figure, MARGIN, top, FULL_W, bottom - top)
    elif s.figure is not None:
        text_w = int(FULL_W * 0.42)
        if s.bullets:
            _bullets(deck, slide, s.bullets, MARGIN, top, text_w, bottom - top)
        left = MARGIN + text_w + Inches(0.4)
        fig_top = TITLE_TOP + title_h + Inches(0.15)
        _picture(deck, slide, s.figure, left, fig_top, MARGIN + FULL_W - left, bottom - fig_top)
    _footer(deck, slide, footer, number, on_navy=False)
    _notes(slide, s.notes)


def _statement_and_bullets(deck: Deck, slide: Slide, s: PSlide, top: int, bottom: int) -> None:
    """A text-only slide: the statement and bullets as one block, a little above center."""
    c = deck.colors
    st_h = text_height([(plain(s.statement), LEAD_PT, 0)], FULL_W) if s.statement else 0
    per = -(-len(s.bullets) // s.columns) if s.bullets else 0
    col_w = (FULL_W - GAP * (s.columns - 1)) // s.columns
    bl_h = max(
        (_bullets_height(s.bullets[i * per : (i + 1) * per], col_w) for i in range(s.columns)),
        default=0,
    ) if s.bullets else 0  # fmt: skip
    group = st_h + bl_h + (Inches(0.35) if st_h and bl_h else 0)
    # a statement slide sits a little above center; a list starts at the top of the body
    y = top + (max(0, (bottom - top - group) // 3) if st_h else Inches(0.15))
    if s.statement:
        tf = deck.frame(slide, MARGIN, y, FULL_W, st_h, "Statement")
        deck.text(tf, [s.statement], LEAD_PT, c.navy, bold=True)
        y += st_h + Inches(0.35)
    if s.bullets:
        # all the room down to the small print, so text that runs past it fails the fit check
        _bullet_columns(deck, slide, s.bullets, s.columns, y, FULL_W, bottom - y)


def _is_wide(fig: Figure) -> bool:
    w, h = _figure_size(fig)
    return w / h > WIDE_FIGURE


def _closing_slide(deck: Deck, s: PSlide, footer: str, number: int) -> None:
    """Navy contact slide: title, the statement, then plain lines (no bullets)."""
    c = deck.colors
    slide = deck.new_slide()
    _background(deck, slide)
    deck.rect(slide, MARGIN, Inches(1.55), Inches(0.9), Inches(0.07), "Title rule", c.white)
    title_h = text_height([(s.title, 40, 0)], FULL_W)
    tf = deck.frame(slide, MARGIN, Inches(1.8), FULL_W, title_h, "Title")
    deck.text(tf, [plain_runs(s.title)], 40, c.white, bold=True)
    top = Inches(1.8) + title_h + Inches(0.2)
    if s.statement:
        width = int(FULL_W * 0.8)
        st_h = text_height([(plain(s.statement), 26, 0)], width)
        tf = deck.frame(slide, MARGIN, top, width, st_h, "Statement")
        deck.text(tf, [s.statement], 26, c.white)
        top += st_h + Inches(0.45)
    if s.bullets:
        tf = deck.frame(slide, MARGIN, top, FULL_W, FOOTER_TOP - Inches(0.2) - top, "Body")
        for i, line in enumerate(s.bullets):
            bold = any(r.bold for r in line)
            deck.text(tf, [line], 20, c.white if bold else c.line, space_after=8, append=bool(i))
    _footer(deck, slide, footer, number, on_navy=True)
    _notes(slide, s.notes)


def write_pptx(doc: DocContent, brand: Brand, screens_dir: Path, out: Path) -> None:
    prepared = prepare(doc, brand, screens_dir)
    deck = Deck(brand)
    _title_slide(deck, prepared.title, prepared.subtitle, prepared.footer, prepared.title_notes)
    for number, s in enumerate(prepared.slides, 2):
        if s.layout == "closing":
            _closing_slide(deck, s, prepared.footer, number)
        else:
            _content_slide(deck, s, prepared.footer, number)
    deck.prs.core_properties.title = prepared.title
    out.parent.mkdir(parents=True, exist_ok=True)
    deck.prs.save(str(out))
