from pathlib import Path

import pytest

from sitewatch.docs.build import main
from sitewatch.docs.checks import check_pdf_fonts, docx_text, pdf_text, pptx_text
from tests.docs.conftest import Workspace, tiny_brand, tiny_content

ESCAPE = 'A & B <C> "D"'


def check_pages(path: Path) -> int:
    from pypdf import PdfReader

    return len(PdfReader(path).pages)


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
    import sitewatch.docs.pipeline as pipeline

    monkeypatch.setattr(pipeline, "check_pdf_fonts", lambda path: [f"{path.name}: font Times"])
    ws.write_content(tiny_content(formats=["pdf"]))
    assert main(ws.argv()) == 1
    assert "font Times" in capsys.readouterr().err


# --- fix round 1 ------------------------------------------------------------------------------

FILLED = {
    "legal_name": "Wardline Inc.",
    "website": "example.com",
    "email": "hello@example.com",
    "phone": "555-0100",
    "address": "1 Main St",
}


def test_pdf_pages_are_numbered_in_plex(ws: Workspace) -> None:
    filler = "\n\n".join(f"Paragraph {i} about alerts on your existing cameras." for i in range(90))
    ws.write_content(tiny_content(formats=["pdf"], sections=[{"heading": "Long", "body": filler}]))
    assert main(ws.argv()) == 0
    pdf = ws.out / "fixture.pdf"
    pages = check_pages(pdf)
    assert pages >= 2
    text = pdf_text(pdf)
    assert f"1 of {pages}" in text
    assert f"{pages} of {pages}" in text
    assert check_pdf_fonts(pdf) == []


def test_footer_escapes_css_specials(ws: Workspace) -> None:
    tricky = 'A & B <C> "D" \\E'
    ws.write_brand(tiny_brand(**{**FILLED, "legal_name": tricky}))
    section = {"heading": "Plain", "body": "No tokens here."}
    ws.write_content(tiny_content(formats=["pdf"], sections=[section]))
    assert main(ws.argv()) == 0
    assert tricky in pdf_text(ws.out / "fixture.pdf")


def test_placeholder_typed_into_content_is_listed_and_stamps_draft(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    ws.write_brand(tiny_brand(**FILLED))
    section = {"heading": "Call us", "body": "Call [Phone] any time."}
    ws.write_content(tiny_content(formats=["pdf"], sections=[section]))
    assert main(ws.argv()) == 0
    assert "[Phone]" in capsys.readouterr().out
    assert "DRAFT" in pdf_text(ws.out / "fixture.pdf")


def test_other_brackets_are_not_placeholders(ws: Workspace) -> None:
    ws.write_brand(tiny_brand(**{**FILLED, "legal_name": "Acme [US] Inc."}))
    ws.write_content(tiny_content(formats=["pdf"]))
    assert main(ws.argv()) == 0
    assert "DRAFT" not in pdf_text(ws.out / "fixture.pdf")


def test_stale_outputs_of_the_built_documents_are_cleared(ws: Workspace) -> None:
    ws.out.mkdir(parents=True)
    stale = ("fixture.pdf", "fixture.pptx", "fixture.pdf.failed", "fixture.pptx.failed")
    for name in stale:
        (ws.out / name).write_text("x", encoding="utf-8")
    ws.write_content(tiny_content(formats=["docx"]))
    assert main(ws.argv()) == 0
    left = sorted(p.name for p in ws.out.iterdir() if p.is_file())
    assert left == ["fixture.docx"]


def test_unrelated_files_in_out_survive_a_build(ws: Workspace) -> None:
    ws.out.mkdir(parents=True)
    foreign = ("x.pdf", "report.pptx", "letter.docx", "x.pdf.failed", "notes.failed", "keep.txt",
               "fixture.txt", "fixture-old.pdf")  # fmt: skip
    for name in foreign:
        (ws.out / name).write_text("mine", encoding="utf-8")
    ws.write_content(tiny_content(formats=["pdf"]))
    assert main(ws.argv()) == 0
    for name in foreign:
        assert (ws.out / name).read_text(encoding="utf-8") == "mine", name
    assert (ws.out / "fixture.pdf").read_bytes()[:5] == b"%PDF-"


def test_build_that_stops_on_content_errors_deletes_nothing_foreign(ws: Workspace) -> None:
    ws.out.mkdir(parents=True)
    (ws.out / "x.pdf").write_text("mine", encoding="utf-8")
    section = {"heading": "A", "body": "{{feature:teleport}}"}
    ws.write_content(tiny_content(sections=[section], slides=[], formats=["pdf"]))
    assert main(ws.argv()) != 0
    assert (ws.out / "x.pdf").read_text(encoding="utf-8") == "mine"


def test_output_failing_its_checks_is_renamed_failed(ws: Workspace) -> None:
    section = {"heading": "Video", "body": "Watch Live video from anywhere."}
    ws.write_content(tiny_content(sections=[section], slides=[], formats=["pdf"]))
    assert main(ws.argv()) == 1
    assert not (ws.out / "fixture.pdf").exists()
    assert (ws.out / "fixture.pdf.failed").exists()


def test_missing_dev_dependencies_explained(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    keep = {"sitewatch.docs", "sitewatch.docs.build", "sitewatch.docs.model"}
    for name in list(sys.modules):
        if name.startswith("sitewatch.docs.") and name not in keep:
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "pptx", None)
    ws.write_content(tiny_content())
    assert main(ws.argv()) == 1
    assert "install the dev dependencies (uv sync)" in capsys.readouterr().err
