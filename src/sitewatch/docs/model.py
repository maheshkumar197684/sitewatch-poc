"""Data models for the Wardline documents: brand data (brand.yaml) and per-document content."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

FeatureStatus = Literal["available", "coming_soon"]
DocKind = Literal["catalogue", "deck", "guide"]
Edition = Literal["business", "technical"]
Format = Literal["pdf", "pptx", "docx"]
BrandBlock = Literal["packages", "privacy"]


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


class Section(_Model):
    heading: str
    body: str = ""
    screenshot: str | None = None
    caption: str | None = None
    features: list[str] = Field(default_factory=list[str])
    block: BrandBlock | None = None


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
    return doc
