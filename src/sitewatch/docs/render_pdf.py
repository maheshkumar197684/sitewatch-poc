"""PDF output: Jinja2 HTML (docs/wardline/templates) printed to US Letter by Playwright Chromium."""

import tempfile
from pathlib import Path
from typing import cast

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup
from playwright.sync_api import sync_playwright

from sitewatch.docs.assets import FONTS_DIR, MONO_FAMILY
from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.prepare import Prepared, prepare

REPO = Path(__file__).resolve().parents[3]
TEMPLATES_DIR = REPO / "docs" / "wardline" / "templates"
PLEX_WEIGHTS = {400: "Regular", 500: "Medium", 600: "SemiBold", 700: "Bold"}


def font_face_css(family: str = "IBM Plex Sans") -> str:
    """@font-face rules for the console's IBM Plex woff2 files, as file:// URLs: Sans in four
    weights, and Mono (regular) for commands and file contents."""
    rules: list[str] = []
    faces = [(family, weight, f"IBMPlexSans-{style}") for weight, style in PLEX_WEIGHTS.items()]
    faces.append((MONO_FAMILY, 400, "IBMPlexMono-Regular"))
    for name, weight, stem in faces:
        url = (FONTS_DIR / f"{stem}.woff2").as_uri()
        rules.append(
            f'@font-face {{ font-family: "{name}"; font-style: normal; font-weight: {weight};'
            f' src: url("{url}") format("woff2"); }}'
        )
    return "\n".join(rules)


def css_string(value: str) -> str:
    """``value`` as a double-quoted CSS string that is also safe inside a <style> element."""
    out: list[str] = []
    for ch in value:
        if ch in '\\"<>&' or ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\{ord(ch):x} ")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


TocEntry = tuple[int, int, str]  # section index (-1 for Sources), level, heading
TOC_CHAPTER_LINES = 1.3  # a chapter line has a gap above it


def contents_columns(entries: list[TocEntry]) -> tuple[list[TocEntry], list[TocEntry]]:
    """Split the contents list into two columns at the chapter that best balances them. The
    right column opens on a chapter, never on an indented section."""

    def lines(part: list[TocEntry]) -> float:
        return sum(TOC_CHAPTER_LINES if level == 1 else 1.0 for _, level, _ in part)

    cuts = [i for i, (_, level, _) in enumerate(entries) if level == 1 and i > 0]
    if not cuts:
        return entries, []
    cut = min(cuts, key=lambda i: (abs(lines(entries[:i]) - lines(entries[i:])), -i))
    return entries[:cut], entries[cut:]


def _toc_entries(prepared: Prepared) -> list[TocEntry]:
    entries = [(i, s.level, s.heading) for i, s in enumerate(prepared.sections) if s.level <= 2]
    if prepared.footnotes:
        entries.append((-1, 1, "Sources"))
    return entries


def build_html(
    prepared: Prepared,
    templates_dir: Path = TEMPLATES_DIR,
    toc_pages: dict[int, int] | None = None,
) -> str:
    """The document's HTML. ``toc_pages`` maps section index to page number for the contents
    list (``write_pdf`` measures it with a first rendering); missing pages print blank."""
    env = Environment(
        loader=FileSystemLoader(templates_dir),
        autoescape=select_autoescape(["html", "j2"], default_for_string=True, default=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["css_string"] = lambda value: Markup(css_string(str(value)))
    css = (templates_dir / "print.css").read_text(encoding="utf-8")
    brand = prepared.brand
    variables = (
        f":root {{ --navy: {brand.colors.navy}; --white: {brand.colors.white};"
        f" --ink: {brand.colors.ink}; --ink-2: {brand.colors.ink_2};"
        f" --muted: {brand.colors.muted}; --line: {brand.colors.line};"
        f" --panel: {brand.colors.panel}; --alert: {brand.colors.alert_red};"
        f' --font: "{brand.font.family}", {brand.font.fallback}, sans-serif;'
        f' --mono: "{MONO_FAMILY}", monospace; }}'
    )
    footer = f"@page {{ @bottom-left {{ content: {css_string(prepared.footer)}; }} }}"
    style = Markup("\n".join([font_face_css(brand.font.family), variables, css, footer]))
    return env.get_template(template_name(prepared, templates_dir)).render(
        p=prepared,
        brand=brand,
        style=style,
        toc_pages=toc_pages or {},
        toc_columns=contents_columns(_toc_entries(prepared)),
    )


def template_name(prepared: Prepared, templates_dir: Path = TEMPLATES_DIR) -> str:
    """``<kind>.html.j2`` when the templates folder has one (catalogue), else ``base.html.j2``."""
    own = f"{prepared.doc.kind}.html.j2"
    return own if (templates_dir / own).is_file() else "base.html.j2"


def render_pdf(html: str, out: Path, outline: bool = False) -> None:
    """Print ``html`` to ``out`` as US Letter; local file:// fonts and images are allowed.
    ``outline`` adds PDF bookmarks from the headings (a reader's navigation pane)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wardline-docs-") as tmp:
        page_file = Path(tmp) / "page.html"
        page_file.write_text(html, encoding="utf-8")
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                page.goto(page_file.as_uri(), wait_until="load")
                page.evaluate("document.fonts.ready.then(() => true)")
                page.pdf(
                    path=str(out),
                    format="Letter",
                    print_background=True,
                    prefer_css_page_size=True,
                    outline=outline,
                    tagged=outline,
                )
            finally:
                browser.close()


def outline_pages(path: Path) -> list[tuple[str, int]]:
    """(title, 1-based page) for every bookmark of a PDF, in document order."""
    from pypdf import PdfReader
    from pypdf.generic import Destination

    reader = PdfReader(str(path))
    found: list[tuple[str, int]] = []

    def walk(items: list[object]) -> None:
        for item in items:
            if isinstance(item, list):
                walk(cast(list[object], item))
            elif isinstance(item, Destination):
                page: int | None = reader.get_destination_page_number(item)
                if page is not None:
                    found.append((" ".join(str(item.title).split()), page + 1))

    walk(cast(list[object], reader.outline))
    return found


def section_pages(prepared: Prepared, path: Path) -> dict[int, int]:
    """Section index -> page, matching the sections' headings to the PDF bookmarks in order;
    -1 is the Sources list."""
    outline = outline_pages(path)
    pages: dict[int, int] = {}
    pos = 0
    headings = [(i, s.heading) for i, s in enumerate(prepared.sections)]
    if prepared.footnotes:
        headings.append((-1, "Sources"))
    for i, text in headings:
        heading = " ".join(text.split())
        for j in range(pos, len(outline)):
            if outline[j][0] == heading:
                pages[i] = outline[j][1]
                pos = j + 1
                break
    return pages


def write_pdf(doc: DocContent, brand: Brand, screens_dir: Path, out: Path) -> None:
    prepared = prepare(doc, brand, screens_dir)
    if not doc.contents:
        render_pdf(build_html(prepared), out)
        return
    # Two passes: render once to find the page of each heading, then print the contents list
    # with those page numbers. The contents list has the same lines both times.
    with tempfile.TemporaryDirectory(prefix="wardline-docs-") as tmp:
        first = Path(tmp) / "first.pdf"
        render_pdf(build_html(prepared, toc_pages={}), first, outline=True)
        pages = section_pages(prepared, first)
    render_pdf(build_html(prepared, toc_pages=pages), out, outline=True)
