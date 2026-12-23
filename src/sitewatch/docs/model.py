"""Data models for the Wardline documents: brand data (brand.yaml) and per-document content."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

FeatureStatus = Literal["available", "coming_soon"]
DocKind = Literal["catalogue", "deck", "guide"]
Edition = Literal["business", "technical"]
Format = Literal["pdf", "pptx", "docx"]
BrandBlock = Literal["packages", "privacy"]
# Vector diagrams: docs/wardline/templates/diagrams/<name>.svg in PDFs, python-pptx shapes in decks.
Diagram = Literal["site-flow", "architecture"]
SlideLayout = Literal["content", "statement", "closing"]


class BuildError(Exception):
    """A content or brand problem that stops the build; the message names the culprit."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Company(_Model):
    legal_name: str
    website: str
    email: str
    phone: str
    address: str


class Colors(_Model):
    navy: str = "#0f2238"
    white: str = "#ffffff"
    ink: str = "#1b2430"
    ink_2: str = "#344052"
    muted: str = "#5d6978"
    line: str = "#d6dce4"
    panel: str = "#eef1f5"
    alert_red: str = "#c62828"


class Font(_Model):
    family: str = "IBM Plex Sans"
    fallback: str = "Arial"


class Feature(_Model):
    name: str
    status: FeatureStatus
    aliases: list[str] = Field(default_factory=list[str])
    summary: str = ""


class Package(_Model):
    key: str
    name: str
    mode: str
    summary: str
    includes: list[str]


class Privacy(_Model):
    lead: str
    points: list[str]
    legal_context: str


class ScreenRule(_Model):
    """Usage rule for screenshots whose file name matches ``pattern`` (fnmatch)."""

    pattern: str
    allowed_kinds: list[DocKind] | None = None
    allowed_docs: list[str] | None = None
    caption_must_include: list[str] = Field(default_factory=list[str])


class Brand(_Model):
    product: str
    company: Company
    colors: Colors = Colors()
    font: Font = Font()
    pricing_label: str = "Contact us for pricing"
    coming_soon_label: str = "Coming soon"
    features: dict[str, Feature]
    packages: list[Package]
    privacy: Privacy
    screens: list[ScreenRule] = Field(default_factory=list[ScreenRule])


class Table(_Model):
    """A simple table (PDF sections, slides). Cells: inline markdown, **bold**, [^key], tokens."""

    columns: list[str] = Field(min_length=1)
    rows: list[list[str]] = Field(min_length=1)
    source: str | None = None  # one source line under the table, e.g. "Source: …[^key]"

    @model_validator(mode="after")
    def _rows_match_columns(self) -> "Table":
        for i, row in enumerate(self.rows, 1):
            if len(row) != len(self.columns):
                n = len(self.columns)
                raise ValueError(f"table row {i} has {len(row)} cells, expected {n}")
        return self


def _check_crop(crop: list[int] | None, screenshot: str | None) -> None:
    if crop is not None:
        x, y, w, h = crop
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            raise ValueError(f"crop {crop}: need x, y >= 0 and width, height > 0")
        if not screenshot:
            raise ValueError("crop needs a screenshot")


class Shot(_Model):
    """A further screenshot of a section (``figures``), shown after the first one."""

    screenshot: str
    caption: str
    # Show part of the screenshot, [x, y, width, height] in source pixels.
    crop: list[int] | None = Field(default=None, min_length=4, max_length=4)

    @model_validator(mode="after")
    def _crop_is_a_box(self) -> "Shot":
        _check_crop(self.crop, self.screenshot)
        return self


class Source(_Model):
    """A numbered source note: the neutral title customers read, and the repo path it stands
    for (kept for traceability; the build checks that it exists, it is never printed)."""

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)


class Section(_Model):
    heading: str
    level: Literal[1, 2, 3] = 1  # Heading 1/2/3 (PDF h2/h3/h4; the title is h1)
    body: str = ""
    screenshot: str | None = None
    caption: str | None = None
    features: list[str] = Field(default_factory=list[str])
    block: BrandBlock | None = None
    table: Table | None = None
    diagram: Diagram | None = None  # PDF only
    new_page: bool = False  # start this section on a new page (PDF and DOCX)
    # Show part of the screenshot, [x, y, width, height] in source pixels. The PDF clips it;
    # guides and DOCX embed a picture cropped in memory.
    crop: list[int] | None = Field(default=None, min_length=4, max_length=4)
    figures: list[Shot] = Field(default_factory=list[Shot])  # more screenshots, in order

    @model_validator(mode="after")
    def _crop_is_a_box(self) -> "Section":
        _check_crop(self.crop, self.screenshot)
        return self


class SlidePanel(_Model):
    """One headed column of a slide (``panels``): a heading over bullets, or over one line."""

    heading: str
    bullets: list[str] = Field(min_length=1)


class Slide(_Model):
    """One deck slide. Body parts stack under the title: statement, then one of cards (packages),
    diagram, table, panels (headed columns side by side) or feature tiles, or bullets; a
    screenshot sits right of the bullets, or below them when it is wide. ``layout: statement``
    makes the statement the largest text with a smaller title above it; ``layout: closing`` is
    the navy contact slide (bullets as plain lines).
    """

    title: str
    statement: str = ""  # one large lead sentence under the title
    bullets: list[str] = Field(default_factory=list[str])
    columns: Literal[1, 2] = 1
    screenshot: str | None = None
    caption: str | None = None
    # Show part of the screenshot, [x, y, width, height] in source pixels (a PowerPoint crop).
    crop: list[int] | None = Field(default=None, min_length=4, max_length=4)
    diagram: Diagram | None = None
    table: Table | None = None
    panels: list[SlidePanel] = Field(default_factory=list[SlidePanel], max_length=4)
    features: list[str] = Field(default_factory=list[str])  # tiles: name + Coming soon label
    small_print: str = ""  # a short line above the sources, e.g. a caveat
    notes: str = ""
    block: BrandBlock | None = None
    layout: SlideLayout = "content"

    @model_validator(mode="after")
    def _crop_is_a_box(self) -> "Slide":
        _check_crop(self.crop, self.screenshot)
        return self


class DocContent(_Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    kind: DocKind
    edition: Edition
    title: str
    subtitle: str = ""
    formats: list[Format]
    target_pages: int | None = None
    footnotes: dict[str, Source] = Field(default_factory=dict[str, Source])
    title_notes: str = ""  # speaker notes for the title slide (PPTX)
    contents: bool = False  # a contents list after the cover (PDF page numbers, DOCX TOC field)
    sections: list[Section] = Field(default_factory=list[Section])
    slides: list[Slide] = Field(default_factory=list[Slide])


def _load_yaml(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise BuildError(f"{path}: {exc}") from exc


def load_brand(path: Path) -> Brand:
    try:
        return Brand.model_validate(_load_yaml(path))
    except ValidationError as exc:
        raise BuildError(f"{path}: {exc}") from exc


def load_content(path: Path) -> DocContent:
    try:
        doc = DocContent.model_validate(_load_yaml(path))
    except ValidationError as exc:
        raise BuildError(f"{path}: {exc}") from exc
    if any(f in doc.formats for f in ("pdf", "docx")) and not doc.sections:
        raise BuildError(f"{path}: pdf/docx output needs at least one section")
    if "pptx" in doc.formats and not doc.slides:
        raise BuildError(f"{path}: pptx output needs at least one slide")
    if "docx" in doc.formats:
        for i, s in enumerate(doc.sections, 1):
            if s.diagram is not None:
                raise BuildError(f"{path}: section {i}: diagrams are PDF only (formats has docx)")
    return doc
