"""The two guides (D4): the user guide and the admin and installation guide, PDF and DOCX.

Builds the real content files against the real brand.yaml and screenshots. Checks the topics
the plan asks for, that every step names a real console label or command, the writing and
privacy rules, and that the DOCX is a twin of the PDF (Word heading styles, same headings, same
screenshots). Renderer features the guides need (heading levels, numbered steps, notes, code,
DOCX tables and pre-cropped pictures, contents with page numbers) are unit-tested on fixtures.
"""

import io
import re
import shutil
import unicodedata
import zipfile
from pathlib import Path

import pytest
import yaml
from docx import Document
from PIL import Image
from pypdf import PdfReader

from sitewatch.docs.checks import docx_text, pdf_text
from sitewatch.docs.model import Brand, BuildError, DocContent, load_brand, load_content
from sitewatch.docs.prepare import Figure, Prepared, PSection, prepare
from sitewatch.docs.render_pdf import build_html, contents_groups, outline_pages
from sitewatch.docs.text import Bullets, Code, Note, Para, Runs, Steps
from tests.docs.conftest import REAL_BRAND, REPO, Workspace, tiny_content
from tests.docs.test_catalogues import HYPE, LIFECYCLE, PERFORMANCE

CONTENT = REPO / "docs" / "wardline" / "content"
SCREENS = REPO / "docs" / "wardline" / "screens"
USER = CONTENT / "user-guide.yaml"
ADMIN = CONTENT / "admin-install-guide.yaml"
CONSOLE = REPO / "src" / "sitewatch" / "console"
NUMBER = re.compile(r"\d")
CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b(?!\s?(?:AM|PM))")


@pytest.fixture(scope="module")
def brand() -> Brand:
    return load_brand(REAL_BRAND)


@pytest.fixture(scope="module")
def guides(brand: Brand) -> dict[str, Prepared]:
    return {
        "user": prepare(load_content(USER), brand, SCREENS),
        "admin": prepare(load_content(ADMIN), brand, SCREENS),
    }


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory, chromium: None) -> tuple[list[str], Path]:
    """Both guides built by the real pipeline into a temporary dist/ (other documents excluded)."""
    from sitewatch.docs.pipeline import build

    root = tmp_path_factory.mktemp("guides")
    content = root / "content"
    content.mkdir()
    for src in (USER, ADMIN):
        shutil.copy(src, content / src.name)
    out = root / "dist"
    return build(REAL_BRAND, content, SCREENS, out), out


# --- helpers ----------------------------------------------------------------------------------


def _units(s: PSection) -> list[tuple[str, Runs]]:
    """Every prose unit of a section: heading, paragraph, bullet, step, note, table cell."""
    from sitewatch.docs.text import Run

    units: list[tuple[str, Runs]] = [("heading", (Run(s.heading),))]
    for b in s.blocks:
        if isinstance(b, Para):
            units.append(("paragraph", b.runs))
        elif isinstance(b, (Bullets, Steps)):
            units += [(b.kind, item) for item in b.items]
        elif isinstance(b, Note):
            units.append(("note", b.runs))
    if s.table is not None:
        units += [("table row", tuple(r for cell in row for r in cell)) for row in s.table.rows]
        units += [("table head", tuple(r for c in s.table.columns for r in c))]
    for f in s.all_figures:
        units.append(("caption", (Run(f.caption),)))
    return units


def _prose(runs: Runs) -> str:
    return "".join(r.text for r in runs if not r.code and not r.sup)


def _all_prose(p: Prepared) -> str:
    return "\n".join(_prose(runs) for s in p.sections for _, runs in _units(s))


def _all_text(p: Prepared) -> str:
    """Everything, code included."""
    parts: list[str] = [p.title, p.subtitle]
    for s in p.sections:
        parts += ["".join(r.text for r in runs) for _, runs in _units(s)]
        parts += [b.text for b in s.blocks if isinstance(b, Code)]
    return "\n".join(parts)


def _headings(p: Prepared) -> list[str]:
    return [s.heading.casefold() for s in p.sections]


def _code(p: Prepared) -> str:
    out: list[str] = []
    for s in p.sections:
        out += [b.text for b in s.blocks if isinstance(b, Code)]
        out += [r.text for _, runs in _units(s) for r in runs if r.code]
    return "\n".join(out)


def _ui_text() -> str:
    """The console's visible strings: templates without tags, plus the JavaScript sources."""
    parts: list[str] = []
    for path in sorted((CONSOLE / "templates").glob("*.html")):
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"\{#.*?#\}|\{%.*?%\}", " ", text, flags=re.S)
        parts.append(re.sub(r"<[^>]+>", "", text))
    for path in sorted((CONSOLE / "static" / "js").rglob("*.js")):
        parts.append(path.read_text(encoding="utf-8"))
    parts.append((CONSOLE / "operator_api.py").read_text(encoding="utf-8"))  # false-alarm reasons
    # The look switch reads "Look: " (base.html) plus the current look's name (common.js).
    common = (CONSOLE / "static" / "js" / "common.js").read_text(encoding="utf-8")
    names = re.search(r"LOOK_NAMES = \{([^}]*)\}", common)
    assert names is not None
    parts += [f"Look: {n}" for n in re.findall(r'"([A-Z][^"]+)"', names.group(1))]
    return re.sub(r"\s+", " ", " ".join(parts))


def _docx_headings(path: Path) -> list[tuple[int, str]]:
    doc = Document(str(path))
    out: list[tuple[int, str]] = []
    for para in doc.paragraphs:
        name = para.style.name if para.style is not None else ""
        m = re.fullmatch(r"Heading (\d)", name)
        if m:
            out.append((int(m.group(1)), para.text))
    return out


def _docx_images(path: Path) -> list[tuple[int, int]]:
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.startswith("word/media/")]
        return [Image.open(io.BytesIO(z.read(n))).size for n in names]


def _pdf_image_count(path: Path) -> int:
    return sum(len(page.images) for page in PdfReader(str(path)).pages)


def _expected_headings(p: Prepared) -> list[tuple[int, str]]:
    return [(s.level, s.heading) for s in p.sections] + ([(1, "Sources")] if p.footnotes else [])


# --- the two documents ------------------------------------------------------------------------


def test_guides_are_pdf_and_docx_with_contents(guides: dict[str, Prepared]) -> None:
    user, admin = guides["user"].doc, guides["admin"].doc
    assert (user.id, user.kind, user.edition) == ("user-guide", "guide", "business")
    assert (admin.id, admin.kind, admin.edition) == ("admin-install-guide", "guide", "technical")
    for doc in (user, admin):
        assert sorted(doc.formats) == ["docx", "pdf"]
        assert doc.contents
        assert doc.sections[0].level == 1
        assert {s.level for s in doc.sections} >= {1, 2}


@pytest.mark.parametrize(
    "topic",
    [
        "sign in", "look", "queue", "acknowledge", "escalate", "false alarm", "phone",
        "live cameras", "audit", "coming soon", "troubleshoot",
    ],
)  # fmt: skip
def test_user_guide_covers(guides: dict[str, Prepared], topic: str) -> None:
    assert any(topic in h for h in _headings(guides["user"])), topic


@pytest.mark.parametrize(
    "topic",
    [
        "requirements", "install", "camera", "network", "settings", "site", "rule", "update",
        "backup", "troubleshoot", "phone",
    ],
)  # fmt: skip
def test_admin_guide_covers(guides: dict[str, Prepared], topic: str) -> None:
    assert any(topic in h for h in _headings(guides["admin"])), topic


ADMIN_TESTED_ROW = (
    "Laptop-class x86 box (tested: Intel Core i7-8550U, 4 cores, 16 GB RAM) Up to 4 sub-streams,"
    " detected on the processor The configuration we test on"
)


def test_admin_guide_site_box_hardware(guides: dict[str, Prepared]) -> None:
    """Owner decision 2026-12-24: the Intel mini PC is the recommended (untested) site box."""
    s = next(x for x in guides["admin"].sections if x.heading == "Site box hardware and software")
    assert s.table is not None
    rows = [
        " ".join(" ".join("".join(r.text for r in c if not r.sup) for c in row).split())
        for row in s.table.rows
    ]
    assert rows[0] == ADMIN_TESTED_ROW  # the only tested hardware, unchanged
    assert not any("Raspberry Pi, 4 GB" in r for r in rows)
    mini = next(r for r in rows if "mini PC" in r)
    assert mini.startswith("Intel N100 or N150 mini PC, 16 GB RAM, SSD of 512 GB or more")
    assert "Recommended hardware, not yet tested" in mini
    pi5 = next(r for r in rows if "Pi 5" in r)
    assert "AI HAT+" in pi5 and "Guidance only, not yet tested" in pi5
    body = " ".join(_prose(b.runs) for b in s.blocks if isinstance(b, Para))
    body = " ".join(body.split())
    assert "Linux with Docker Engine and the compose plugin" in body
    assert "Windows 11 with Docker Desktop" in body
    assert "Raspberry Pi 5 with Docker Engine" not in body
    prepare_host = _all_prose(guides["admin"])
    assert "compose plugin on Linux or a Raspberry Pi 5" not in " ".join(prepare_host.split())


def test_admin_guide_states_the_network_and_live_video_rulings(guides: dict[str, Prepared]) -> None:
    text = re.sub(r"\s+", " ", _all_text(guides["admin"]))
    # Ruling D2-4 / D4-1: outbound only; HTTPS on separate hosts, set up with Wardline support.
    assert "The site box only makes outbound connections." in text
    assert "outbound HTTPS" not in text
    assert re.search(r"separate hosts?[^.]*HTTPS|HTTPS[^.]*separate hosts?", text)
    assert "Wardline support" in text
    # Ruling D4-2: Tailscale for remote live video sits under Live video (Coming soon);
    # phone push over Tailscale is documented as available.
    assert "Live video (Coming soon)" in text
    assert "RTSP" in text and "Tailscale" in text and "push-test" in text
    for name in (".env", "config/sites/", "config/rules/templates/"):
        assert name in text, name


def test_user_guide_explains_coming_soon_and_the_look_switch(guides: dict[str, Prepared]) -> None:
    p = guides["user"]
    text = _all_text(p)
    assert "Look: Navy frame" in text and "Control room" in text
    assert "Live video (Coming soon)" in text
    for key, feature in p.brand.features.items():
        if feature.status == "coming_soon":
            assert f"{feature.name} (Coming soon)" in text, key


# --- steps match the real console and commands ------------------------------------------------


def test_every_bold_label_in_user_steps_is_on_screen(guides: dict[str, Prepared]) -> None:
    ui = _ui_text()
    labels = {
        r.text.strip().rstrip(".")
        for s in guides["user"].sections
        for b in s.blocks
        if isinstance(b, Steps)
        for item in b.items
        for r in item
        if r.bold
    }
    assert len(labels) >= 12
    assert sorted(label for label in labels if label not in ui) == []


def test_user_steps_name_the_action_buttons(guides: dict[str, Prepared]) -> None:
    steps = " ".join(
        r.text
        for s in guides["user"].sections
        for b in s.blocks
        if isinstance(b, Steps)
        for item in b.items
        for r in item
        if r.bold
    )
    for label in ("Acknowledge", "Escalate", "False alarm", "Confirm", "Sign in", "Sign out"):
        assert label in steps, label


def test_commands_exist(guides: dict[str, Prepared]) -> None:
    code = _code(guides["admin"])
    cli = (REPO / "src" / "sitewatch" / "cli.py").read_text(encoding="utf-8")
    sim = (REPO / "src" / "sitewatch" / "sim" / "cli.py").read_text(encoding="utf-8")
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    services = set(compose["services"])
    profiles = {p for svc in compose["services"].values() for p in svc.get("profiles", [])}
    subs = re.findall(r"\bsitewatch ([a-z][a-z-]+)", code)
    assert {"hash-password", "new-site-key", "check-rtsp", "push-test"} <= set(subs)
    for sub in subs:
        assert f'"{sub}"' in cli, sub
    for sub in re.findall(r"\bsitewatch-sim ([a-z][a-z-]+)", code):
        assert f'"{sub}"' in sim, sub
    for line in re.findall(r"docker compose[^\n`]*", code):
        for prof in re.findall(r"--profile (\S+)", line):
            assert prof in profiles, prof
    for verb, names in re.findall(
        r"docker compose (?:--profile \S+ )*(restart|logs -f|logs) ([\w -]+)", code
    ):
        for name in names.split():
            assert name in services, f"{verb} {name}"
    for path in re.findall(
        r"(?<![\w<])((?:config|docs)/[\w./-]+\.(?:ya?ml|md))", code + _all_text(guides["admin"])
    ):
        # sites.yaml is git-ignored: made from sites.example.yaml by `sitewatch new-site-key`.
        made = (
            path == "config/console/sites.yaml"
            and (REPO / path).with_name("sites.example.yaml").exists()
        )
        assert made or (REPO / path).exists(), path


def test_setting_names_exist(guides: dict[str, Prepared]) -> None:
    known = (REPO / ".env.example").read_text(encoding="utf-8") + (
        REPO / "docker-compose.yml"
    ).read_text(encoding="utf-8")
    names = set(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+_?\b", _all_text(guides["admin"])))
    assert {"SITEWATCH_DATA_DIR", "SITE_API_KEYS", "FRIGATE_PROFILE", "NTFY_BIND"} <= names
    missing = sorted(n for n in names if n.rstrip("_") not in known)
    assert missing == []


# --- writing, numbers, time and privacy rules -------------------------------------------------


@pytest.mark.parametrize("which", ["user", "admin"])
def test_writing_rules(guides: dict[str, Prepared], which: str) -> None:
    prose = _all_prose(guides[which])
    assert "!" not in prose
    assert "?" not in prose
    assert [w for w in HYPE if w in prose.casefold()] == []
    for line in prose.splitlines():
        assert line.count("—") <= 1, f"em-dash chain: {line[:80]}"


@pytest.mark.parametrize("which", ["user", "admin"])
def test_no_performance_figures(guides: dict[str, Prepared], which: str) -> None:
    assert PERFORMANCE.findall(_all_text(guides[which])) == []


@pytest.mark.parametrize("which", ["user", "admin"])
def test_times_are_12_hour_in_prose(guides: dict[str, Prepared], which: str) -> None:
    assert CLOCK.findall(_all_prose(guides[which])) == []


def test_every_number_in_admin_prose_has_a_footnote(guides: dict[str, Prepared]) -> None:
    p = guides["admin"]
    missing = [
        f"{s.heading} / {kind}: {_prose(runs)[:80]}"
        for s in p.sections
        for kind, runs in _units(s)
        if kind != "caption" and NUMBER.search(_prose(runs)) and not any(r.sup for r in runs)
    ]
    assert missing == []
    for key, source in p.doc.footnotes.items():  # Ruling D5-2: the path stays in the YAML
        assert (REPO / source.path).exists(), f"{key}: {source.path}"


@pytest.mark.parametrize("which", ["user", "admin"])
def test_no_secrets_or_real_addresses(guides: dict[str, Prepared], which: str) -> None:
    text = _all_text(guides[which])
    for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
        assert ip in ("127.0.0.1", "0.0.0.0"), ip
    for url in re.findall(r"rtsp://[^\s,;]+", text):  # a bare "rtsp://" is not a URL
        assert "<" in url, url  # placeholders only
    assert "$argon2" not in text
    assert "change-me" not in text
    env = REPO / ".env"
    if env.exists():  # the local secrets file: no value from it may appear in a document
        example = (REPO / ".env.example").read_text(encoding="utf-8")
        leaks: list[str] = []  # setting names only: an assertion must never print a secret
        for line in env.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            value = value.strip().strip("'\"")
            if name.startswith("#") or len(value) < 12 or value in example:
                continue  # comments, short values and the documented defaults
            if value in text:
                leaks.append(name.strip())
        assert leaks == [], f"values from .env appear in {which}"


def test_screenshots_follow_r4_and_show_both_looks(guides: dict[str, Prepared]) -> None:
    user = [f for s in guides["user"].sections for f in s.all_figures]
    admin = [f for s in guides["admin"].sections for f in s.all_figures]
    assert any(f.path.name.endswith("-navy.png") for f in user)
    assert any(f.path.name.endswith("-control-room.png") for f in user)
    video = [f for f in user if f.path.name.startswith("live-video")]
    assert video and all("connecting" in f.caption.casefold() for f in video)
    assert not any(f.path.name.startswith("live-video") for f in admin)
    for f in user + admin:
        if f.path.name.startswith(("alerts-", "noise-")):
            assert "test footage" in f.caption, f.caption


@pytest.mark.parametrize("which", ["user", "admin"])
def test_screenshots_are_cropped_and_readable(guides: dict[str, Prepared], which: str) -> None:
    for s in guides[which].sections:
        for f in s.all_figures:
            assert f.crop is not None, f"{s.heading}: crop {f.path.name} to what the text describes"
            assert f.crop[2] / f.display_width_in() <= 141, f"{s.heading}: {f.path.name} too small"


# --- renderer features (fixtures) -------------------------------------------------------------


def _guide(**section: object) -> dict[str, object]:
    base = {"heading": "Chapter", "body": "Text."}
    base.update(section)
    return tiny_content(formats=["pdf", "docx"], sections=[base])


def test_tables_and_crops_render_in_docx_but_diagrams_stay_pdf_only(ws: Workspace) -> None:
    ok = _guide(
        table={"columns": ["Symptom", "Fix"], "rows": [["Offline", "Restart"]]},
        screenshot="alerts-navy.png",
        caption="Alerts",
        crop=[10, 10, 80, 40],
    )
    load_content(ws.write_content(ok))
    with pytest.raises(BuildError, match="PDF only"):
        load_content(ws.write_content(_guide(diagram="architecture")))


def test_body_markup_parses_steps_notes_and_code(ws: Workspace) -> None:
    body = (
        "1. Click **Acknowledge**.\n"
        "2. Run `uv run sitewatch push-test`\n"
        "   from the repository folder.\n\n"
        "> **What you'll see.** The queue.\n\n"
        "```\ndocker compose ps\nuv run sitewatch hash-password\n```\n\n"
        "- a bullet"
    )
    doc = DocContent.model_validate(_guide(body=body))
    blocks = prepare(doc, load_brand(ws.brand), ws.screens).sections[0].blocks
    assert [b.kind for b in blocks] == ["steps", "note", "code", "bullets"]
    steps = blocks[0]
    assert isinstance(steps, Steps) and len(steps.items) == 2
    assert [r.text for r in steps.items[0] if r.bold] == ["Acknowledge"]
    assert any(r.code and r.text == "uv run sitewatch push-test" for r in steps.items[1])
    assert "from the repository folder." in "".join(r.text for r in steps.items[1])
    code = blocks[2]
    assert (
        isinstance(code, Code) and code.text == "docker compose ps\nuv run sitewatch hash-password"
    )


def test_steps_after_a_code_block_continue_the_numbering(ws: Workspace) -> None:
    from sitewatch.docs.render_docx import write_docx

    body = "1. Build:\n\n```\nmake\n```\n\n1. Check.\n2. Open.\n\nText.\n\n1. New list."
    doc = DocContent.model_validate(_guide(body=body))
    blocks = prepare(doc, load_brand(ws.brand), ws.screens).sections[0].blocks
    steps = [b for b in blocks if isinstance(b, Steps)]
    assert [s.start for s in steps] == [1, 2, 1]  # a paragraph ends the procedure
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert '<ol class="steps" start="2">' in html
    out = ws.out / "continue.docx"
    write_docx(doc, load_brand(ws.brand), ws.screens, out)
    numbering = Document(str(out)).part.numbering_part.element.xml
    assert re.findall(r'w:startOverride w:val="(\d+)"', numbering)[-3:] == ["1", "2", "1"]


def test_code_is_not_token_resolved(ws: Workspace) -> None:
    body = "Run `docker inspect -f '{{.RestartCount}}' x`.\n\n```\necho {{product}}\n```"
    doc = DocContent.model_validate(_guide(body=body))
    blocks = prepare(doc, load_brand(ws.brand), ws.screens).sections[0].blocks
    assert "{{.RestartCount}}" in "".join(r.text for r in blocks[0].runs)  # type: ignore[union-attr]
    assert blocks[1].text == "echo {{product}}"  # type: ignore[union-attr]


def test_html_renders_levels_steps_notes_code_and_table(ws: Workspace) -> None:
    doc = DocContent.model_validate(
        tiny_content(
            formats=["pdf", "docx"],
            contents=True,
            sections=[
                {"heading": "Top", "body": "1. Click **Sign in**.\n\n> Note text\n\n```\nls\n```"},
                {"heading": "Sub", "level": 2, "body": "Run `x`.",
                 "table": {"columns": ["A", "B"], "rows": [["1", "2"]]}},
                {"heading": "Deeper", "level": 3, "body": "Text."},
            ],
        )
    )  # fmt: skip
    html = build_html(prepare(doc, load_brand(ws.brand), ws.screens))
    assert '<ol class="steps">' in html and '<div class="note">' in html
    assert "<pre><code>ls</code></pre>" in html and "<code>x</code>" in html
    assert re.search(r"<h2[^>]*>Top</h2>", html) and re.search(r"<h3[^>]*>Sub</h3>", html)
    assert re.search(r"<h4[^>]*>Deeper</h4>", html) and "<table" in html
    assert 'class="contents"' in html


def _write_fixture_docx(ws: Workspace, sections: list[dict[str, object]]) -> Path:
    from sitewatch.docs.render_docx import write_docx

    doc = DocContent.model_validate(
        tiny_content(formats=["docx"], contents=True, sections=sections)
    )
    out = ws.out / "fixture.docx"
    write_docx(doc, load_brand(ws.brand), ws.screens, out)
    return out


def test_docx_uses_heading_styles_by_level(ws: Workspace) -> None:
    out = _write_fixture_docx(
        ws,
        [
            {"heading": "One", "body": "x"},
            {"heading": "Two", "level": 2, "body": "x"},
            {"heading": "Three", "level": 3, "body": "x"},
        ],
    )
    assert _docx_headings(out) == [(1, "One"), (2, "Two"), (3, "Three")]
    doc = Document(str(out))
    title = [p for p in doc.paragraphs if p.style is not None and p.style.name == "Title"]
    assert [p.text for p in title] == ["Fixture guide"]


def test_docx_steps_restart_numbering_and_code_is_mono(ws: Workspace) -> None:
    out = _write_fixture_docx(
        ws,
        [
            {"heading": "A", "body": "1. One\n2. Two"},
            {"heading": "B", "body": "1. Again\n\nRun `uv run x`.\n\n```\nls -l\n```\n\n> A note"},
        ],
    )
    doc = Document(str(out))
    steps = [p for p in doc.paragraphs if p.style is not None and p.style.name == "List Number"]
    assert [p.text for p in steps] == ["One", "Two", "Again"]
    num_ids = [p._p.pPr.numPr.numId.val for p in steps]  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
    assert num_ids[0] == num_ids[1] != num_ids[2]
    numbering = doc.part.numbering_part.element.xml
    assert numbering.count("w:startOverride") >= 2
    mono = [r for p in doc.paragraphs for r in p.runs if r.font.name == "IBM Plex Mono"]
    assert {r.text for r in mono} >= {"uv run x", "ls -l"}
    notes = [p for p in doc.paragraphs if p.style is not None and p.style.name == "Note"]
    assert [p.text for p in notes] == ["A note"]


def test_docx_tables_and_precropped_pictures(ws: Workspace) -> None:
    out = _write_fixture_docx(
        ws,
        [
            {
                "heading": "Fix",
                "body": "x",
                "table": {"columns": ["Symptom", "Fix"], "rows": [["**Offline**", "Run `ps`"]]},
                "screenshot": "alerts-navy.png",
                "caption": "Alerts",
                "crop": [10, 20, 90, 40],
                "figures": [{"screenshot": "alerts-navy.png", "caption": "Again"}],
            }
        ],
    )
    doc = Document(str(out))
    assert len(doc.tables) == 1
    cells = [[c.text for c in row.cells] for row in doc.tables[0].rows]
    assert cells == [["Symptom", "Fix"], ["Offline", "Run ps"]]
    assert sorted(_docx_images(out)) == [(90, 40), (192, 108)]  # the crop is pre-cropped
    assert "Alerts" in docx_text(out) and "Again" in docx_text(out)


def test_docx_has_a_toc_field_that_updates_on_open(ws: Workspace) -> None:
    out = _write_fixture_docx(
        ws, [{"heading": "One", "body": "x"}, {"heading": "Two", "body": "y"}]
    )
    with zipfile.ZipFile(out) as z:
        body = z.read("word/document.xml").decode("utf-8")
        settings = z.read("word/settings.xml").decode("utf-8")
    assert 'TOC \\o "1-2" \\h \\z \\u' in body
    assert "w:updateFields" in settings


def test_extra_figures_are_validated(ws: Workspace) -> None:
    doc = _guide(figures=[{"screenshot": "gone-navy.png", "caption": "Gone"}])
    with pytest.raises(BuildError, match="gone-navy.png"):
        prepare(load_content(ws.write_content(doc)), load_brand(ws.brand), ws.screens)


def test_figure_display_width_rule(tmp_path: Path) -> None:
    Image.new("RGB", (1920, 1080)).save(tmp_path / "s.png")
    full = Figure(tmp_path / "s.png", "c")
    assert full.display_width_in() == pytest.approx(3.8 * 1920 / 1080)  # height cap
    narrow = Figure(tmp_path / "s.png", "c", (0, 0, 400, 300), (1920, 1080))
    assert narrow.display_width_in() == pytest.approx(400 / 125)  # 125 px per inch
    tall = Figure(tmp_path / "s.png", "c", (0, 0, 600, 1000), (1920, 1080))
    assert tall.display_width_in() == pytest.approx(3.8 * 0.6)  # height cap
    png = Image.open(io.BytesIO(narrow.png_bytes()))
    assert png.size == (400, 300)


def test_pdf_contents_show_page_numbers(ws: Workspace, chromium: None) -> None:
    from sitewatch.docs.render_pdf import write_pdf

    doc = DocContent.model_validate(
        tiny_content(
            formats=["pdf"],
            contents=True,
            sections=[
                {"heading": "First chapter", "body": "Text."},
                {"heading": "Second chapter", "body": "Text.", "new_page": True},
                {"heading": "A subsection", "level": 2, "body": "Text."},
            ],
        )
    )
    out = ws.out / "fixture.pdf"
    write_pdf(doc, load_brand(ws.brand), ws.screens, out)
    pages = outline_pages(out)
    found = {title: page for title, page in pages}
    assert found["Second chapter"] == found["A subsection"] > found["First chapter"]
    first = PdfReader(str(out)).pages[0].extract_text()
    line = next(x for x in first.splitlines() if "Second chapter" in x)
    assert line.rstrip().endswith(str(found["Second chapter"]))


# --- the real build ---------------------------------------------------------------------------


def test_guides_build_clean(built: tuple[list[str], Path]) -> None:
    problems, out = built
    assert problems == []
    for stem in ("user-guide", "admin-install-guide"):
        assert (out / f"{stem}.pdf").is_file() and (out / f"{stem}.docx").is_file()


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


@pytest.mark.parametrize(
    ("which", "stem"), [("user", "user-guide"), ("admin", "admin-install-guide")]
)
def test_docx_is_a_twin_of_the_pdf(
    built: tuple[list[str], Path], guides: dict[str, Prepared], which: str, stem: str
) -> None:
    _, out = built
    pdf, docx = out / f"{stem}.pdf", out / f"{stem}.docx"
    expected = _expected_headings(guides[which])
    assert _docx_headings(docx) == expected
    skip = {_squash(guides[which].title), "Contents"}  # the cover title wraps, so ignore spaces
    outline = [t for t, _ in outline_pages(pdf) if _squash(t) not in skip]
    assert outline == [h for _, h in expected]
    figures = [f for s in guides[which].sections for f in s.all_figures]
    assert sorted(_docx_images(docx)) == sorted((f.crop[2], f.crop[3]) for f in figures if f.crop)
    assert _pdf_image_count(pdf) == len(figures)


def _contents_entries(p: Prepared) -> list[str]:
    """The titles the contents page lists: headings of level 1 and 2, then Sources."""
    return [s.heading for s in p.sections if s.level <= 2] + (["Sources"] if p.footnotes else [])


def _contents_problems(pdf: Path, titles: list[str]) -> list[str]:
    """Each of ``titles`` must be on the contents pages (up to the page where the first
    section starts, since the contents may end part way down it) with the page its bookmark
    points to."""
    reader = PdfReader(str(pdf))
    outline = outline_pages(pdf)[1:]  # the first bookmark is the cover title
    pages = dict(reversed(outline))
    first = next(page for title, page in outline if title != "Contents")
    contents = " ".join(page.extract_text() or "" for page in reader.pages[:first])
    # NFKC undoes the ligatures Chromium sets (the "fi" in "filtered" is one glyph)
    contents = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", contents))
    problems: list[str] = []
    for title in titles:
        title = " ".join(title.split())
        if title not in pages:
            problems.append(f"{title!r} has no bookmark")
        elif not re.search(re.escape(title) + r"[ .]*" + str(pages[title]) + r"\b", contents):
            problems.append(f"{title!r} is not on the contents page with page {pages[title]}")
    return problems


@pytest.mark.parametrize(
    ("which", "stem"), [("user", "user-guide"), ("admin", "admin-install-guide")]
)
def test_pdf_contents_match_the_outline(
    built: tuple[list[str], Path], guides: dict[str, Prepared], which: str, stem: str
) -> None:
    _, out = built
    pdf = out / f"{stem}.pdf"
    titles = _contents_entries(guides[which])
    assert len(titles) > 5
    assert _contents_problems(pdf, titles) == []
    # a title the contents page does not list must be reported, not skipped
    missing = _contents_problems(pdf, [*titles[:2], "A chapter that is not there"])
    assert missing == ["'A chapter that is not there' has no bookmark"]


def test_contents_check_reports_a_title_left_off_the_contents_page(
    ws: Workspace, chromium: None
) -> None:
    """The heading has a bookmark and a page, but the contents page does not list it."""
    from sitewatch.docs.render_pdf import write_pdf

    doc = DocContent.model_validate(
        tiny_content(
            formats=["pdf"],
            contents=True,
            sections=[
                {"heading": "First chapter", "body": "Text."},
                {"heading": "Deep detail", "level": 3, "body": "Text."},
            ],
        )
    )
    out = ws.out / "fixture.pdf"
    write_pdf(doc, load_brand(ws.brand), ws.screens, out)
    assert _contents_problems(out, ["First chapter"]) == []
    page = dict(outline_pages(out))["Deep detail"]
    assert _contents_problems(out, ["First chapter", "Deep detail"]) == [
        f"'Deep detail' is not on the contents page with page {page}"
    ]


def _contents_reading_order(pdf: Path) -> list[list[str]]:
    """Per page, the contents entries (their link targets, ``s<index>`` or ``sources``) as a
    reader takes them: the left column top to bottom, then the right column."""
    reader = PdfReader(str(pdf))
    order: list[list[str]] = []
    for page in reader.pages:
        mid = float(page.mediabox.width) / 2
        links: list[tuple[int, float, str]] = []
        for ref in page.get("/Annots") or []:
            annot = ref.get_object()
            dest = str(annot.get("/Dest", ""))
            if annot.get("/Subtype") != "/Link" or not re.fullmatch(r"/(s\d+|sources)", dest):
                continue
            x0, _, _, y1 = (float(v) for v in annot["/Rect"])
            links.append((0 if x0 < mid else 1, -y1, dest[1:]))
        if links:
            order.append([dest for _, _, dest in sorted(links)])
    return order


def _expected_contents(p: Prepared) -> list[str]:
    entries = [f"s{i}" for i, s in enumerate(p.sections) if s.level <= 2]
    return entries + (["sources"] if p.footnotes else [])


@pytest.mark.parametrize(
    ("which", "stem"), [("user", "user-guide"), ("admin", "admin-install-guide")]
)
def test_contents_read_in_chapter_order_on_every_page(
    built: tuple[list[str], Path], guides: dict[str, Prepared], which: str, stem: str
) -> None:
    """Left column then right column, page by page, gives the chapters in order (final review
    D-I1: the admin guide's two columns each ran onto page 2, so page 1 skipped chapters)."""
    _, out = built
    pages = _contents_reading_order(out / f"{stem}.pdf")
    assert [dest for page in pages for dest in page] == _expected_contents(guides[which])


@pytest.mark.parametrize("stem", ["user-guide", "admin-install-guide"])
def test_rendered_text_has_labels_and_no_placeholder_leaks(
    built: tuple[list[str], Path], stem: str
) -> None:
    _, out = built
    for text in (pdf_text(out / f"{stem}.pdf"), docx_text(out / f"{stem}.docx")):
        assert "{{" not in text.replace("{{.RestartCount}}", "").replace("{{json", "")
        assert "Coming soon" in text


# --- D4 fix round 1 -------------------------------------------------------------------------


def _section(p: Prepared, heading: str) -> tuple[int, str]:
    """(index, full text including code) of the section with this heading."""
    for i, s in enumerate(p.sections):
        if s.heading == heading:
            text = ["".join(r.text for r in runs) for _, runs in _units(s)]
            text += [b.text for b in s.blocks if isinstance(b, Code)]
            return i, "\n".join(text)
    raise AssertionError(f"no section {heading!r}")


def test_admin_connects_cameras_before_the_first_start(guides: dict[str, Prepared]) -> None:
    """The live profile needs a working stream, or a commented-out block, for every camera
    slot before Frigate can be healthy (config/frigate/healthcheck.py, demo-runbook.md)."""
    admin = guides["admin"]
    cameras, cameras_text = _section(admin, "Connect cameras")
    stream, stream_text = _section(admin, "Add a camera stream")
    start, start_text = _section(admin, "Start the stack")
    zones, _ = _section(admin, "Draw the zones")
    assert cameras < stream < start < zones  # zones are drawn on the running stack
    assert admin.sections[start].level == 1
    assert "before the first start" in cameras_text and "placeholders" in cameras_text
    assert "comment out" in stream_text and "Restart the stack" not in stream_text
    assert "Online" in start_text and "Offline" in start_text  # commented-out sites


def test_admin_push_accounts_get_their_own_random_passwords(guides: dict[str, Prepared]) -> None:
    admin = guides["admin"]
    _, text = _section(admin, "Phone alert settings")
    assert "NTFY_PUBLISHER_PASSWORD" in text and "NTFY_PHONE_PASSWORD" in text
    assert "secrets.token_urlsafe(48)" in text and "two different" in text
    assert "Never keep the example values" in text
    table = admin.sections[_section(admin, "Settings reference")[0]].table
    assert table is not None
    topic = [r for r in table.rows if "".join(x.text for x in r[0]) == "NTFY_TOPIC"]
    assert topic and "Secret" in "".join(x.text for x in topic[0][1])


# --- D5 polish ------------------------------------------------------------------------------


def test_uncropped_figure_is_sized_by_its_aspect(tmp_path: Path) -> None:
    """A tall screenshot shown whole is no taller than a cropped one may be."""
    Image.new("RGB", (600, 1000)).save(tmp_path / "tall.png")
    tall = Figure(tmp_path / "tall.png", "c")
    assert tall.display_width_in() == pytest.approx(3.8 * 0.6)
    Image.new("RGB", (400, 100)).save(tmp_path / "small.png")
    small = Figure(tmp_path / "small.png", "c")
    assert small.display_width_in() == pytest.approx(400 / 125)


def test_docx_footer_page_number_sits_at_a_right_tab(ws: Workspace) -> None:
    from docx.enum.text import WD_TAB_ALIGNMENT

    from sitewatch.docs.render_docx import CONTENT_W

    out = _write_fixture_docx(ws, [{"heading": "One", "body": "x"}])
    footer = Document(str(out)).sections[0].footer.paragraphs[0]
    stops = list(footer.paragraph_format.tab_stops)
    assert [(s.alignment, s.position) for s in stops] == [(WD_TAB_ALIGNMENT.RIGHT, CONTENT_W)]
    assert footer.text.count("\t") == 1
    assert footer.text.split("\t")[1].startswith("Page ")


# --- D5 fix round 1 -------------------------------------------------------------------------


def test_every_sitewatch_command_is_given_in_a_form_that_runs(guides: dict[str, Prepared]) -> None:
    """``sitewatch`` is run through uv from the installation folder; check-rtsp also needs the
    settings file and the setting that holds the stream URL."""
    p = guides["admin"]
    spans = [b.text for s in p.sections for b in s.blocks if isinstance(b, Code)]
    for s in p.sections:
        spans += [r.text for _, runs in _units(s) for r in runs if r.code]
        if s.table is not None:
            spans += [r.text for row in s.table.rows for cell in row for r in cell if r.code]
    for span in spans:
        for m in re.finditer(r"(?<![\w-])sitewatch ([a-z][a-z-]*)( \S)?", span):
            before = span[: m.start()]
            if m.group(1) == "check-rtsp":  # every mention: it cannot run without its setting
                assert before.endswith("uv run --env-file .env ") and "--env " in span, span
            elif m.group(2):  # a command given with its arguments is given in full
                assert re.search(r"uv run (?:--env-file \.env )?$", before), span


def test_push_on_note_matches_its_picture(guides: dict[str, Prepared]) -> None:
    """A section that says the strip reads Push on does not show a Push off picture."""
    for s in guides["admin"].sections:
        text = " ".join("".join(r.text for r in runs) for _, runs in _units(s))
        if "reads Push on" in text:
            assert not any("Push off" in f.caption for f in s.all_figures), s.heading


def test_customer_wording_fixes(guides: dict[str, Prepared]) -> None:
    admin = _all_text(guides["admin"])
    assert "agrees on the backup method" in admin
    assert not re.search(r"\bchat\b", admin)


def test_contents_groups_each_open_on_a_chapter() -> None:
    """The contents list is grouped by chapter, in order: a group (kept in one column by the
    template) opens on a chapter line, so a column never opens on an indented section."""
    entries = [(0, 1, "A"), (1, 2, "a1"), (2, 2, "a2"), (3, 1, "B"), (4, 2, "b1"), (5, 1, "C")]
    entries += [(6, 2, "c1"), (-1, 1, "Sources")]
    groups = contents_groups(entries)
    assert [head for head, _ in groups] == [
        (0, 1, "A"),
        (3, 1, "B"),
        (5, 1, "C"),
        (-1, 1, "Sources"),
    ]
    assert [e for head, children in groups for e in [head, *children]] == entries
    assert contents_groups([(0, 1, "Only")]) == [((0, 1, "Only"), [])]
    assert contents_groups([(0, 2, "x"), (1, 1, "A")]) == [(None, [(0, 2, "x")]), ((1, 1, "A"), [])]


def test_contents_renders_as_one_list_in_css_columns(guides: dict[str, Prepared]) -> None:
    """One list in two CSS columns reads left column then right column on each page, and a
    list longer than a page carries on in order on the next (final review D-I1)."""
    html = build_html(guides["admin"])
    nav = html[html.index('<nav class="contents"') : html.index("</nav>")]
    assert nav.count('<ol class="toc">') == 1
    groups = nav.split('<li class="toc-group">')[1:]
    assert (
        len(groups)
        == len(
            contents_groups([(0, 1, s.heading) for s in guides["admin"].sections if s.level == 1])
        )
        + 1
    )  # + Sources
    assert all(g.lstrip().startswith('<div class="toc-1">') for g in groups)
    assert ".contents ol.toc { columns: 2; column-gap: 0.4in; }" in html
    assert ".contents li.toc-group { break-inside: avoid;" in html


# --- Task A7: the incident archive ------------------------------------------------------------

ARCHIVE_CHAPTER = "Find past incidents in the Archive"
DATA_DIRS_10001 = re.compile(r'chown 10001:10001 "\$DATA"/\{([^}]*)\}')
DATA_DIRS_MKDIR = re.compile(r'mkdir -p "\$DATA"/\{([^}]*)\}')


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_user_guide_has_archive_chapter(guides: dict[str, Prepared]) -> None:
    p = guides["user"]
    index, _ = _section(p, ARCHIVE_CHAPTER)
    assert p.sections[index].level == 1
    end = next(
        (i for i in range(index + 1, len(p.sections)) if p.sections[i].level == 1),
        len(p.sections),
    )
    chapter = p.sections[index:end]
    text = _flat(" ".join("".join(r.text for r in runs) for s in chapter for _, runs in _units(s)))
    for needed in ("Week", "Month", "Year", "Show dismissed", "Download evidence", "Retry",
                   "ALERT", "REVIEW", "Snapshot", "Clip", "History", "UTC", "zip",
                   "Couldn't load this period.", "Archive moves are failing:", "Space used",
                   "audit trail", "2 years"):  # fmt: skip
        assert needed in text, needed
    bold = {
        r.text
        for s in chapter
        for b in s.blocks
        if isinstance(b, Steps)
        for item in b.items
        for r in item
        if r.bold
    }
    assert {"Archive", "Week", "Month", "Year", "Download evidence"} <= bold
    shots = {f.path.name for s in chapter for f in s.all_figures}
    assert {"archive-month-navy.png", "archive-month-control-room.png",
            "archive-day-navy.png"} <= shots  # fmt: skip
    # The side menu lists the Archive page, after Audit, as the console does.
    _, menu = _section(p, "The side menu")
    assert menu.index("Archive") > menu.index("Audit")


def test_user_guide_recently_handled_and_read_only(guides: dict[str, Prepared]) -> None:
    p = guides["user"]
    index, handled = _section(p, "Recently handled")
    handled = _flat(handled)
    assert "acknowledged or marked a false alarm" in handled
    assert "read-only" in handled
    names = {f.path.name for f in p.sections[index].all_figures}
    assert "alerts-recently-handled-navy.png" in names
    _, escalated = _section(p, "Follow up an escalated incident")
    escalated = _flat(escalated)
    assert "12 hours" not in escalated and "drops off" not in escalated
    assert "until it is handled" in escalated
    all_text = _flat(_all_text(p))
    assert "Handled incidents (acknowledged or false alarm) are read-only" in all_text
    assert LIFECYCLE in all_text


def test_admin_guide_documents_window_fields_and_archive_backup(
    guides: dict[str, Prepared],
) -> None:
    admin = guides["admin"]
    text = _flat(_all_text(admin))
    assert "No automatic expiry" not in text
    assert LIFECYCLE in _flat(_all_prose(admin))
    # The console's site list: package and live_window_hours, with their valid values.
    fields, sites = _section(admin, "Console window and package")
    example, example_text = _section(admin, "Example console window")
    assert admin.sections[fields - 1].heading == "The console's site list"
    assert example == fields + 1
    sites = _flat(sites + " " + example_text)
    for needed in ("package", "live_window_hours", "alert", "pro", "guarded", "12 or 24",
                   "docker compose restart console"):  # fmt: skip
        assert needed in sites, needed
    # The archive folder, its owner, backups and disk planning.
    assert "${SITEWATCH_DATA_DIR}/archive" in text
    _, folders = _section(admin, "Create the data folders on Linux")
    made, owned = DATA_DIRS_MKDIR.search(folders), DATA_DIRS_10001.search(folders)
    assert made and owned
    assert "archive" in made.group(1).split(",") and "archive" in owned.group(1).split(",")
    _, backups = _section(admin, "Backups and data")
    assert "archive/" in backups
    assert "watch Space used on the Archive page" in text
    assert not re.search(r"\d+\s*(?:GB|MB|TB) (?:per|a|of) (?:day|month|year|camera)", text)


def test_every_linux_data_folder_list_includes_archive() -> None:
    """README, the runbook and the admin guide create and hand over the same folders."""
    for path in (REPO / "README.md", REPO / "docs" / "demo-runbook.md", ADMIN):
        text = path.read_text(encoding="utf-8")
        made = DATA_DIRS_MKDIR.search(text)
        owned = DATA_DIRS_10001.search(text)
        assert made and owned, path.name
        assert "archive" in made.group(1).split(","), path.name
        assert "archive" in owned.group(1).split(","), path.name


def test_window_error_and_archive_wording_match_the_console(guides: dict[str, Prepared]) -> None:
    """A7 fix round 1: the docs say what the console really does."""
    admin = guides["admin"]
    _, example = _section(admin, "Example console window")
    example = _flat(example)
    assert "do not flag" not in example
    assert "Sites panel" in example and "Config error" in example
    admin_text = _flat(_all_text(admin))
    assert "The console sees it as `${SITEWATCH_DATA_DIR}/archive`" not in admin_text
    assert "console sees it as ${SITEWATCH_DATA_DIR}" not in admin_text
    assert "/data/archive" in admin_text
    user = guides["user"]
    _, escalated = _section(user, "Follow up an escalated incident")
    assert "up to 50" not in _flat(escalated)
    _, opened = _section(user, "Open an archived incident")
    opened = _flat(opened)
    assert "for each person" not in opened and "for each account" in opened
    _, messages = _section(user, "If the Archive shows a message")
    messages = _flat(messages)
    assert "clears once a move succeeds" not in messages
    assert "pass with no errors" in messages
    _, day = _section(user, "List a day's incidents")
    day = _flat(day)
    assert "badges count ALERT and REVIEW only" not in day
    assert "dismissed" in day and "Month" in day


def test_updates_say_how_to_take_the_archive_release(guides: dict[str, Prepared]) -> None:
    """Final review I3: an existing install needs a backup and the archive folder first, and is
    warned what the first start does (moves by window, removes after 730 days)."""
    _, updates = _section(guides["admin"], "Updates")
    runbook = (REPO / "docs" / "demo-runbook.md").read_text(encoding="utf-8")
    start = runbook.index("**Warning: updating an existing install.**")
    warning = runbook[start : runbook.index("\n- **", start)]
    for text in (_flat(updates), _flat(warning)):
        assert "backup" in text.lower()
        assert 'sudo mkdir -p "$DATA"/archive' in text
        assert 'sudo chown 10001:10001 "$DATA"/archive' in text
        assert "Warning" in text
        assert "first start after the update" in text
        assert "console window" in text and "into the archive" in text
        assert "first received more than 730 days ago" in text
        assert "with its snapshot and clip" in text
    # The steps come before the update command.
    assert updates.index("backup") < updates.index("docker compose up -d --build")
    assert updates.index('"$DATA"/archive') < updates.index("docker compose up -d --build")
