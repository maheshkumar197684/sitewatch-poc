from pathlib import Path

import pytest

from sitewatch.docs.checks import (
    check_page_count,
    check_pdf_fonts,
    check_pptx_fit,
    coming_soon_violations,
    unresolved_placeholders,
)
from sitewatch.docs.model import Brand, BuildError, DocContent, Slide, load_brand
from sitewatch.docs.render_pdf import render_pdf
from sitewatch.docs.render_pptx import write_pptx
from sitewatch.docs.validate import validate_screens
from tests.docs.conftest import REAL_BRAND, Workspace, tiny_brand, tiny_content


def _brand(**company: str) -> Brand:
    return Brand.model_validate(tiny_brand(**company))


# --- brand.yaml as shipped ----------------------------------------------------------------


def test_real_brand_flags_packages_and_placeholders() -> None:
    brand = load_brand(REAL_BRAND)
    status = {key: f.status for key, f in brand.features.items()}
    assert status == {
        "live_cameras": "available",
        "live_video": "coming_soon",
        "admin_setup": "coming_soon",
        "user_management": "coming_soon",
        "camera_discovery": "coming_soon",
        "alert_routing_editor": "coming_soon",
        "self_service_zones_rules": "coming_soon",
    }
    names = ["Wardline Alert", "Wardline Pro", "Wardline Guarded"]
    assert [p.name for p in brand.packages] == names
    assert brand.pricing_label == "Contact us for pricing"
    assert brand.coming_soon_label == "Coming soon"
    assert brand.colors.navy == "#0f2238"
    assert brand.colors.alert_red == "#c62828"
    assert unresolved_placeholders(brand) == [
        "[Company legal name]",
        "[Website]",
        "[Email]",
        "[Phone]",
        "[Address]",
    ]


# --- Review Focus 2: coming_soon mentioned without its label --------------------------------


def test_coming_soon_violation_found() -> None:
    problems = coming_soon_violations("Pro adds Live video for every site.", _brand())
    assert len(problems) == 1
    assert "Live video" in problems[0]


def test_coming_soon_alias_and_case_are_caught() -> None:
    problems = coming_soon_violations("Use find cameras to add more.", _brand())
    assert len(problems) == 1
    assert "Camera discovery" in problems[0]


def test_coming_soon_label_nearby_satisfies() -> None:
    brand = _brand()
    assert coming_soon_violations("Pro adds Live video (Coming soon).", brand) == []
    assert coming_soon_violations("Coming soon\nLive video at remote sites", brand) == []


def test_available_feature_needs_no_label() -> None:
    assert coming_soon_violations("Live cameras refresh every few seconds.", _brand()) == []


# --- Review Focus 3: PDF without embedded IBM Plex ----------------------------------------


@pytest.mark.usefixtures("chromium")
def test_pdf_font_check_flags_fallback_font(tmp_path: Path) -> None:
    out = tmp_path / "serif.pdf"
    render_pdf("<!doctype html><html><body style='font-family: serif'>Hello</body></html>", out)
    problems = check_pdf_fonts(out)
    assert problems
    assert any("not IBM Plex" in p for p in problems)


@pytest.mark.usefixtures("chromium")
def test_pdf_font_check_passes_embedded_plex(tmp_path: Path) -> None:
    from sitewatch.docs.render_pdf import font_face_css

    out = tmp_path / "plex.pdf"
    render_pdf(
        "<!doctype html><html><head><style>"
        + font_face_css()
        + "body{font-family:'IBM Plex Sans'}</style></head><body>Hello <b>bold</b></body></html>",
        out,
    )
    assert check_pdf_fonts(out) == []


@pytest.mark.usefixtures("chromium")
def test_page_count_check(tmp_path: Path) -> None:
    out = tmp_path / "one.pdf"
    render_pdf("<!doctype html><p>one page</p>", out)
    assert check_page_count(out, 1) == []
    assert check_page_count(out, 3) == []
    problems = check_page_count(out, 8)
    assert problems and "1 page" in problems[0] and "8" in problems[0]


# --- Review Focus 4: text overflowing a slide frame ----------------------------------------


def test_pptx_fit_flags_overflowing_frame(ws: Workspace) -> None:
    long = "Wardline Guarded adds operators watching around the clock " * 12
    doc = DocContent.model_validate(
        tiny_content(
            formats=["pptx"],
            slides=[Slide(title="Packages", bullets=[long] * 6).model_dump()],
        )
    )
    out = ws.root / "deck.pptx"
    write_pptx(doc, _brand(), ws.screens, out)
    problems = check_pptx_fit(out)
    assert problems
    assert "slide 2" in problems[0]


def test_pptx_fit_passes_short_text(ws: Workspace) -> None:
    doc = DocContent.model_validate(tiny_content(formats=["pptx"]))
    out = ws.root / "deck.pptx"
    write_pptx(doc, _brand(), ws.screens, out)
    assert check_pptx_fit(out) == []


# --- R4 carry rules on screenshots ----------------------------------------------------------


def test_noise_screenshot_needs_sample_data_caption(ws: Workspace) -> None:
    ws.screen("noise-navy.png")
    section = {"heading": "Noise", "body": "x", "screenshot": "noise-navy.png", "caption": "Noise"}
    doc = DocContent.model_validate(tiny_content(sections=[section], slides=[]))
    with pytest.raises(BuildError, match="noise-navy.png.*Sample data from test footage"):
        validate_screens(doc, _brand(), ws.screens)


def test_live_video_screenshot_only_in_guides(ws: Workspace) -> None:
    ws.screen("live-video-navy.png")
    section = {"heading": "Live", "body": "x", "screenshot": "live-video-navy.png", "caption": "c"}
    doc = DocContent.model_validate(tiny_content(kind="catalogue", sections=[section], slides=[]))
    with pytest.raises(BuildError, match="live-video-navy.png.*catalogue"):
        validate_screens(doc, _brand(), ws.screens)


def test_every_screenshot_needs_a_caption(ws: Workspace) -> None:
    section = {"heading": "A", "body": "x", "screenshot": "alerts-navy.png"}
    doc = DocContent.model_validate(tiny_content(sections=[section], slides=[]))
    with pytest.raises(BuildError, match="alerts-navy.png.*caption"):
        validate_screens(doc, _brand(), ws.screens)


def test_real_brand_carries_r4_screen_rules() -> None:
    rules = {r.pattern: r for r in load_brand(REAL_BRAND).screens}
    assert rules["noise-*.png"].caption_must_include == ["Sample data from test footage"]
    assert rules["live-video-*.png"].allowed_docs == ["user-guide"]
    assert rules["live-video-*.png"].caption_must_include == ["connecting"]
    assert rules["results-*.png"].caption_must_include == ["available after your pilot"]
    assert rules["next-phase-*.png"].caption_must_include == [
        "Next phase (design preview)",
        "Coming soon",
    ]


# --- fix round 1 ------------------------------------------------------------------------------


def test_coming_soon_label_counts_for_the_nearest_mention_only() -> None:
    brand = Brand.model_validate(
        {
            **tiny_brand(),
            "features": {
                "admin_setup": {"name": "Admin setup", "status": "coming_soon"},
                "user_management": {"name": "User management", "status": "coming_soon"},
            },
        }
    )
    problems = coming_soon_violations("Admin setup (Coming soon) and user management", brand)
    assert len(problems) == 1
    assert "User management" in problems[0]


def test_font_problems_flags_a_font_that_is_not_embedded() -> None:
    from pypdf.generic import DictionaryObject, NameObject

    from sitewatch.docs.checks import font_problems

    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/TrueType"),
            NameObject("/BaseFont"): NameObject("/ABCDEF+IBMPlexSans"),
            NameObject("/FontDescriptor"): DictionaryObject(
                {NameObject("/Type"): NameObject("/FontDescriptor")}
            ),
        }
    )
    assert font_problems("/F1", font) == ["font IBMPlexSans is not embedded"]


def test_pdf_font_check_looks_inside_form_xobjects(tmp_path: Path) -> None:
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject

    def n(v: str) -> NameObject:
        return NameObject(v)

    writer = PdfWriter()
    page = writer.add_blank_page(100, 100)
    helvetica = DictionaryObject(
        {n("/Type"): n("/Font"), n("/Subtype"): n("/Type1"), n("/BaseFont"): n("/Helvetica")}
    )
    form = StreamObject()
    form.set_data(b"BT /F1 12 Tf (x) Tj ET")
    form.update(
        {
            n("/Type"): n("/XObject"),
            n("/Subtype"): n("/Form"),
            n("/BBox"): ArrayObject([NumberObject(0), NumberObject(0)] + [NumberObject(100)] * 2),
            n("/Resources"): DictionaryObject(
                {n("/Font"): DictionaryObject({n("/F1"): helvetica})}
            ),
        }
    )
    ref = writer._add_object(form)  # pyright: ignore[reportPrivateUsage]
    page[n("/Resources")] = DictionaryObject({n("/XObject"): DictionaryObject({n("/Fm1"): ref})})
    out = tmp_path / "form.pdf"
    writer.write(out)
    problems = check_pdf_fonts(out)
    assert "form.pdf: font Helvetica is not IBM Plex" in problems


def test_placeholders_are_the_five_known_strings_only() -> None:
    from sitewatch.docs.checks import placeholders_in_text

    filled = {
        "website": "example.com",
        "email": "hello@example.com",
        "phone": "555-0100",
        "address": "1 Main St",
    }
    assert unresolved_placeholders(_brand(legal_name="Acme [US] Inc.", **filled)) == []
    assert unresolved_placeholders(_brand(**filled)) == ["[Company legal name]"]
    assert placeholders_in_text("Call [Phone] or see [US] rules") == ["[Phone]"]


def test_font_conversion_is_byte_identical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sitewatch.docs.fonts import write_fonts

    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    first = write_fonts(tmp_path / "a")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1000000000")
    second = write_fonts(tmp_path / "b")
    assert [p.name for p in first] == [p.name for p in second]
    for a, b in zip(first, second, strict=True):
        assert a.read_bytes() == b.read_bytes(), a.name
