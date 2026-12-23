"""The two product catalogues (D2): business edition and technical edition.

Builds the real content files against the real brand.yaml and screenshots, then checks the
structure the plan asks for, the footnote rule for numbers, and the writing rules.
"""

import re
import shutil
from pathlib import Path

import pytest
import yaml
from pypdf import PdfReader

from sitewatch.docs.checks import pdf_text
from sitewatch.docs.model import Brand, BuildError, DocContent, load_brand, load_content
from sitewatch.docs.prepare import Prepared, PSection, prepare
from sitewatch.docs.render_pdf import TEMPLATES_DIR, build_html
from sitewatch.docs.text import Bullets, Cards, Para, Run, Runs, plain
from tests.docs.conftest import REAL_BRAND, REPO, Workspace, tiny_brand, tiny_content

CONTENT = REPO / "docs" / "wardline" / "content"
SCREENS = REPO / "docs" / "wardline" / "screens"
BUSINESS = CONTENT / "catalogue-business.yaml"
TECHNICAL = CONTENT / "catalogue-technical.yaml"
PACKAGES = ("Wardline Alert", "Wardline Pro", "Wardline Guarded")
HYPE = (
    "revolutionary", "cutting-edge", "cutting edge", "seamless", "leverage", "unlock",
    "empower", "game-changer", "game changer", "ai-powered", "in today's world",
    "state-of-the-art", "next-generation", "world-class", "best-in-class", "peace of mind",
    "robust", "harness", "elevate", "supercharge",
)  # fmt: skip
# Timing or performance claims (ruling D2): none in any edition.
PERFORMANCE = re.compile(
    r"latency|response time|within seconds|in seconds|seconds behind|real[- ]time alert"
    r"|\d+(\.\d+)?\s*%|recall|accuracy of|uptime|guarantee|\bSLA\b",
    re.IGNORECASE,
)


@pytest.fixture(scope="module")
def brand() -> Brand:
    return load_brand(REAL_BRAND)


@pytest.fixture(scope="module")
def docs(brand: Brand) -> dict[str, Prepared]:
    return {
        "business": prepare(load_content(BUSINESS), brand, SCREENS),
        "technical": prepare(load_content(TECHNICAL), brand, SCREENS),
    }


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory, chromium: None) -> tuple[list[str], Path]:
    """Both catalogues built by the real pipeline into a temporary dist/ (others excluded)."""
    from sitewatch.docs.pipeline import build

    root = tmp_path_factory.mktemp("catalogues")
    content = root / "content"
    content.mkdir()
    for src in (BUSINESS, TECHNICAL):
        shutil.copy(src, content / src.name)
    out = root / "dist"
    return build(REAL_BRAND, content, SCREENS, out), out


# --- helpers ----------------------------------------------------------------------------------


def _units(s: PSection) -> list[tuple[str, Runs]]:
    """Every text unit of a section (heading, paragraph, bullet, table row, card part)."""
    units: list[tuple[str, Runs]] = [("heading", (Run(s.heading),))]

    def walk(blocks: tuple[Para | Bullets | Cards, ...] | list[Para | Bullets | Cards]) -> None:
        for b in blocks:
            if isinstance(b, Para):
                units.append(("paragraph", b.runs))
            elif isinstance(b, Bullets):
                units.extend(("bullet", item) for item in b.items)
            else:
                for card in b.cards:
                    units.append(("card", (Run(card.title), Run(card.subtitle))))
                    walk(card.blocks)

    walk(s.blocks)
    if s.table is not None:
        units.append(("table header", tuple(r for cell in s.table.columns for r in cell)))
        units.extend(("table row", tuple(r for cell in row for r in cell)) for row in s.table.rows)
    if s.figure is not None:
        units.append(("caption", (Run(s.figure.caption),)))
    return units


def _all_text(p: Prepared) -> str:
    parts = [p.title, p.subtitle]
    for s in p.sections:
        parts.extend(plain(runs) for _, runs in _units(s))
    return "\n".join(parts)


def _section(p: Prepared, word: str) -> PSection:
    for s in p.sections:
        if word.casefold() in s.heading.casefold():
            return s
    raise AssertionError(f"no section heading contains {word!r}: {[s.heading for s in p.sections]}")


def _norm(text: str) -> str:
    return " ".join(text.split())


# --- build ------------------------------------------------------------------------------------


def test_both_catalogues_build_and_pass_every_check(built: tuple[list[str], Path]) -> None:
    problems, out = built
    assert problems == []
    assert (out / "catalogue-business.pdf").is_file()
    assert (out / "catalogue-technical.pdf").is_file()


def test_page_counts_within_target(built: tuple[list[str], Path]) -> None:
    _, out = built
    assert load_content(BUSINESS).target_pages == 8
    assert load_content(TECHNICAL).target_pages == 10
    assert 6 <= len(PdfReader(out / "catalogue-business.pdf").pages) <= 10
    assert 8 <= len(PdfReader(out / "catalogue-technical.pdf").pages) <= 12


def test_footer_is_draft_while_placeholders_remain(built: tuple[list[str], Path]) -> None:
    _, out = built
    for name in ("catalogue-business.pdf", "catalogue-technical.pdf"):
        assert "DRAFT" in pdf_text(out / name)


def test_catalogues_are_pdf_catalogues_of_each_edition() -> None:
    business, technical = load_content(BUSINESS), load_content(TECHNICAL)
    assert (business.id, business.kind, business.edition) == (
        "catalogue-business",
        "catalogue",
        "business",
    )
    assert (technical.id, technical.kind, technical.edition) == (
        "catalogue-technical",
        "catalogue",
        "technical",
    )
    assert business.formats == technical.formats == ["pdf"]


# --- packages and privacy ---------------------------------------------------------------------


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_package_table_has_three_packages_each_with_pricing(
    docs: dict[str, Prepared], brand: Brand, edition: str
) -> None:
    cards = [b for s in docs[edition].sections for b in s.blocks if isinstance(b, Cards)]
    assert len(cards) == 1
    assert tuple(c.title for c in cards[0].cards) == PACKAGES
    for card in cards[0].cards:
        texts = [plain(b.runs) for b in card.blocks if isinstance(b, Para)]
        assert brand.pricing_label in texts, card.title


def test_pdf_shows_every_package_with_pricing(built: tuple[list[str], Path]) -> None:
    _, out = built
    for name in ("catalogue-business.pdf", "catalogue-technical.pdf"):
        text = _norm(pdf_text(out / name))
        for pkg in PACKAGES:
            assert pkg in text, (name, pkg)
        assert text.count("Contact us for pricing") >= 3, name


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_privacy_section_leads(docs: dict[str, Prepared], edition: str) -> None:
    p = docs[edition]
    index = next(i for i, s in enumerate(p.doc.sections) if s.block == "privacy")
    assert index <= 2, "the privacy section must come early (lead)"
    text = _all_text(p)
    for needed in ("No facial recognition", "no license-plate reading", "no biometrics"):
        assert needed.casefold() in text.casefold()
    assert "BIPA" in text and "CUBI" in text and "not legal advice" in text


def test_pdf_privacy_text(built: tuple[list[str], Path]) -> None:
    _, out = built
    for name in ("catalogue-business.pdf", "catalogue-technical.pdf"):
        text = _norm(pdf_text(out / name))
        assert "No facial recognition, no license-plate reading, no biometrics, no audio." in text
        assert "not legal advice" in text


# --- technical edition structure --------------------------------------------------------------


def test_technical_has_architecture_diagram(docs: dict[str, Prepared]) -> None:
    assert _section(docs["technical"], "Architecture").diagram == "architecture"


def test_technical_has_network_sizing_and_retention_tables(docs: dict[str, Prepared]) -> None:
    for word in ("Network requirements", "Hardware sizing", "Data retention"):
        s = _section(docs["technical"], word)
        assert s.table is not None and len(s.table.rows) >= 3, word


def test_technical_has_security_section(docs: dict[str, Prepared]) -> None:
    text = _norm(" ".join(plain(r) for _, r in _units(_section(docs["technical"], "Security"))))
    for needed in ("site", "key", "sign", "audit", "Content-Security-Policy"):
        assert needed.casefold() in text.casefold(), needed


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_coming_soon_list_names_every_coming_soon_feature(brand: Brand, edition: str) -> None:
    doc = load_content(TECHNICAL if edition == "technical" else BUSINESS)
    listed = {key for s in doc.sections for key in s.features}
    coming = {key for key, f in brand.features.items() if f.status == "coming_soon"}
    assert coming <= listed


def test_pdf_shows_coming_soon_list(built: tuple[list[str], Path], brand: Brand) -> None:
    _, out = built
    text = _norm(pdf_text(out / "catalogue-technical.pdf"))
    for f in brand.features.values():
        if f.status == "coming_soon":
            assert f"{f.name} (Coming soon)" in text, f.name


def test_architecture_diagram_is_vector_and_in_the_pdf(
    docs: dict[str, Prepared], built: tuple[list[str], Path]
) -> None:
    html = build_html(docs["technical"])
    assert "<svg" in html and "<img" in html  # diagram as vector shapes, screenshots as images
    _, out = built
    text = _norm(pdf_text(out / "catalogue-technical.pdf"))
    assert "Site box" in text and "Wardline console" in text


def test_diagram_text_has_no_numbers() -> None:
    for svg in (TEMPLATES_DIR / "diagrams").glob("*.svg"):
        for label in re.findall(r"<text[^>]*>([^<]*)</text>", svg.read_text(encoding="utf-8")):
            assert not re.search(r"\d", label), (svg.name, label)


# --- numbers and sources ----------------------------------------------------------------------


def test_every_number_in_technical_has_a_footnote(docs: dict[str, Prepared]) -> None:
    p = docs["technical"]
    assert not re.search(r"\d", p.title + p.subtitle)
    missing: list[str] = []
    for s in p.sections:
        for kind, runs in _units(s):
            text = "".join(r.text for r in runs if not r.sup)
            if re.search(r"\d", text) and not any(r.sup for r in runs):
                missing.append(f"{s.heading} / {kind}: {text[:80]}")
    assert missing == []


def test_technical_footnotes_name_existing_repo_files(docs: dict[str, Prepared]) -> None:
    notes = docs["technical"].footnotes
    assert len(notes) >= 8
    path = re.compile(
        r"(?:README\.md|\.env\.example|docker-compose\.yml|(?:docs|config)/[\w./*-]+)"
    )
    for note in notes:
        found = path.findall(note)
        assert found, f"footnote names no repo file: {note}"
        for rel in found:
            rel = rel.rstrip(".,;)")
            assert list(REPO.glob(rel)) or (REPO / rel).exists(), f"{rel} (in: {note})"


def test_technical_rule_waits_match_the_templates(docs: dict[str, Prepared]) -> None:
    s = _section(docs["technical"], "rules")
    assert s.table is not None
    rows = {plain(row[1]): plain(row[-1]) for row in s.table.rows}
    for tpl in sorted((REPO / "config" / "rules" / "templates").glob("*.yaml")):
        for rule in yaml.safe_load(tpl.read_text(encoding="utf-8"))["rules"]:
            assert rule["id"] in rows, rule["id"]
            wait = rule.get("min_duration_s")
            if wait:
                assert f"{wait} s" in rows[rule["id"]] or f"{wait} seconds" in rows[rule["id"]]


def test_technical_detect_settings_match_frigate(docs: dict[str, Prepared]) -> None:
    detect = yaml.safe_load((REPO / "config" / "frigate" / "live.yml").read_text("utf-8"))["detect"]
    text = _norm(_all_text(docs["technical"]))
    assert f"{detect['width']} x {detect['height']}" in text
    assert f"{detect['fps']} frames per second" in text


# --- writing rules ----------------------------------------------------------------------------


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_writing_rules(docs: dict[str, Prepared], edition: str) -> None:
    text = _all_text(docs[edition])
    folded = text.casefold()
    assert "!" not in text
    assert "?" not in text
    assert [w for w in HYPE if w in folded] == []
    for line in text.splitlines():
        assert line.count("—") <= 1, f"em-dash chain: {line[:80]}"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_no_performance_figures_or_guarantees(docs: dict[str, Prepared], edition: str) -> None:
    text = _all_text(docs[edition])
    assert PERFORMANCE.findall(text) == []


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_results_are_available_after_the_pilot(docs: dict[str, Prepared], edition: str) -> None:
    assert "available after your pilot" in _all_text(docs[edition])


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_hero_and_screenshots_follow_r4(docs: dict[str, Prepared], edition: str) -> None:
    shots = [s.figure.path.name for s in docs[edition].sections if s.figure is not None]
    assert shots, "a catalogue shows the product"
    assert not shots[0].startswith("live-cameras"), "hero is alerts, noise or next phase"
    assert not any(name.startswith("live-video") for name in shots)
    assert any(name.startswith("next-phase") for name in shots)
    for s in docs[edition].sections:
        if s.figure is not None and s.figure.path.name.startswith(("alerts-", "noise-")):
            assert "test footage" in s.figure.caption, s.figure.caption


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_selling_model_both_ways(docs: dict[str, Prepared], edition: str) -> None:
    text = _all_text(docs[edition]).casefold()
    assert "self-monitored" in text
    assert "monitoring center" in text


# --- template features used by the catalogues -------------------------------------------------


def _catalogue(**section: object) -> dict[str, object]:
    doc = tiny_content(kind="catalogue", formats=["pdf"], slides=[])
    doc["sections"] = [{"heading": "Network", "body": "Text.", **section}]
    return doc


def test_catalogue_kind_uses_catalogue_template(ws: Workspace) -> None:
    doc = DocContent.model_validate(_catalogue())
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert 'class="cat-cover"' in html


def test_section_table_renders_with_footnotes(ws: Workspace) -> None:
    table = {"columns": ["Port", "Use"], "rows": [["8080[^c]", "Console"]]}
    doc = DocContent.model_validate(
        {**_catalogue(table=table), "footnotes": {"c": "docker-compose.yml"}}
    )
    p = prepare(doc, load_brand(ws.brand), ws.screens)
    assert p.sections[0].table is not None
    assert p.footnotes == ["docker-compose.yml"]
    html = build_html(p)
    assert "<table" in html and "<th>Port</th>" in html and "<sup>1</sup>" in html


def test_table_rows_must_match_columns(ws: Workspace) -> None:
    path = ws.write_content(_catalogue(table={"columns": ["A", "B"], "rows": [["only one"]]}))
    with pytest.raises(BuildError):
        load_content(path)


def test_unknown_diagram_is_an_error(ws: Workspace) -> None:
    path = ws.write_content(_catalogue(diagram="nope"))
    with pytest.raises(BuildError):
        load_content(path)


def test_tables_and_diagrams_are_pdf_only(ws: Workspace) -> None:
    doc = _catalogue(diagram="architecture")
    doc["formats"] = ["pdf", "docx"]
    path = ws.write_content(doc)
    with pytest.raises(BuildError, match="PDF only"):
        load_content(path)


def test_new_page_sections_break_before(ws: Workspace) -> None:
    doc = DocContent.model_validate(_catalogue(new_page=True))
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert 'class="new-page"' in html


def test_other_kinds_keep_the_base_template(ws: Workspace) -> None:
    ws.write_brand(tiny_brand())
    doc = DocContent.model_validate(tiny_content())
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert 'class="cover"' in html and "cat-cover" not in html
