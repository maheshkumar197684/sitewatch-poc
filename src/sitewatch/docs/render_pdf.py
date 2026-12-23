"""PDF output: Jinja2 HTML (docs/wardline/templates) printed to US Letter by Playwright Chromium."""

import tempfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup
from playwright.sync_api import sync_playwright

from sitewatch.docs.model import Brand, DocContent
from sitewatch.docs.prepare import Prepared, prepare

REPO = Path(__file__).resolve().parents[3]
TEMPLATES_DIR = REPO / "docs" / "wardline" / "templates"
FONTS_DIR = Path(__file__).resolve().parents[1] / "console" / "static" / "fonts"
PLEX_WEIGHTS = {400: "Regular", 500: "Medium", 600: "SemiBold", 700: "Bold"}


def font_face_css(family: str = "IBM Plex Sans") -> str:
    """@font-face rules for the console's IBM Plex Sans woff2 files, as file:// URLs."""
    rules: list[str] = []
    for weight, style in PLEX_WEIGHTS.items():
        url = (FONTS_DIR / f"IBMPlexSans-{style}.woff2").as_uri()
        rules.append(
            f'@font-face {{ font-family: "{family}"; font-style: normal; font-weight: {weight};'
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


def build_html(prepared: Prepared, templates_dir: Path = TEMPLATES_DIR) -> str:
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
        f' --font: "{brand.font.family}", {brand.font.fallback}, sans-serif; }}'
    )
    footer = f"@page {{ @bottom-left {{ content: {css_string(prepared.footer)}; }} }}"
    style = Markup("\n".join([font_face_css(brand.font.family), variables, css, footer]))
    return env.get_template(template_name(prepared, templates_dir)).render(
        p=prepared, brand=brand, style=style
    )


def template_name(prepared: Prepared, templates_dir: Path = TEMPLATES_DIR) -> str:
    """``<kind>.html.j2`` when the templates folder has one (catalogue), else ``base.html.j2``."""
    own = f"{prepared.doc.kind}.html.j2"
    return own if (templates_dir / own).is_file() else "base.html.j2"


def render_pdf(html: str, out: Path) -> None:
    """Print ``html`` to ``out`` as US Letter; local file:// fonts and images are allowed."""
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
                    path=str(out), format="Letter", print_background=True, prefer_css_page_size=True
                )
            finally:
                browser.close()


def write_pdf(doc: DocContent, brand: Brand, screens_dir: Path, out: Path) -> None:
    render_pdf(build_html(prepare(doc, brand, screens_dir)), out)
