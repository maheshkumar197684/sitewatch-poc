"""The two product catalogues (D2): business edition and technical edition.

Builds the real content files against the real brand.yaml and screenshots, then checks the
structure the plan asks for, the footnote rule for numbers, and the writing rules.
"""

import html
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
# Task A7: the console's incident lifecycle (spec 2026-12-24-incident-archive-design.md), word
# for word in every document, and each package's console window (settings.PACKAGE_WINDOWS).
LIFECYCLE = (
    "Handled incidents stay in the console for 12 or 24 hours, depending on the package, then"
    " move to the archive. The archive keeps them for 2 years, then removes them."
)
WINDOW_LINE = re.compile(r"(12|24)-hour console window, adjustable by Wardline")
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
        # A table's source line (one per table) covers every row of that table.
        source: Runs = s.table.source or ()
        units.append(("table header", tuple(r for cell in s.table.columns for r in cell)))
        units.extend(
            ("table row", (*(r for cell in row for r in cell), *source)) for row in s.table.rows
        )
        if source:
            units.append(("table source", source))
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


def _nosup(runs: Runs) -> str:
    """Text without footnote marks (their numbers move when notes are added)."""
    return "".join(r.text for r in runs if not r.sup)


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
            if WINDOW_LINE.fullmatch(text):  # brand package line, pinned to settings.py below
                continue
            if re.search(r"\d", text) and not any(r.sup for r in runs):
                missing.append(f"{s.heading} / {kind}: {text[:80]}")
    assert missing == []


def test_technical_footnotes_name_existing_repo_files(docs: dict[str, Prepared]) -> None:
    """Each note prints a neutral title; its repo path stays in the content (Ruling D5-2)."""
    sources = docs["technical"].doc.footnotes
    assert len(docs["technical"].footnotes) >= 8
    for key, source in sources.items():
        assert (REPO / source.path).exists(), f"{key}: {source.path}"
        assert source.title.startswith("Wardline"), f"{key}: {source.title}"


def test_technical_rule_waits_match_the_templates(docs: dict[str, Prepared]) -> None:
    s = _section(docs["technical"], "rules")
    assert s.table is not None
    rows = {plain(row[1]): _norm(plain(row[-1])) for row in s.table.rows}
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
        {
            **_catalogue(table=table),
            "footnotes": {
                "c": {"title": "Wardline reference configuration", "path": "docker-compose.yml"}
            },
        }
    )
    p = prepare(doc, load_brand(ws.brand), ws.screens)
    assert p.sections[0].table is not None
    assert p.footnotes == ["Wardline reference configuration"]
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
    # A kind without its own template (guides have guide.html.j2 since D4).
    doc = DocContent.model_validate(tiny_content(kind="deck"))
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert 'class="cover"' in html and "cat-cover" not in html


# --- fix round 1 ------------------------------------------------------------------------------

RECORDED = "Recorded video stays on site; only each incident's short clip goes to the console."
OUTBOUND = (
    "The site box only makes outbound connections. In the reference installation the site box"
    " and console run on the same host. When they run on separate hosts, the link must be"
    " protected with HTTPS, which is configured during installation; this reference stack does"
    " not include it."
)
PUSH_EXCEPTION = (
    "The one exception is the push server, which phones must reach: it listens only on loopback"
    " or a Tailscale address, never on all interfaces, and requires a login."
)
ONE_SIGN_IN = (
    "Today each console has one operator sign-in; separate accounts come with User management"
    " (Coming soon)."
)
OUTAGE = (
    "In a test with synthetic events on our reference stack, an alert raised while the console"
    " was down for 10 minutes arrived after the console restarted; the outbox emptied and nothing"
    " was dropped. It does not cover events that happen while the site box itself is down or"
    " restarting."
)
PACKAGE_RULES = (
    "Wardline Alert uses the starting rules for your site type, set up by our team. Wardline Pro"
    " and Guarded add custom zones and rules, also configured by our team."
)


def _text(docs: dict[str, Prepared], edition: str) -> str:
    return _norm(_all_text(docs[edition]))


def test_no_continuous_recordings_claim(built: tuple[list[str], Path]) -> None:
    assert "continuous recordings" not in REAL_BRAND.read_text(encoding="utf-8").casefold()
    _, out = built
    for pdf in sorted(out.glob("*.pdf")):
        assert "continuous recordings" not in _norm(pdf_text(pdf)).casefold(), pdf.name
    assert "Any recorded video stays on the site box." in _norm(
        pdf_text(out / "catalogue-business.pdf")
    )


def test_recorded_video_statement(docs: dict[str, Prepared]) -> None:
    assert RECORDED in _text(docs, "business")
    assert RECORDED in _text(docs, "technical")
    svg = (TEMPLATES_DIR / "diagrams" / "site-flow.svg").read_text(encoding="utf-8")
    labels = html.unescape(" ".join(re.findall(r"<text[^>]*>([^<]*)</text>", svg)))
    assert RECORDED in labels
    assert "Video stays on site." not in labels


def test_outbound_link_wording(docs: dict[str, Prepared]) -> None:
    text = _text(docs, "technical")
    assert OUTBOUND in text
    assert "outbound https" not in text.casefold()
    svg = (TEMPLATES_DIR / "diagrams" / "architecture.svg").read_text(encoding="utf-8")
    assert "Outbound HTTPS" not in svg and ">Outbound only<" in svg


def test_push_server_is_the_published_exception(docs: dict[str, Prepared]) -> None:
    text = _text(docs, "technical")
    assert text.count(PUSH_EXCEPTION) >= 2  # network requirements and security
    assert "served without a login" in text and "deleted within 1 hour" in text


def test_audit_names_the_signed_in_account_not_a_person(docs: dict[str, Prepared]) -> None:
    business, technical = _text(docs, "business"), _text(docs, "technical")
    assert "with its time and the signed-in account" in business
    assert "part of Wardline Pro and Wardline Guarded" in business
    assert ONE_SIGN_IN in technical
    for text in (business, technical):
        assert "name of the user" not in text and "who handled" not in text


def test_outage_test_wording(docs: dict[str, Prepared]) -> None:
    assert OUTAGE in _text(docs, "technical")


TESTED_ROW = (
    "Laptop-class x86 box (tested: Intel Core i7-8550U, 4 cores, 16 GB RAM) Up to 4 sub-streams"
    " at 640 x 360 and 5 frames per second, detected on the processor"
    " The configuration we test on"
)


def test_hardware_sizing_text_recommends_the_mini_pc(docs: dict[str, Prepared]) -> None:
    s = _section(docs["technical"], "Hardware sizing")
    body = _norm(" ".join(plain(b.runs) for b in s.blocks if isinstance(b, Para)))
    assert "We recommend an Intel N100 or N150 mini PC" in body
    assert "Raspberry Pi 5 with Docker Engine" not in body


def test_sizing_guidance_rows(docs: dict[str, Prepared]) -> None:
    s = _section(docs["technical"], "Hardware sizing")
    assert s.table is not None
    rows = [_norm(" ".join(_nosup(c) for c in row)) for row in s.table.rows]
    assert rows[0] == TESTED_ROW  # the only tested hardware, unchanged
    assert not any("Raspberry Pi, 4 GB" in r for r in rows)
    mini = next(r for r in rows if "mini PC" in r)
    assert mini.startswith("Intel N100 or N150 mini PC, 16 GB RAM, SSD of 512 GB or more")
    assert "Recommended hardware, not yet tested" in mini and "OpenVINO" in mini
    pi5 = next(r for r in rows if "Pi 5" in r)
    assert "AI HAT+" in pi5 and "Guidance only, not yet tested" in pi5 and "very small" in pi5
    # no engineering source sizes sites by camera count: guidance, no number, no cite
    larger = next(r for r in rows if r.startswith("Larger sites"))
    assert "Guidance, not tested:" in larger and not re.search(r"\d", larger)


def test_console_retention_states_the_lifecycle(docs: dict[str, Prepared]) -> None:
    """Task A7: the archive replaces Ruling D2-5's "no automatic expiry"."""
    s = _section(docs["technical"], "Data retention")
    body = _norm(" ".join(_nosup(b.runs) for b in s.blocks if isinstance(b, Para)))
    assert LIFECYCLE in body
    assert "watch Space used on the Archive page" in body
    assert s.table is not None
    rows = {_nosup(row[0]): _norm(_nosup(row[-1])) for row in s.table.rows}
    assert rows["Incident snapshot and short clip"] == (
        "12 or 24 hours in the console, depending on the package, then the archive;"
        " kept 2 years from when first received"
    )
    assert rows["Audit trail"] == "2 years"
    assert "2 years in the archive" not in " ".join(rows.values())


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_package_rules_wording(docs: dict[str, Prepared], edition: str) -> None:
    text = _text(docs, edition)
    assert PACKAGE_RULES in text
    assert "a detected person is never dismissed" in text
    assert "never simply dismissed" not in text


def test_technical_minor_wording(docs: dict[str, Prepared]) -> None:
    text = _text(docs, "technical")
    assert "or a recorded test result" in text
    assert "Live video (Coming soon) will be relayed" in text
    raw = TECHNICAL.read_text(encoding="utf-8")
    assert "6:00\u00a0PM" in raw and "6:00 PM" not in raw
    assert "640\u00a0x\u00a0360" in raw and "640 x 360" not in raw
    assert "Hailo\u20118L" in raw and "Hailo-8L" not in raw
    svg = (TEMPLATES_DIR / "diagrams" / "architecture.svg").read_text(encoding="utf-8")
    assert "CENTRAL SERVICE AND PHONES" in svg


def test_business_minor_wording(docs: dict[str, Prepared]) -> None:
    text = _text(docs, "business")
    assert "Nobody has to guess" not in text
    assert "Here is what we need from you." in text
    assert "These screens are designed and shown as a preview; they are not available yet." in text


def test_security_bullets_cite_their_sources() -> None:
    raw = TECHNICAL.read_text(encoding="utf-8")
    site_keys = re.search(r"\*\*Site keys\.\*\*.*?(?=\n      - )", raw, re.S)
    audit = re.search(r"\*\*Audit trail\.\*\*.*?(?=\n      - )", raw, re.S)
    assert site_keys and "[^spec_poc]" in site_keys.group(0)
    assert audit and "[^enrich]" in audit.group(0)


def test_tables_with_one_source_use_a_source_line(docs: dict[str, Prepared]) -> None:
    for word in ("Detection and rules", "Software components"):
        t = _section(docs["technical"], word).table
        assert t is not None and t.source, word
        assert not any(r.sup for row in t.rows for cell in row for r in cell), word


# --- figure crops -----------------------------------------------------------------------------


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_each_edition_keeps_one_full_ui_shot(docs: dict[str, Prepared], edition: str) -> None:
    figures = [s.figure for s in docs[edition].sections if s.figure is not None]
    assert any(f.crop is None for f in figures)


def test_business_screenshots_are_cropped_to_their_captions(docs: dict[str, Prepared]) -> None:
    crops = {
        s.figure.path.name: s.figure.crop for s in docs["business"].sections if s.figure is not None
    }
    for name in ("alerts-new-alert-navy.png", "noise-navy.png", "alerts-escalated-navy.png"):
        assert crops.get(name) is not None, name


def test_crop_renders_a_clip_box(ws: Workspace) -> None:
    doc = DocContent.model_validate(
        _catalogue(screenshot="alerts-navy.png", caption="Alerts", crop=[10, 20, 100, 50])
    )
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert 'class="crop"' in html and "aspect-ratio: 100 / 50" in html


def test_crop_outside_the_image_is_an_error(ws: Workspace) -> None:
    doc = DocContent.model_validate(
        _catalogue(screenshot="alerts-navy.png", caption="Alerts", crop=[100, 0, 200, 50])
    )
    with pytest.raises(BuildError, match="crop"):
        prepare(doc, load_brand(ws.brand), ws.screens)


def test_crop_needs_a_screenshot(ws: Workspace) -> None:
    # Crops render in DOCX too since D4 (ruling D4-3): tests/docs/test_guides.py.
    with pytest.raises(BuildError):
        load_content(ws.write_content(_catalogue(crop=[0, 0, 10, 10])))


def test_non_breaking_spaces_survive_parsing(docs: dict[str, Prepared]) -> None:
    text = _all_text(docs["technical"])  # not normalized: U+00A0 and U+2011 must be kept
    assert "6:00\u00a0PM" in text and "640\u00a0x\u00a0360" in text and "Hailo\u20118L" in text


# --- Task A7: the incident archive --------------------------------------------------------------

ALL_CONTENT = sorted(CONTENT.glob("*.yaml"))


def _yaml_strings(node: object) -> list[str]:
    """Every string value of a loaded YAML document (comments are not values)."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _yaml_strings(v)]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(node, list):
        return [s for v in node for s in _yaml_strings(v)]  # pyright: ignore[reportUnknownVariableType]
    return []


def _document_words(path: Path) -> str:
    """What a content file says, footnote marks removed and whitespace collapsed."""
    text = " ".join(_yaml_strings(yaml.safe_load(path.read_text(encoding="utf-8"))))
    return _norm(re.sub(r"\[\^[\w-]+\]", "", text))


def test_no_document_says_no_automatic_expiry() -> None:
    assert len(ALL_CONTENT) == 6
    for path in [*ALL_CONTENT, REAL_BRAND]:
        assert "no automatic expiry" not in path.read_text(encoding="utf-8").casefold(), path.name


@pytest.mark.parametrize("path", ALL_CONTENT, ids=lambda p: p.stem)
def test_lifecycle_sentence_in_every_document(path: Path) -> None:
    assert LIFECYCLE in _document_words(path), path.name


def test_package_cards_state_each_console_window(brand: Brand) -> None:
    from sitewatch.console.settings import PACKAGE_WINDOWS

    assert {p.key for p in brand.packages} == set(PACKAGE_WINDOWS)
    for pkg in brand.packages:
        line = f"{PACKAGE_WINDOWS[pkg.key]}-hour console window, adjustable by Wardline"
        assert line in pkg.includes, pkg.key
        assert [i for i in pkg.includes if WINDOW_LINE.fullmatch(i)] == [line], pkg.key


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_catalogue_cards_show_the_console_window(docs: dict[str, Prepared], edition: str) -> None:
    text = _text(docs, edition)
    assert "12-hour console window, adjustable by Wardline" in text
    assert "24-hour console window, adjustable by Wardline" in text


def test_archive_screens_carry_the_sample_data_caption() -> None:
    rules = {r.pattern: r for r in load_brand(REAL_BRAND).screens}
    assert rules["archive-*.png"].caption_must_include == ["Sample data from test footage"]
    assert rules["alerts-recently-handled-*.png"].caption_must_include == [
        "Sample data from test footage"
    ]
    for name in ("archive-month-navy", "archive-month-control-room", "archive-day-navy",
                 "alerts-recently-handled-navy"):  # fmt: skip
        assert (SCREENS / f"{name}.png").is_file(), name
