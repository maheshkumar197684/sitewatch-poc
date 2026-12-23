"""The Wardline documents build (needs the dev dependencies); ``build.main`` is the entry point.

Order: clear old outputs -> load brand -> list unresolved placeholders (footer stamped DRAFT) ->
validate every content file (missing screenshots, screenshot rules, unknown tokens/features/
footnotes stop the build before anything is rendered) -> write fonts -> render -> check each
output (coming-soon labels, embedded IBM Plex, page/slide count, slide text fit). An output that
fails a check is renamed ``<name>.failed`` and reported.
"""

from collections.abc import Callable
from pathlib import Path

from sitewatch.docs.checks import (
    check_page_count,
    check_pdf_fonts,
    check_pptx_fit,
    coming_soon_violations,
    docx_text,
    pdf_text,
    placeholders_in_text,
    pptx_text,
    unresolved_placeholders,
)
from sitewatch.docs.fonts import write_fonts
from sitewatch.docs.model import Brand, BuildError, DocContent, load_brand, load_content
from sitewatch.docs.prepare import prepare
from sitewatch.docs.render_docx import write_docx
from sitewatch.docs.render_pdf import write_pdf
from sitewatch.docs.render_pptx import write_pptx

Renderer = Callable[[DocContent, Brand, Path, Path], None]
RENDERERS: dict[str, Renderer] = {"pdf": write_pdf, "pptx": write_pptx, "docx": write_docx}
FAILED_SUFFIX = ".failed"
TEXT: dict[str, Callable[[Path], str]] = {"pdf": pdf_text, "pptx": pptx_text, "docx": docx_text}


def check_output(path: Path, fmt: str, doc: DocContent, brand: Brand) -> list[str]:
    problems = [f"{path.name}: {p}" for p in coming_soon_violations(TEXT[fmt](path), brand)]
    if fmt == "pdf":
        problems += check_pdf_fonts(path)
    if fmt == "pptx":
        problems += check_pptx_fit(path)
    if doc.target_pages is not None and fmt in ("pdf", "pptx"):
        problems += check_page_count(path, doc.target_pages)
    return problems


def clear_outputs(out: Path) -> None:
    """Remove documents (and .failed leftovers) from an earlier build; fonts are rewritten."""
    if not out.is_dir():
        return
    for pattern in ("*.pdf", "*.pptx", "*.docx", f"*{FAILED_SUFFIX}"):
        for old in out.glob(pattern):
            old.unlink()


def build(brand_path: Path, content_dir: Path, screens: Path, out: Path) -> list[str]:
    """Build everything; return check problems. Raises BuildError for content errors."""
    clear_outputs(out)
    brand = load_brand(brand_path)
    placeholders = unresolved_placeholders(brand)
    if placeholders:
        print("Unresolved placeholders (footer stamped DRAFT):")
        for p in placeholders:
            print(f"  {p}")
    docs = [load_content(path) for path in sorted(content_dir.glob("*.yaml"))]
    ids = [d.id for d in docs]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise BuildError(f"duplicate document id(s): {', '.join(duplicates)}")
    for doc in docs:
        prepare(doc, brand, screens)
    write_fonts(out / "fonts")
    if not docs:
        print(f"No content files in {content_dir}; wrote fonts only.")
    problems: list[str] = []
    for doc in docs:
        for fmt in doc.formats:
            path = out / f"{doc.id}.{fmt}"
            RENDERERS[fmt](doc, brand, screens, path)
            found = placeholders_in_text(TEXT[fmt](path))
            if found:
                print(f"{path.name}: unresolved placeholders: {', '.join(found)}")
            failed = check_output(path, fmt, doc, brand)
            if failed:
                path.replace(path.with_name(f"{path.name}{FAILED_SUFFIX}"))
                print(f"FAILED {path} (kept as {path.name}{FAILED_SUFFIX})")
            else:
                print(f"wrote {path}")
            problems += failed
    return problems
