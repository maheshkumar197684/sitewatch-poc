from pathlib import Path

import pytest

from sitewatch.docs.build import main
from sitewatch.docs.checks import docx_text, pdf_text, pptx_text
from tests.docs.conftest import Workspace, tiny_brand, tiny_content

ESCAPE = 'A & B <C> "D"'

pytestmark = pytest.mark.usefixtures("chromium")


def _outputs(ws: Workspace, stem: str = "fixture") -> tuple[Path, Path, Path]:
    return ws.out / f"{stem}.pdf", ws.out / f"{stem}.pptx", ws.out / f"{stem}.docx"


# --- smoke build ------------------------------------------------------------------------------


def test_smoke_build_writes_pdf_pptx_docx_and_fonts(ws: Workspace) -> None:
    ws.write_content(tiny_content())
    assert main(ws.argv()) == 0
    pdf, pptx, docx = _outputs(ws)
    assert pdf.read_bytes()[:5] == b"%PDF-"
    assert pptx.stat().st_size > 0
    assert docx.stat().st_size > 0
    fonts = ws.out / "fonts"
    assert (fonts / "IBMPlexSans-Regular.ttf").exists()
    assert (fonts / "IBMPlexSans-Bold.ttf").exists()
    assert (fonts / "OFL.txt").exists()
    assert "IBM Plex Sans" in (fonts / "README.txt").read_text(encoding="utf-8")
    assert "Live video (Coming soon)" in pdf_text(pdf)
    assert "Live video (Coming soon)" in pptx_text(pptx)
    assert "Live video (Coming soon)" in docx_text(docx)


def test_pptx_and_docx_name_ibm_plex_sans_without_theme_fonts(ws: Workspace) -> None:
    import zipfile

    ws.write_content(tiny_content(formats=["pptx", "docx"]))
    assert main(ws.argv()) == 0
    _, pptx, docx = _outputs(ws)
    with zipfile.ZipFile(docx) as z:
        styles = z.read("word/styles.xml").decode("utf-8")
    assert 'w:ascii="IBM Plex Sans"' in styles
    assert "asciiTheme" not in styles
    with zipfile.ZipFile(pptx) as z:
        slide = z.read("ppt/slides/slide2.xml").decode("utf-8")
    assert '<a:latin typeface="IBM Plex Sans"/>' in slide


# --- Review Focus 1: missing screenshot ------------------------------------------------------


def test_missing_screenshot_fails_naming_the_file(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    section = {"heading": "A", "body": "x", "screenshot": "gone-navy.png", "caption": "c"}
    ws.write_content(tiny_content(sections=[section]))
    assert main(ws.argv()) == 1
    assert "gone-navy.png" in capsys.readouterr().err
    assert not (ws.out / "fixture.pdf").exists()


def test_missing_slide_screenshot_fails_naming_the_file(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    slide = {"title": "A", "bullets": ["x"], "screenshot": "gone-slide.png", "caption": "c"}
    ws.write_content(tiny_content(slides=[slide]))
    assert main(ws.argv()) == 1
    assert "gone-slide.png" in capsys.readouterr().err


# --- Review Focus 2: coming_soon without its label, in the rendered output -------------------


def test_build_fails_when_coming_soon_feature_is_unlabeled(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    section = {"heading": "Video", "body": "Watch Live video from anywhere."}
    ws.write_content(tiny_content(sections=[section], slides=[], formats=["pdf"]))
    assert main(ws.argv()) == 1
    err = capsys.readouterr().err
    assert "Live video" in err and "fixture.pdf" in err


def test_unknown_feature_token_fails(ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    section = {"heading": "A", "body": "{{feature:teleport}}"}
    ws.write_content(tiny_content(sections=[section], slides=[], formats=["pdf"]))
    assert main(ws.argv()) == 1
    assert "teleport" in capsys.readouterr().err


# --- placeholders and DRAFT footer ------------------------------------------------------------


def test_unresolved_placeholders_listed_and_draft_stamped(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    ws.write_content(tiny_content())
    assert main(ws.argv()) == 0
    out = capsys.readouterr().out
    for placeholder in ("[Company legal name]", "[Website]", "[Email]", "[Phone]", "[Address]"):
        assert placeholder in out
    pdf, pptx, docx = _outputs(ws)
    assert "DRAFT" in pdf_text(pdf)
    assert "DRAFT" in pptx_text(pptx)
    assert "DRAFT" in docx_text(docx)


def test_no_draft_when_placeholders_filled(ws: Workspace) -> None:
    ws.write_brand(
        tiny_brand(
            legal_name="Wardline Inc.",
            website="example.com",
            email="hello@example.com",
            phone="555-0100",
            address="1 Main St",
        )
    )
    ws.write_content(tiny_content())
    assert main(ws.argv()) == 0
    pdf, pptx, docx = _outputs(ws)
    assert "DRAFT" not in pdf_text(pdf)
    assert "DRAFT" not in pptx_text(pptx)
    assert "DRAFT" not in docx_text(docx)


# --- Review Focus 5: escaping ----------------------------------------------------------------


def test_special_characters_survive_in_all_three_outputs(ws: Workspace) -> None:
    ws.write_brand(tiny_brand(legal_name=ESCAPE))
    ws.write_content(tiny_content())
    assert main(ws.argv()) == 0
    pdf, pptx, docx = _outputs(ws)
    assert ESCAPE in pdf_text(pdf)
    assert ESCAPE in pptx_text(pptx)
    assert ESCAPE in docx_text(docx)


# --- PDF fonts checked in the build ----------------------------------------------------------


def test_build_runs_font_check_on_each_pdf(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sitewatch.docs.build as build

    monkeypatch.setattr(build, "check_pdf_fonts", lambda path: [f"{path.name}: font Times"])
    ws.write_content(tiny_content(formats=["pdf"]))
    assert main(ws.argv()) == 1
    assert "font Times" in capsys.readouterr().err
