"""Turns one DocContent plus the Brand into the renderer-neutral form all three outputs share."""

import base64
import io
from dataclasses import dataclass, field
from pathlib import Path

from sitewatch.docs.model import Brand, BuildError, DocContent, Package, Slide, Table
from sitewatch.docs.text import (
    Block,
    Bullets,
    Card,
    Cards,
    Footnotes,
    Para,
    Run,
    Runs,
    feature_label,
    parse_body,
    parse_inline,
    placeholders_in_text,
    resolve_tokens,
    unresolved_placeholders,
)
from sitewatch.docs.validate import validate_screens, validate_sources

# Guide pictures (PDF and DOCX): the text column, the tallest a picture may be, and the scale
# that keeps console text readable in print (125 px per inch: 13 px text prints at 7.5 pt).
REPO = Path(__file__).resolve().parents[3]
CONTENT_W_IN = 7.0
FIGURE_MAX_H_IN = 3.8
FIGURE_PX_PER_IN = 125


@dataclass(frozen=True)
class Figure:
    path: Path
    caption: str
    crop: tuple[int, int, int, int] | None = None  # x, y, width, height in source pixels
    size: tuple[int, int] | None = None  # source image width, height (set when cropped)

    def pixel_size(self) -> tuple[int, int]:
        """Width and height of what is shown: the crop, or the whole image."""
        if self.crop is not None:
            return self.crop[2], self.crop[3]
        from PIL import Image

        with Image.open(self.path) as img:
            return img.size

    def display_width_in(self) -> float:
        """Printed width in inches: the text column, no taller than FIGURE_MAX_H_IN and no
        larger than FIGURE_PX_PER_IN source pixels per inch, cropped or whole (so a tall
        screenshot cannot run off the page). Guides use it in PDF and DOCX."""
        w, h = self.pixel_size()
        return min(CONTENT_W_IN, FIGURE_MAX_H_IN * w / h, w / FIGURE_PX_PER_IN)

    def png_bytes(self) -> bytes:
        """The picture as PNG bytes, cropped in memory (no full screenshot behind a crop)."""
        if self.crop is None:
            return self.path.read_bytes()
        from PIL import Image

        x, y, w, h = self.crop
        with Image.open(self.path) as img:
            buf = io.BytesIO()
            img.crop((x, y, x + w, y + h)).save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    @property
    def data_uri(self) -> str:
        return "data:image/png;base64," + base64.b64encode(self.png_bytes()).decode("ascii")

    @property
    def crop_box_style(self) -> str:
        """CSS for the clip box: the crop's aspect ratio; width capped by --crop-max-h."""
        assert self.crop is not None
        _, _, w, h = self.crop
        return f"aspect-ratio: {w} / {h}; width: min(100%, calc(var(--crop-max-h) * {w / h:.4f}));"

    @property
    def crop_img_style(self) -> str:
        """CSS that scales and shifts the full image so the crop fills the clip box."""
        assert self.crop is not None and self.size is not None
        x, y, w, _ = self.crop
        return (
            f"width: {self.size[0] / w * 100:.4f}%; margin-left: {-x / w * 100:.4f}%;"
            f" margin-top: {-y / w * 100:.4f}%;"
        )


@dataclass(frozen=True)
class PTable:
    columns: list[Runs]
    rows: list[list[Runs]]
    source: Runs | None = None


@dataclass
class PSection:
    heading: str
    blocks: list[Block]
    figure: Figure | None
    table: PTable | None = None
    diagram: str | None = None
    new_page: bool = False
    level: int = 1
    figures: list[Figure] = field(default_factory=list[Figure])  # after ``figure``

    @property
    def all_figures(self) -> list[Figure]:
        return ([self.figure] if self.figure is not None else []) + self.figures


@dataclass
class PSlide:
    title: str
    bullets: list[Runs]
    figure: Figure | None
    notes: str
    cards: Cards | None
    sources: list[str] = field(default_factory=list[str])  # "1. text", numbered per slide
    statement: Runs | None = None
    small_print: Runs | None = None
    table: PTable | None = None
    diagram: str | None = None
    features: list[Runs] = field(default_factory=list[Runs])  # (name, label) per tile
    panels: list[tuple[str, list[Runs]]] = field(default_factory=list[tuple[str, list[Runs]]])
    columns: int = 1
    layout: str = "content"


@dataclass
class Prepared:
    doc: DocContent
    brand: Brand
    title: str
    subtitle: str
    sections: list[PSection]
    slides: list[PSlide]
    footnotes: list[str]
    footer: str
    draft: bool
    title_notes: str = ""


def _package_card(pkg: Package, brand: Brand, notes: Footnotes, where: str) -> Card:
    includes = tuple(parse_inline(i, brand, notes, where) for i in pkg.includes)
    blocks: tuple[Para | Bullets, ...] = (
        Para(parse_inline(pkg.summary, brand, notes, where)),
        Bullets(includes),
        Para((Run(brand.pricing_label, bold=True),)),
    )
    return Card(pkg.name, pkg.mode, blocks)


def brand_block(name: str, brand: Brand, notes: Footnotes, where: str) -> Block:
    if name == "packages":
        return Cards(tuple(_package_card(p, brand, notes, where) for p in brand.packages))
    p = brand.privacy
    return Bullets(
        (
            parse_inline(f"**{p.lead}**", brand, notes, where),
            *(parse_inline(point, brand, notes, where) for point in p.points),
            parse_inline(p.legal_context, brand, notes, where),
        )
    )


def _figure(
    screens_dir: Path,
    name: str | None,
    caption: str | None,
    brand: Brand,
    where: str,
    crop: list[int] | None = None,
) -> Figure | None:
    if not name:
        return None
    path = screens_dir / name
    text = resolve_tokens(caption or "", brand, where)
    if crop is None:
        return Figure(path, text)
    from PIL import Image

    with Image.open(path) as img:
        size = img.size
    x, y, w, h = crop
    if x + w > size[0] or y + h > size[1]:
        raise BuildError(f"{where}: crop {crop} falls outside {name} ({size[0]}x{size[1]})")
    return Figure(path, text, (x, y, w, h), size)


def _titles(doc: DocContent) -> dict[str, str]:
    """Footnote key -> the title printed in the document's sources."""
    return {key: source.title for key, source in doc.footnotes.items()}


def is_draft(doc: DocContent, brand: Brand) -> bool:
    """True while brand.yaml or the document's own content still holds a known placeholder."""
    return bool(unresolved_placeholders(brand) or placeholders_in_text(doc.model_dump_json()))


def footer_text(brand: Brand, draft: bool) -> str:
    parts = [brand.product, brand.company.legal_name, brand.company.website]
    if draft:
        parts.append("DRAFT")
    return " · ".join(parts)


def prepare(doc: DocContent, brand: Brand, screens_dir: Path) -> Prepared:
    """Validate the document (raising BuildError) and resolve its text for rendering."""
    validate_screens(doc, brand, screens_dir)
    validate_sources(doc, REPO)
    notes = Footnotes(_titles(doc))
    sections: list[PSection] = []
    for i, s in enumerate(doc.sections, 1):
        where = f"{doc.id} section {i}"
        blocks: list[Block] = list(parse_body(s.body, brand, notes, where))
        if s.features:
            items: list[Runs] = []
            for key in s.features:
                feature = brand.features.get(key)
                label = feature_label(brand, key, where)
                summary = (
                    resolve_tokens(feature.summary, brand, where) if feature is not None else ""
                )
                items.append(
                    (Run(label, bold=True), Run(f" — {summary}")) if summary else (Run(label),)
                )
            blocks.append(Bullets(tuple(items)))
        if s.block:
            blocks.append(brand_block(s.block, brand, notes, where))
        table = _table(s.table, brand, notes, where) if s.table is not None else None
        sections.append(
            PSection(
                heading=resolve_tokens(s.heading, brand, where),
                blocks=blocks,
                figure=_figure(screens_dir, s.screenshot, s.caption, brand, where, s.crop),
                table=table,
                diagram=s.diagram,
                new_page=s.new_page,
                level=s.level,
                figures=[
                    f
                    for shot in s.figures
                    if (
                        f := _figure(
                            screens_dir, shot.screenshot, shot.caption, brand, where, shot.crop
                        )
                    )
                    is not None
                ],  # fmt: skip
            )
        )
    slides = [_slide(doc, s, i, brand, screens_dir) for i, s in enumerate(doc.slides, 1)]
    return Prepared(
        doc=doc,
        brand=brand,
        title=resolve_tokens(doc.title, brand, doc.id),
        subtitle=resolve_tokens(doc.subtitle, brand, doc.id),
        sections=sections,
        slides=slides,
        footnotes=[notes.text(n) for n in range(1, len(notes.order) + 1)],
        footer=footer_text(brand, is_draft(doc, brand)),
        draft=is_draft(doc, brand),
        title_notes=resolve_tokens(doc.title_notes, brand, doc.id),
    )


def _table(table: Table, brand: Brand, notes: Footnotes, where: str) -> PTable:
    return PTable(
        columns=[parse_inline(c, brand, notes, where) for c in table.columns],
        rows=[[parse_inline(c, brand, notes, where) for c in row] for row in table.rows],
        source=parse_inline(table.source, brand, notes, where) if table.source else None,
    )


def _slide(doc: DocContent, s: Slide, i: int, brand: Brand, screens_dir: Path) -> PSlide:
    """One slide; footnotes are numbered per slide and listed in its sources line."""
    where = f"{doc.id} slide {i}"
    notes = Footnotes(_titles(doc))
    # Parse in reading order, so footnote numbers run top to bottom on the slide.
    statement = parse_inline(s.statement, brand, notes, where) if s.statement else None
    bullets = [parse_inline(b, brand, notes, where) for b in s.bullets]
    table = _table(s.table, brand, notes, where) if s.table is not None else None
    panels = [
        (resolve_tokens(panel.heading, brand, where),
         [parse_inline(b, brand, notes, where) for b in panel.bullets])
        for panel in s.panels
    ]  # fmt: skip
    small_print = parse_inline(s.small_print, brand, notes, where) if s.small_print else None
    cards: Cards | None = None
    if s.block == "packages":
        block = brand_block("packages", brand, notes, where)
        assert isinstance(block, Cards)
        cards = block
    elif s.block == "privacy":
        # The lead as the statement, the brand points unless the slide gives its own bullets,
        # and the legal context as small print.
        p = brand.privacy
        statement = statement or parse_inline(p.lead, brand, notes, where)
        # slide bullets carry no closing period
        points = [point.removesuffix(".") for point in p.points]
        bullets = bullets or [parse_inline(point, brand, notes, where) for point in points]
        small_print = small_print or parse_inline(p.legal_context, brand, notes, where)
    features: list[Runs] = []
    for key in s.features:
        feature_label(brand, key, where)  # unknown keys stop the build
        feature = brand.features[key]
        label = brand.coming_soon_label if feature.status == "coming_soon" else ""
        features.append((Run(feature.name, bold=True), Run(label)))
    sources = [f"{n}. {notes.text(n)}" for n in range(1, len(notes.order) + 1)]
    return PSlide(
        title=resolve_tokens(s.title, brand, where),
        bullets=bullets,
        figure=_figure(screens_dir, s.screenshot, s.caption, brand, where, s.crop),
        notes=resolve_tokens(s.notes, brand, where),
        cards=cards,
        sources=sources,
        statement=statement,
        small_print=small_print,
        table=table,
        diagram=s.diagram,
        features=features,
        panels=panels,
        columns=s.columns,
        layout=s.layout,
    )
