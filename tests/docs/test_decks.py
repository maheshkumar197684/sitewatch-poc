"""The two sales decks (D3): business deck for buyers, technical deck for IT and security teams.

Builds the real deck content against the real brand.yaml and screenshots, then checks the slide
structure the plan asks for, the design rules (brand colors, IBM Plex, text fit, word limits) and
the fact wording that the catalogue review fixed.
"""

import io
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, cast

import pytest
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.presentation import Presentation as PresentationType
from pptx.shapes.base import BaseShape
from pptx.shapes.picture import Picture
from pptx.slide import Slide

from sitewatch.docs.checks import check_pptx_fit, pptx_text
from sitewatch.docs.model import Brand, load_brand, load_content
from sitewatch.docs.prepare import Prepared, PSlide, prepare
from sitewatch.docs.text import Bullets, Para, Run, Runs, plain
from tests.docs.conftest import REAL_BRAND, REPO, Workspace
from tests.docs.test_catalogues import HYPE, LIFECYCLE, PERFORMANCE, WINDOW_LINE

CONTENT = REPO / "docs" / "wardline" / "content"
SCREENS = REPO / "docs" / "wardline" / "screens"
BUSINESS = CONTENT / "deck-business.yaml"
TECHNICAL = CONTENT / "deck-technical.yaml"
TECH_CATALOGUE = CONTENT / "catalogue-technical.yaml"
DECKS = {"business": BUSINESS, "technical": TECHNICAL}
PACKAGES = ("Wardline Alert", "Wardline Pro", "Wardline Guarded")
PLACEHOLDERS = ("[Company legal name]", "[Website]", "[Email]", "[Phone]", "[Address]")
# Shapes that are not slide body text (word and bullet limits skip them).
NOT_BODY = {"Title", "Caption", "Sources", "Small print", "Footer", "Slide number", "Product"}
MAX_WORDS, MAX_BULLETS, MAX_CARD_WORDS, MAX_DIAGRAM_WORDS = 45, 5, 40, 55
MAX_TABLE_WORDS = 55
MAX_PX_PER_INCH = 140  # screenshot pixels per displayed inch: readable at projector size
EMU_PER_INCH = 914400
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"

OUTBOUND = (
    "The site box only makes outbound connections. In the reference installation the site box"
    " and console run on the same host. When they run on separate hosts, the link must be"
    " protected with HTTPS, which is configured during installation; this reference stack does"
    " not include it."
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


@pytest.fixture(scope="module")
def brand() -> Brand:
    return load_brand(REAL_BRAND)


@pytest.fixture(scope="module")
def decks(brand: Brand) -> dict[str, Prepared]:
    return {name: prepare(load_content(path), brand, SCREENS) for name, path in DECKS.items()}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[str], Path]:
    """Both decks built by the real pipeline into a temporary dist/ (other documents excluded)."""
    from sitewatch.docs.pipeline import build

    root = tmp_path_factory.mktemp("decks")
    content = root / "content"
    content.mkdir()
    for src in DECKS.values():
        shutil.copy(src, content / src.name)
    out = root / "dist"
    return build(REAL_BRAND, content, SCREENS, out), out


def _pptx(built: tuple[list[str], Path], edition: str) -> Path:
    return built[1] / f"deck-{edition}.pptx"


def _open(built: tuple[list[str], Path], edition: str) -> PresentationType:
    return Presentation(str(_pptx(built, edition)))


def _norm(text: str) -> str:
    return " ".join(text.split())


def _shapes(slide: Slide) -> list[BaseShape]:
    return list(slide.shapes)


def _frame_text(shape: BaseShape) -> str:
    if not shape.has_text_frame:
        return ""
    return cast(Any, shape).text_frame.text


def _notes(slide: Slide) -> str:
    if not slide.has_notes_slide:
        return ""
    frame = slide.notes_slide.notes_text_frame
    return frame.text if frame is not None else ""


def _slide_text(p: Prepared, s: PSlide) -> str:
    """The on-slide words of one prepared slide (no notes, footer or sources)."""
    parts = [s.title, *(plain(b) for b in s.bullets)]
    if s.statement:
        parts.append(plain(s.statement))
    if s.small_print:
        parts.append(plain(s.small_print))
    if s.table is not None:
        parts += [plain(c) for c in s.table.columns]
        parts += [plain(c) for row in s.table.rows for c in row]
    parts += [plain(f) for f in s.features]
    if s.figure is not None:
        parts.append(s.figure.caption)
    if s.cards is not None:
        for card in s.cards.cards:
            parts += [card.title, card.subtitle]
            for block in card.blocks:
                if isinstance(block, Para):
                    parts.append(plain(block.runs))
                elif isinstance(block, Bullets):
                    parts += [plain(i) for i in block.items]
    return "\n".join(parts)


def _deck_text(p: Prepared) -> str:
    """Everything a deck says: title slide, slide text and speaker notes."""
    parts = [p.title, p.subtitle, p.title_notes]
    for s in p.slides:
        parts += [_slide_text(p, s), s.notes]
    return _norm("\n".join(parts))


# --- build and structure ----------------------------------------------------------------------


def test_both_decks_build_and_pass_every_check(built: tuple[list[str], Path]) -> None:
    problems, out = built
    assert problems == []
    assert _pptx(built, "business").is_file() and _pptx(built, "technical").is_file()


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_deck_is_a_pptx_deck_of_its_edition(edition: str) -> None:
    doc = load_content(DECKS[edition])
    assert (doc.id, doc.kind, doc.edition) == (f"deck-{edition}", "deck", edition)
    assert doc.formats == ["pptx"]
    assert doc.target_pages == 12


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_slide_count_and_16_by_9(built: tuple[list[str], Path], edition: str) -> None:
    prs = _open(built, edition)
    assert 10 <= len(prs.slides) <= 14
    assert prs.slide_width is not None and prs.slide_height is not None
    assert abs(prs.slide_width / prs.slide_height - 16 / 9) < 0.01


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_required_slides(decks: dict[str, Prepared], brand: Brand, edition: str) -> None:
    p = decks[edition]
    doc = p.doc
    slides = doc.slides
    # problem first: what is wrong with plain motion alarms
    first = _norm(f"{slides[0].title} {' '.join(slides[0].bullets)} {slides[0].notes}")
    assert "motion" in first.casefold()
    assert any(s.diagram is not None for s in slides), "how it works: a vector diagram"
    shots = [s for s in slides if s.screenshot]
    assert len(shots) >= (3 if edition == "business" else 2)
    privacy = next(i for i, s in enumerate(slides) if s.block == "privacy")
    assert privacy <= 4, "privacy leads: within the first slides"
    assert sum(s.block == "packages" for s in slides) == 1
    assert any("pilot" in s.title.casefold() for s in slides), "next steps: the pilot"
    last = p.slides[-1]
    assert doc.slides[-1].layout == "closing"
    text = _slide_text(p, last)
    assert brand.pricing_label in text
    for placeholder in PLACEHOLDERS:
        assert placeholder in text, placeholder


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_title_slide_first(built: tuple[list[str], Path], edition: str) -> None:
    prs = _open(built, edition)
    doc = load_content(DECKS[edition])
    first = " ".join(_frame_text(s) for s in _shapes(prs.slides[0]))
    assert doc.title in first


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_speaker_notes_on_every_slide(built: tuple[list[str], Path], edition: str) -> None:
    for index, slide in enumerate(_open(built, edition).slides, 1):
        assert len(_notes(slide).split()) >= 25, f"slide {index} needs speaker notes"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_no_text_frame_overflows(built: tuple[list[str], Path], edition: str) -> None:
    assert check_pptx_fit(_pptx(built, edition)) == []


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_draft_footer_on_every_slide(built: tuple[list[str], Path], edition: str) -> None:
    for index, slide in enumerate(_open(built, edition).slides, 1):
        footers = [_frame_text(s) for s in _shapes(slide) if s.name == "Footer"]
        assert footers and "DRAFT" in footers[0], f"slide {index}"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_packages_slide_shows_pricing(built: tuple[list[str], Path], edition: str) -> None:
    prs = _open(built, edition)
    texts = ["\n".join(_frame_text(s) for s in _shapes(slide)) for slide in prs.slides]
    package_slides = [t for t in texts if all(pkg in t for pkg in PACKAGES)]
    assert len(package_slides) == 1
    assert package_slides[0].count("Contact us for pricing") == 3


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_privacy_slide(built: tuple[list[str], Path], edition: str) -> None:
    prs = _open(built, edition)
    texts = [_norm(" ".join(_frame_text(s) for s in _shapes(slide))) for slide in prs.slides]
    lead = "No facial recognition, no license-plate reading, no biometrics, no audio."
    index = next(i for i, t in enumerate(texts) if lead in t)
    assert index <= 5
    assert "BIPA" in texts[index] and "CUBI" in texts[index]
    assert "not legal advice" in texts[index]


# --- design rules -----------------------------------------------------------------------------


def _slide_xml(path: Path) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(path) as z:
        names = sorted(
            (n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.findall(r"\d+", n)[0]),
        )
        return [(n, z.read(n)) for n in names]


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_only_brand_colors_and_red_only_for_alerts(
    built: tuple[list[str], Path], brand: Brand, edition: str
) -> None:
    palette = {c.lstrip("#").upper() for c in brand.colors.model_dump().values()}
    red = brand.colors.alert_red.lstrip("#").upper()
    for name, xml in _slide_xml(_pptx(built, edition)):
        root = etree.fromstring(xml)
        assert list(root.iter(f"{A}gradFill")) == [], f"{name}: gradient"
        assert list(root.iter(f"{A}schemeClr")) == [], f"{name}: theme color reference"
        assert list(root.iter(f"{P}style")) == [], f"{name}: shape style (theme effects)"
        for shape in root.iter(f"{P}sp", f"{P}cxnSp", f"{P}graphicFrame", f"{P}pic"):
            label = next(shape.iter(f"{P}cNvPr")).get("name", "")
            colors = {c.get("val", "").upper() for c in shape.iter(f"{A}srgbClr")}
            assert colors <= palette, f"{name} {label}: {colors - palette}"
            if red in colors:
                assert label.startswith("Alert"), f"{name} {label}: red is for alerts only"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_every_run_is_ibm_plex_sans(built: tuple[list[str], Path], edition: str) -> None:
    for name, xml in _slide_xml(_pptx(built, edition)):
        root = etree.fromstring(xml)
        for run in root.iter(f"{A}r"):
            latin = run.find(f"{A}rPr/{A}latin")
            assert latin is not None and latin.get("typeface") == "IBM Plex Sans", name


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_theme_is_branded(built: tuple[list[str], Path], brand: Brand, edition: str) -> None:
    """The deck master (generated in code): theme fonts are IBM Plex Sans, colors the brand's."""
    with zipfile.ZipFile(_pptx(built, edition)) as z:
        theme = etree.fromstring(z.read("ppt/theme/theme1.xml"))
    for tag in ("majorFont", "minorFont"):
        latin = next(theme.iter(f"{A}{tag}")).find(f"{A}latin")
        assert latin is not None and latin.get("typeface") == "IBM Plex Sans"
    scheme = next(theme.iter(f"{A}clrScheme"))
    palette = {c.lstrip("#").upper() for c in brand.colors.model_dump().values()}
    values = {c.get("val", "").upper() for c in scheme.iter(f"{A}srgbClr")}
    values |= {c.get("lastClr", "").upper() for c in scheme.iter(f"{A}sysClr")}
    assert values <= palette
    dk2 = scheme.find(f"{A}dk2/{A}srgbClr")
    assert dk2 is not None and dk2.get("val", "").upper() == brand.colors.navy.lstrip("#").upper()


def _body_shapes(slide: Slide) -> list[BaseShape]:
    return [
        s
        for s in _shapes(slide)
        if s.name not in NOT_BODY and not s.name.startswith(("Diagram", "Card", "Picture"))
    ]


def _words(text: str) -> int:
    return len(text.split())


def _bullets(shape: BaseShape) -> int:
    if not shape.has_text_frame:
        return 0
    paras = cast(Any, shape).text_frame.paragraphs
    return sum(1 for p in paras if p._p.find(f"{A}pPr/{A}buChar") is not None)


def _table_text(shape: BaseShape) -> str:
    if not getattr(shape, "has_table", False):
        return ""
    table = cast(Any, shape).table
    return " ".join(cell.text for row in table.rows for cell in row.cells)


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_slides_stay_short(built: tuple[list[str], Path], edition: str) -> None:
    """About 5 bullets and 40 words on a slide; the detail lives in the speaker notes."""
    for index, slide in enumerate(_open(built, edition).slides, 1):
        if index == 1:
            continue  # title slide: title and subtitle only
        body = _body_shapes(slide)
        words = sum(_words(_frame_text(s)) for s in body)
        table = sum(_words(_table_text(s)) for s in body)
        assert words <= MAX_WORDS, f"slide {index}: {words} words"
        # a reference table (technical deck) reads row by row: a little more room
        assert words + table <= (MAX_TABLE_WORDS if table else MAX_WORDS), f"slide {index}"
        assert sum(_bullets(s) for s in body) <= MAX_BULLETS, f"slide {index}: bullets"
        cards: dict[str, int] = {}
        for s in _shapes(slide):
            if s.name.startswith("Card"):
                key = s.name.split(" ")[1]
                cards[key] = cards.get(key, 0) + _words(_frame_text(s))
                assert _bullets(s) <= MAX_BULLETS, f"slide {index} {s.name}"
        for key, count in cards.items():
            assert count <= MAX_CARD_WORDS, f"slide {index} card {key}: {count} words"
        diagram = sum(
            _words(_frame_text(s)) for s in _shapes(slide) if s.name.startswith("Diagram")
        )
        assert diagram <= MAX_DIAGRAM_WORDS, f"slide {index}: diagram {diagram} words"


SENTENCE_CASE_OK = {"Wardline", "IT"}


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_titles_in_sentence_case(edition: str) -> None:
    doc = load_content(DECKS[edition])
    for title in [doc.title, *(s.title for s in doc.slides)]:
        words = re.findall(r"[A-Za-z][\w'-]*", title)
        assert words[0][0].isupper(), title
        for word in words[1:]:
            assert not word[0].isupper() or word in SENTENCE_CASE_OK, f"{title!r}: {word}"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_screenshots_are_readable_at_projector_size(
    built: tuple[list[str], Path], edition: str
) -> None:
    found = 0
    for index, slide in enumerate(_open(built, edition).slides, 1):
        for shape in _shapes(slide):
            if not isinstance(shape, Picture):
                continue
            found += 1
            with Image.open(io.BytesIO(shape.image.blob)) as img:
                px_w = img.size[0]
            visible = px_w * (1 - shape.crop_left - shape.crop_right)
            inches = (shape.width or 0) / EMU_PER_INCH
            assert visible / inches <= MAX_PX_PER_INCH, f"slide {index}: {visible / inches:.0f}"
    assert found >= 2


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_screenshots_follow_r4(decks: dict[str, Prepared], edition: str) -> None:
    shots = [s.figure for s in decks[edition].slides if s.figure is not None]
    names = [f.path.name for f in shots]
    assert not names[0].startswith("live-cameras"), "hero is alerts, noise or next phase"
    assert not any(n.startswith(("live-video", "live-cameras")) for n in names)
    assert any(n.startswith("next-phase") for n in names)
    for f in shots:
        if f.path.name.startswith(("alerts-", "noise-", "audit-")):
            assert "Sample data from test footage" in f.caption, f.caption
        assert f.crop is not None, f"{f.path.name}: crop to what the slide is about"


# --- writing rules ----------------------------------------------------------------------------


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_writing_rules(
    decks: dict[str, Prepared], built: tuple[list[str], Path], edition: str
) -> None:
    for text in (_deck_text(decks[edition]), pptx_text(_pptx(built, edition))):
        folded = text.casefold()
        assert "!" not in text
        assert "?" not in text
        assert [w for w in HYPE if w in folded] == []
        assert "—" not in text, "no em dashes on slides or in notes"
        assert "continuous recordings" not in folded


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_no_performance_figures_or_guarantees(decks: dict[str, Prepared], edition: str) -> None:
    assert PERFORMANCE.findall(_deck_text(decks[edition])) == []


def test_business_deck_has_no_numbers(decks: dict[str, Prepared]) -> None:
    """Ruling D2, with one exception (Task A7): the console lifecycle sentence and each
    package's console window, which the spec requires word for word in every document."""
    text = WINDOW_LINE.sub("", _deck_text(decks["business"]).replace(LIFECYCLE, ""))
    assert re.findall(r"\d+", text) == []


def _units(s: PSlide) -> list[tuple[str, Runs]]:
    """Each on-slide text unit of a prepared slide; a table row is one unit."""
    units: list[tuple[str, Runs]] = [("title", (Run(s.title),))]
    if s.statement:
        units.append(("statement", s.statement))
    if s.small_print:
        units.append(("small print", s.small_print))
    units += [("bullet", b) for b in s.bullets]
    units += [("feature", f) for f in s.features]
    if s.table is not None:
        units.append(("table header", tuple(r for c in s.table.columns for r in c)))
        units += [("table row", tuple(r for c in row for r in c)) for row in s.table.rows]
    if s.cards is not None:
        for card in s.cards.cards:
            for block in card.blocks:
                if isinstance(block, Para):
                    units.append(("card", block.runs))
                elif isinstance(block, Bullets):
                    units += [("card bullet", i) for i in block.items]
    return units


def test_every_number_on_a_technical_slide_has_a_source(decks: dict[str, Prepared]) -> None:
    p = decks["technical"]
    assert not re.search(r"\d", p.title + p.subtitle)
    missing: list[str] = []
    for s in p.slides:
        for kind, runs in _units(s):
            text = "".join(r.text for r in runs if not r.sup)
            if WINDOW_LINE.fullmatch(text):  # brand package line, pinned to settings.py
                continue
            if re.search(r"\d", text) and not any(r.sup for r in runs):
                missing.append(f"{s.title} / {kind}: {text[:80]}")
        if s.figure is not None:
            assert not re.search(r"\d", s.figure.caption), s.figure.caption
        used = sorted({int(r.text) for _, runs in _units(s) for r in runs if r.sup})
        assert [int(src.split(".")[0]) for src in s.sources] == used, s.title
        assert used == list(range(1, len(used) + 1)), f"{s.title}: numbered per slide"
    assert missing == []


def test_technical_sources_name_existing_repo_files(decks: dict[str, Prepared]) -> None:
    """Slides print neutral titles; each note's repo path exists (Ruling D5-2)."""
    sources = {src for s in decks["technical"].slides for src in s.sources}
    assert len(sources) >= 6
    assert all(src.split(". ", 1)[1].startswith("Wardline") for src in sources), sources
    for key, source in decks["technical"].doc.footnotes.items():
        assert (REPO / source.path).exists(), f"{key}: {source.path}"


def test_sources_line_is_on_the_slide(
    built: tuple[list[str], Path], decks: dict[str, Prepared]
) -> None:
    prs = _open(built, "technical")
    for s, slide in zip(decks["technical"].slides, list(prs.slides)[1:], strict=True):
        sources = [_frame_text(x) for x in _shapes(slide) if x.name == "Sources"]
        if s.sources:
            assert sources and all(src in sources[0] for src in s.sources), s.title
        else:
            assert not sources, s.title


def test_technical_notes_quote_only_catalogue_numbers(decks: dict[str, Prepared]) -> None:
    catalogue = set(re.findall(r"\d+(?:\.\d+)?", TECH_CATALOGUE.read_text(encoding="utf-8")))
    p = decks["technical"]
    for notes in [p.title_notes, *(s.notes for s in p.slides)]:
        extra = set(re.findall(r"\d+(?:\.\d+)?", notes)) - catalogue
        assert extra == set(), f"{extra} in: {notes[:60]}"


# --- facts fixed in the catalogue review ------------------------------------------------------


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_shared_fact_wording(decks: dict[str, Prepared], edition: str) -> None:
    text = _deck_text(decks[edition])
    assert PACKAGE_RULES in text
    assert "a detected person is never dismissed" in text
    assert "the signed-in account" in text
    assert "our monitoring center" in text or "Our operators" in text
    assert "available after your pilot" in text
    for wrong in ("name of the user", "who handled", "your own monitoring center"):
        assert wrong not in text


def test_technical_fact_wording(decks: dict[str, Prepared]) -> None:
    p = decks["technical"]
    text = _deck_text(p)
    on_slides = _norm(" ".join(_slide_text(p, s) for s in p.slides))
    assert OUTBOUND in on_slides
    assert "The site box only makes outbound connections" in on_slides
    assert "The one exception is the push server" in on_slides
    assert "No automatic expiry" not in text
    assert LIFECYCLE in text
    assert "12 or 24 hours in the console, then archived until 2 years old" in on_slides
    assert "2 years in the archive" not in on_slides
    assert OUTAGE in text
    assert "synthetic events" in on_slides
    assert "Guidance only, not yet tested" in on_slides
    assert "outbound https" not in text.casefold()


def test_hardware_slide_recommends_the_mini_pc(decks: dict[str, Prepared]) -> None:
    """Owner decision 2026-12-24: the Intel mini PC is the recommended (untested) site box."""
    s = next(x for x in decks["technical"].slides if x.title == "Hardware sizing")
    assert s.table is not None
    rows = [
        _norm(" ".join("".join(r.text for r in c if not r.sup) for c in row))
        for row in s.table.rows
    ]
    assert rows[0] == "Laptop-class x86, tested Up to 4 sub-streams"  # unchanged
    assert not any("Raspberry Pi, 4 GB" in r for r in rows)
    mini = next(r for r in rows if "mini PC" in r)
    assert mini == "Intel N100 or N150 mini PC Recommended hardware, not yet tested"
    pi5 = next(r for r in rows if "Pi 5" in r)
    assert "AI HAT+" in pi5 and "Guidance only, not yet tested" in pi5
    notes = _norm(s.notes)
    assert "We recommend an Intel N100 or N150 mini PC" in notes
    assert "laptop-class Intel Core i7-8550U with 4 cores and 16 GB of RAM" in notes
    assert "4 GB Pi" not in notes and "Raspberry Pi 5 with Docker Engine" not in notes


def test_technical_deck_lists_every_coming_soon_feature(
    decks: dict[str, Prepared], brand: Brand
) -> None:
    text = _deck_text(decks["technical"])
    for f in brand.features.values():
        if f.status == "coming_soon":
            assert f.name in text, f.name
    assert any(s.features for s in decks["technical"].slides)


# --- renderer features used by the decks ------------------------------------------------------


def _deck(**slide: object) -> dict[str, object]:
    from tests.docs.conftest import tiny_content

    return tiny_content(
        kind="deck",
        formats=["pptx"],
        sections=[],
        slides=[{"title": "Network", "notes": "Talk.", **slide}],
    )


def _write(ws: Workspace, doc: dict[str, object]) -> Path:
    from sitewatch.docs.model import DocContent
    from sitewatch.docs.render_pptx import write_pptx

    out = ws.root / "deck.pptx"
    write_pptx(DocContent.model_validate(doc), load_brand(ws.brand), ws.screens, out)
    return out


def test_pptx_fit_flags_an_overflowing_table(ws: Workspace) -> None:
    long = "a long cell text that wraps over many lines " * 6
    table = {"columns": ["Connection", "Port"], "rows": [[long, long]] * 6}
    problems = check_pptx_fit(_write(ws, _deck(table=table)))
    assert problems and "table" in problems[0]


def test_slide_crop_is_checked(ws: Workspace) -> None:
    from sitewatch.docs.model import BuildError

    with pytest.raises(BuildError, match="crop"):
        _write(ws, _deck(screenshot="alerts-navy.png", caption="Alerts", crop=[150, 0, 96, 54]))


def test_slide_features_render_labeled_tiles(ws: Workspace) -> None:
    text = pptx_text(_write(ws, _deck(features=["live_video", "camera_discovery"])))
    assert "Live video" in text and "Camera discovery" in text
    from sitewatch.docs.checks import coming_soon_violations

    assert coming_soon_violations(text, load_brand(ws.brand)) == []


def test_slide_diagram_is_drawn_with_shapes(ws: Workspace) -> None:
    prs = Presentation(str(_write(ws, _deck(diagram="architecture"))))
    names = [s.name for s in prs.slides[1].shapes]
    assert sum(n.startswith("Diagram") for n in names) >= 8
    assert not any(isinstance(s, Picture) for s in prs.slides[1].shapes)


def test_title_slide_has_notes(ws: Workspace) -> None:
    doc = _deck()
    doc["title_notes"] = "Welcome everyone."
    prs = Presentation(str(_write(ws, doc)))
    assert _notes(prs.slides[0]) == "Welcome everyone."


def test_closing_layout_is_navy(ws: Workspace) -> None:
    out = _write(ws, _deck(layout="closing", statement="{{pricing}}."))
    slide = Presentation(str(out)).slides[1]
    assert slide.background.fill.fore_color.rgb == (0x0F, 0x22, 0x38)
    assert cast(Any, slide).element.get("showMasterSp") == "0", "no layout rules on navy"
    assert "Contact us for pricing." in pptx_text(out)


# --- fix round 1 ------------------------------------------------------------------------------

PERSON_RULE = (
    "During monitored hours a detected person is never dismissed unless a rule allows people at"
    " that time"
)
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
SLIDE_CX, SLIDE_CY = 12192000, 6858000


def _textbox_deck(tmp: Path, paras: list[str], size: float, width_in: float, height_pt: float):
    """A one-frame deck: ``paras`` at ``size`` points in a frame with no insets."""
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Emu, Inches, Pt

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(width_in), Emu(int(Pt(height_pt))))
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, text in enumerate(paras):
        para = tf.add_paragraph() if i else tf.paragraphs[0]
        run = para.add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.name = "IBM Plex Sans"
    out = tmp / "frame.pptx"
    prs.save(str(out))
    return out


def test_line_height_comes_from_the_plex_font() -> None:
    from sitewatch.docs.metrics import line_height

    assert line_height() == pytest.approx(1.30, abs=0.005)


def test_fit_check_uses_plex_line_spacing(tmp_path: Path) -> None:
    """Three 20 pt lines need 78 pt at 1.30 em: a 75 pt frame fits at 1.2 but not at 1.3."""
    out = _textbox_deck(tmp_path, ["Site box", "Console", "Phone"], 20, 6, 75)
    assert check_pptx_fit(out), "a frame that fits only at 1.2 line spacing must fail"
    out = _textbox_deck(tmp_path, ["Site box", "Console", "Phone"], 20, 6, 80)
    assert check_pptx_fit(out) == []


def test_fit_check_keeps_a_margin_on_one_line_frames(tmp_path: Path) -> None:
    """A line that fills 97% of its frame may wrap in PowerPoint: it must not pass."""
    from sitewatch.docs.metrics import text_width

    text = "Wardline console"
    width_in = text_width(text, 30, False) / 0.97 / 72
    out = _textbox_deck(tmp_path, [text], 30, width_in, 30 * 1.35)
    assert check_pptx_fit(out), "a one-line frame filled to 97% must fail"
    out = _textbox_deck(tmp_path, [text], 30, width_in * 1.1, 30 * 1.35)
    assert check_pptx_fit(out) == []


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_slide_size_is_16_by_9_in_emu(built: tuple[list[str], Path], edition: str) -> None:
    with zipfile.ZipFile(_pptx(built, edition)) as z:
        root = etree.fromstring(z.read("ppt/presentation.xml"))
    size = root.find(f"{P}sldSz")
    assert size is not None
    assert (size.get("cx"), size.get("cy")) == (str(SLIDE_CX), str(SLIDE_CY))
    assert size.get("type") is None, "no screen4x3 type on a 16:9 deck"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_master_has_two_branded_16_by_9_layouts(
    built: tuple[list[str], Path], edition: str
) -> None:
    prs = _open(built, edition)
    assert [layout.name for layout in prs.slide_layouts] == ["Title Only", "Blank"]
    width = prs.slide_width or 0
    for owner in [prs.slide_master, *prs.slide_layouts]:
        for ph in owner.placeholders:
            right = (ph.left or 0) + (ph.width or 0)
            assert right <= width, f"{owner.name} {ph.name}: past the slide edge"
    with zipfile.ZipFile(_pptx(built, edition)) as z:
        parts = [n for n in z.namelist() if re.search(r"slide(Master|Layout)\d+\.xml$", n)]
        assert len([n for n in parts if "Layout" in n]) == 2
        for name in parts:
            xml = z.read(name).decode("utf-8")
            assert "Arial" not in xml, f"{name}: Arial bullet font"
            faces = set(re.findall(r'<a:latin typeface="([^"]*)"', xml))
            assert faces <= {"IBM Plex Sans", "+mj-lt", "+mn-lt"}, f"{name}: {faces}"
    title_only = prs.slide_layouts[0]
    names = [s.name for s in title_only.shapes]
    assert "Accent rule" in names and "Footer rule" in names


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_notes_master_theme_is_plex(built: tuple[list[str], Path], edition: str) -> None:
    with zipfile.ZipFile(_pptx(built, edition)) as z:
        rels = etree.fromstring(z.read("ppt/notesMasters/_rels/notesMaster1.xml.rels"))
        target = next(r.get("Target") for r in rels if r.get("Type", "").endswith("/theme"))
        theme = etree.fromstring(z.read("ppt/theme/" + target.rsplit("/", 1)[-1]))
    for tag in ("majorFont", "minorFont"):
        latin = next(theme.iter(f"{A}{tag}")).find(f"{A}latin")
        assert latin is not None and latin.get("typeface") == "IBM Plex Sans"


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_pictures_are_cropped_before_insertion(
    built: tuple[list[str], Path], decks: dict[str, Prepared], edition: str
) -> None:
    """No full screenshot hides behind a PowerPoint crop: the embedded image is the crop."""
    for name, xml in _slide_xml(_pptx(built, edition)):
        assert b"srcRect" not in xml, f"{name}: picture cropped in PowerPoint"
    crops = [s.figure.crop for s in decks[edition].slides if s.figure is not None]
    sizes: list[tuple[int, int]] = []
    for slide in _open(built, edition).slides:
        for shape in _shapes(slide):
            if isinstance(shape, Picture):
                with Image.open(io.BytesIO(shape.image.blob)) as img:
                    sizes.append(img.size)
    assert sizes == [(c[2], c[3]) for c in crops if c is not None]


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_footer_slide_number_is_a_field(built: tuple[list[str], Path], edition: str) -> None:
    for index, (name, xml) in enumerate(_slide_xml(_pptx(built, edition)), 1):
        if index == 1:
            continue  # the title slide has no number
        root = etree.fromstring(xml)
        fields = [f for f in root.iter(f"{A}fld") if f.get("type") == "slidenum"]
        assert len(fields) == 1, name
        text = fields[0].find(f"{A}t")
        assert text is not None and text.text == str(index), name


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_content_titles_are_title_placeholders(built: tuple[list[str], Path], edition: str) -> None:
    from pptx.enum.shapes import PP_PLACEHOLDER

    for index, slide in enumerate(_open(built, edition).slides, 1):
        title = slide.shapes.title
        assert title is not None and title.name == "Title", f"slide {index}"
        assert cast(Any, title).placeholder_format.type == PP_PLACEHOLDER.TITLE


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_runs_are_us_english(built: tuple[list[str], Path], edition: str) -> None:
    for name, xml in _slide_xml(_pptx(built, edition)):
        root = etree.fromstring(xml)
        for run in root.iter(f"{A}r", f"{A}fld"):
            rpr = run.find(f"{A}rPr")
            assert rpr is not None and rpr.get("lang") == "en-US", name


@pytest.mark.parametrize("edition", ["business", "technical"])
def test_person_rule_has_its_qualifier(decks: dict[str, Prepared], edition: str) -> None:
    p = decks[edition]
    on_slides = _norm(" ".join(_slide_text(p, s) for s in p.slides))
    assert PERSON_RULE in on_slides
    unqualified = re.findall(r"never dismissed(?! unless)[^.]*\.", on_slides)
    assert unqualified == [], unqualified


def test_business_notes_claim_no_more_than_the_catalogue(decks: dict[str, Prepared]) -> None:
    p = decks["business"]
    notes = _norm(" ".join([p.title_notes, *(s.notes for s in p.slides)]))
    assert "Everything I show you is in the product today, except screens marked Coming soon." in (
        notes
    )
    assert "Everything I show you today is in the product now" not in notes
    assert "nobody has to work out why" not in notes
    assert "Nothing just disappears" not in notes
    assert "Each one is kept with its reason." in notes


def test_technical_network_and_push_wording(decks: dict[str, Prepared]) -> None:
    p = decks["technical"]
    on_slides = _norm(" ".join(_slide_text(p, s) for s in p.slides))
    assert "Outbound only; HTTPS required on separate hosts, set up at installation" in on_slides
    assert "HTTP 8080, loopback only in the reference stack" in on_slides
    assert "A push that fails before reaching the push server is retried twice" in on_slides
    assert "console down for 10 minutes and nothing was dropped" in on_slides
    assert "A failed push is retried" not in on_slides
    assert any(s.title == "What crosses your network" for s in p.slides)
    for s in p.slides:  # small print never repeats the slide title
        if s.small_print:
            assert s.title.casefold() not in plain(s.small_print).casefold(), s.title
    privacy = next(s for s in p.slides if s.title == "Privacy by design")
    text = _norm(_slide_text(p, privacy))
    assert (
        "The console keeps only the incident snapshot and a short clip; any recorded video stays"
        " on the site box" in text
    )


def test_architecture_link_label_stays_between_the_panels(ws: Workspace) -> None:
    prs = Presentation(str(_write(ws, _deck(diagram="architecture"))))
    shapes = {s.name: s for s in prs.slides[1].shapes}
    label = shapes["Diagram Outbound only"]
    central = shapes["Diagram central service and phones panel"]
    assert (label.left or 0) + (label.width or 0) <= (central.left or 0)


def test_slide_crop_embeds_only_the_crop(ws: Workspace) -> None:
    out = _write(ws, _deck(screenshot="alerts-navy.png", caption="Alerts", crop=[0, 0, 96, 54]))
    pics = [s for s in Presentation(str(out)).slides[1].shapes if isinstance(s, Picture)]
    assert len(pics) == 1
    with Image.open(io.BytesIO(pics[0].image.blob)) as img:
        assert img.size == (96, 54)
    assert pics[0].crop_right == 0


def test_statement_layout_makes_the_statement_the_hero(ws: Workspace) -> None:
    out = _write(ws, _deck(layout="statement", statement="Alarms on motion get ignored."))
    shapes = {s.name: s for s in Presentation(str(out)).slides[1].shapes}

    def size(name: str) -> float:
        run = cast(Any, shapes[name]).text_frame.paragraphs[0].runs[0]
        return run.font.size.pt

    assert size("Statement") > size("Title") * 1.3


def test_slide_panels_render_side_by_side(ws: Workspace) -> None:
    panels = [
        {"heading": "You provide", "bullets": ["Cameras", "An account"]},
        {"heading": "You get", "bullets": ["A written summary"]},
    ]
    out = _write(ws, _deck(panels=panels))
    shapes = {s.name: s for s in Presentation(str(out)).slides[1].shapes}
    first, second = shapes["Panel 1"], shapes["Panel 2"]
    assert (first.left or 0) + (first.width or 0) < (second.left or 0)
    assert first.top == second.top
    text = pptx_text(out)
    assert "You provide" in text and "A written summary" in text
    assert check_pptx_fit(out) == []


def test_package_price_sits_under_the_list(ws: Workspace) -> None:
    from sitewatch.docs.checks import text_need

    out = _write(ws, _deck(block="packages"))
    shapes = {s.name: s for s in Presentation(str(out)).slides[1].shapes}
    text, price = shapes["Card 1 text"], shapes["Card 1 price"]
    panel = shapes["Card 1 panel"]
    tf = cast(Any, text).text_frame
    need = text_need(tf, (text.width or 0) / 12700) * 12700  # points to EMU
    gap = (price.top or 0) - (text.top or 0) - need
    assert 0 <= gap <= 914400 * 0.4, "the price follows the list"
    bottom_gap = (panel.top or 0) + (panel.height or 0) - (price.top or 0) - (price.height or 0)
    assert bottom_gap <= 914400 * 0.4, "the card ends under the price"


def test_short_body_is_balanced_vertically(ws: Workspace) -> None:
    out = _write(ws, _deck(bullets=["One short point", "Another short point"]))
    shapes = {s.name: s for s in Presentation(str(out)).slides[1].shapes}
    title, body = shapes["Title"], shapes["Body"]
    space_above = (body.top or 0) - (title.top or 0) - (title.height or 0)
    assert space_above > 914400 * 0.6, "a short list does not hug the title"
    assert (body.height or 0) < 914400 * 2, "the body frame is sized to its text"


# --- D5 polish ------------------------------------------------------------------------------


def test_fit_check_and_frame_sizing_count_the_bullet_indent(tmp_path: Path) -> None:
    """A bullet's text wraps in the width right of its indent (marL): a line that fits the
    frame only without the indent needs two lines."""
    from pptx.util import Emu, Pt

    from sitewatch.docs.metrics import text_width
    from sitewatch.docs.pptx_kit import bullet_indent, lines_height

    text = "Wardline console"
    size = 20.0
    width_in = text_width(text, size) / 0.90 / 72  # fits on one line without an indent
    out = _textbox_deck(tmp_path, [text], size, width_in, size * 1.35)
    assert check_pptx_fit(out) == []
    prs = Presentation(str(out))
    para = cast(Any, prs.slides[0].shapes[0]).text_frame.paragraphs[0]
    para._p.get_or_add_pPr().set("marL", str(bullet_indent(size) * 3))
    prs.save(str(out))
    assert check_pptx_fit(out), "the indent leaves too little width for one line"
    width = int(width_in * 914400)
    flat = lines_height([(text, size, 0)], width)
    indented = lines_height([(text, size, 0)], width, indent=bullet_indent(size) * 3)
    assert indented == pytest.approx(2 * flat, abs=int(Pt(0.5)))
    assert Emu(flat).pt == pytest.approx(size * 1.30, abs=0.2)


def test_text_metrics_do_not_pull_in_the_pdf_renderer() -> None:
    """metrics, fonts and the DOCX renderer share the font path without importing Playwright."""
    import subprocess
    import sys

    code = (
        "import sys; import sitewatch.docs.metrics, sitewatch.docs.fonts,"
        " sitewatch.docs.render_docx, sitewatch.docs.render_pptx;"
        " bad = [m for m in sys.modules"
        " if m.startswith(('playwright', 'sitewatch.docs.render_pdf'))];"
        " print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
