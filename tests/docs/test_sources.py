"""Source notes (Ruling D5-2): customers see neutral source titles, never repo paths or the
names of internal poc, demo or planning files. Each note keeps its repo path in the content
YAML, and the build checks that the path exists and that the title is clean."""

import re
import unicodedata
from pathlib import Path

import pytest
import yaml

from sitewatch.docs.checks import docx_text, pdf_text, pptx_text
from sitewatch.docs.model import BuildError, DocContent, Source, load_brand, load_content
from sitewatch.docs.pipeline import build
from sitewatch.docs.prepare import prepare
from sitewatch.docs.validate import INTERNAL_NAME, validate_sources
from tests.docs.conftest import REAL_BRAND, REPO, Workspace, tiny_content

CONTENT = REPO / "docs" / "wardline" / "content"
SCREENS = REPO / "docs" / "wardline" / "screens"
BANNED = re.compile(r"\bpoc\b|demo-|\.md\b|docs/superpowers", re.IGNORECASE)
# Since D5-2 notes name a Wardline document or configuration, so no prose or speaker note may
# send a customer to a repository, a repo or a "source file" (they have no access to either).
REPO_TALK = re.compile(r"\brepo(sitor(y|ies))?\b|\bsource files?\b", re.IGNORECASE)


def _strings(node: object, where: str = "") -> list[tuple[str, str]]:
    """Every customer-facing string in a content file: all prose and notes, not source paths."""
    if isinstance(node, str):
        return [(where, node)]
    if isinstance(node, dict):
        return [s for k, v in node.items() if k != "path" for s in _strings(v, f"{where}.{k}")]
    if isinstance(node, list):
        return [s for i, v in enumerate(node) for s in _strings(v, f"{where}[{i}]")]
    return []


def _doc(footnotes: dict[str, object]) -> DocContent:
    content = tiny_content(formats=["pdf"])
    content["sections"][0]["body"] = "Text.[^a]"
    content["footnotes"] = footnotes
    return DocContent.model_validate(content)


def test_banned_pattern_matches_what_the_ruling_names() -> None:
    for bad in ("x-poc-design", "demo-runbook", "README.md", "docs/superpowers/specs"):
        assert INTERNAL_NAME.search(bad), bad
    for ok in ("Wardline reference configuration", "Demo profile", "simulated cameras (demo)"):
        assert not INTERNAL_NAME.search(ok), ok


def test_repo_talk_pattern() -> None:
    for bad in ("the file in the Wardline repository", "our repo", "Repositories", "source file"):
        assert REPO_TALK.search(bad), bad
    for ok in ("reports", "repost", "Wardline reference configuration", "the source of"):
        assert not REPO_TALK.search(ok), ok


@pytest.mark.parametrize("path", sorted(CONTENT.glob("*.yaml")), ids=lambda p: p.stem)
def test_no_prose_or_note_points_customers_at_a_repository(path: Path) -> None:
    found = [
        f"{where}: {m.group(0)!r}"
        for where, text in _strings(yaml.safe_load(path.read_text(encoding="utf-8")))
        for m in REPO_TALK.finditer(text)
    ]
    assert not found, f"{path.name}: {found}"


def test_a_source_path_must_exist(tmp_path: Path) -> None:
    validate_sources(_doc({"a": {"title": "Wardline settings", "path": ".env.example"}}), REPO)
    with pytest.raises(BuildError, match="no-such-file.yml"):
        validate_sources(
            _doc({"a": {"title": "Wardline settings", "path": "no-such-file.yml"}}), REPO
        )


@pytest.mark.parametrize(
    "title", ["README.md, Setup", "docs/demo-runbook", "The poc design", "docs/superpowers"]
)
def test_a_source_title_may_not_name_an_internal_file(title: str) -> None:
    with pytest.raises(BuildError, match="internal"):
        validate_sources(_doc({"a": {"title": title, "path": "README.md"}}), REPO)


def test_a_source_needs_a_title_and_a_path() -> None:
    with pytest.raises(Exception):  # noqa: B017 - pydantic's ValidationError
        _doc({"a": "README.md, Setup"})


def test_rendered_note_is_the_title_not_the_path(ws: Workspace) -> None:
    doc = _doc({"a": {"title": "Wardline installation notes, setup", "path": "README.md"}})
    p = prepare(doc, load_brand(ws.brand), ws.screens)
    assert p.footnotes == ["Wardline installation notes, setup"]
    assert isinstance(doc.footnotes["a"], Source)


@pytest.mark.parametrize("path", sorted(CONTENT.glob("*.yaml")), ids=lambda p: p.stem)
def test_every_real_source_is_clean_and_exists(path: Path) -> None:
    doc = load_content(path)
    validate_sources(doc, REPO)
    for key, source in doc.footnotes.items():
        assert not BANNED.search(source.title), f"{path.name} {key}: {source.title}"
        assert (REPO / source.path).exists(), f"{path.name} {key}: {source.path}"


def test_no_spec_cites_itself() -> None:
    for path in CONTENT.glob("*.yaml"):
        for key, source in load_content(path).footnotes.items():
            assert "wardline-documents-design" not in source.path, f"{path.name} {key}"


@pytest.fixture(scope="module")
def outputs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("sources")
    problems = build(REAL_BRAND, CONTENT, SCREENS, out)
    assert problems == []
    return out


def _texts(out: Path) -> dict[str, str]:
    texts: dict[str, str] = {}
    for f in sorted(out.iterdir()):
        if f.suffix == ".pdf":
            texts[f.name] = pdf_text(f)
        elif f.suffix == ".pptx":
            texts[f.name] = pptx_text(f)  # slides and speaker notes
        elif f.suffix == ".docx":
            texts[f.name] = docx_text(f)
    # NFKC undoes Chromium's ligatures ("fi" in "configuration" is one glyph in the PDF)
    return {name: unicodedata.normalize("NFKC", text) for name, text in texts.items()}


def test_no_output_shows_internal_file_names(outputs: Path) -> None:
    texts = _texts(outputs)
    assert len(texts) == 8
    for name, text in texts.items():
        found = BANNED.findall(text)
        assert not found, f"{name}: {found}"
        talk = [m.group(0) for m in REPO_TALK.finditer(text)]
        assert not talk, f"{name}: {talk}"


def test_sources_still_print_numbered_notes(outputs: Path) -> None:
    texts = _texts(outputs)
    for name in ("catalogue-technical.pdf", "admin-install-guide.pdf"):
        assert "Sources" in texts[name] and "Wardline reference configuration" in texts[name]
    assert "1. Wardline" in texts["deck-technical.pptx"]
