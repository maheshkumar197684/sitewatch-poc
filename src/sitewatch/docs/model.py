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
# Vector diagrams in docs/wardline/templates/diagrams/<name>.svg (PDF only).
Diagram = Literal["site-flow", "architecture"]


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
    """A simple table (PDF only). Cells use the inline markdown subset: **bold**, [^key], tokens."""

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


class Section(_Model):
    heading: str
    body: str = ""
    screenshot: str | None = None
    caption: str | None = None
    features: list[str] = Field(default_factory=list[str])
    block: BrandBlock | None = None
    table: Table | None = None  # PDF only
    diagram: Diagram | None = None  # PDF only
    new_page: bool = False  # PDF: start this section on a new page
    # PDF only: show part of the screenshot, [x, y, width, height] in source pixels.
    crop: list[int] | None = Field(default=None, min_length=4, max_length=4)

    @model_validator(mode="after")
    def _crop_is_a_box(self) -> "Section":
        if self.crop is not None:
            x, y, w, h = self.crop
            if x < 0 or y < 0 or w <= 0 or h <= 0:
                raise ValueError(f"crop {self.crop}: need x, y >= 0 and width, height > 0")
            if not self.screenshot:
                raise ValueError("crop needs a screenshot")
        return self


class Slide(_Model):
    title: str
    bullets: list[str] = Field(default_factory=list[str])
    screenshot: str | None = None
    caption: str | None = None
    notes: str = ""
    block: BrandBlock | None = None


class DocContent(_Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    kind: DocKind
    edition: Edition
    title: str
    subtitle: str = ""
    formats: list[Format]
    target_pages: int | None = None
    footnotes: dict[str, str] = Field(default_factory=dict[str, str])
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
            if s.table is not None or s.diagram is not None or s.crop is not None:
                raise BuildError(
                    f"{path}: section {i}: tables, diagrams and crops are PDF only"
                    " (formats has docx)"
                )
    return doc
