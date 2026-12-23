"""``uv run wardline-docs``: build every Wardline document in docs/wardline/content into dist/docs.

Order: load brand -> list unresolved placeholders (footer stamped DRAFT) -> validate every content
file (missing screenshots, screenshot rules, unknown tokens/features/footnotes stop the build
before anything is rendered) -> write fonts -> render -> check each output (coming-soon labels,
embedded IBM Plex, page/slide count, slide text fit). Any check problem makes the exit status 1.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from sitewatch.docs.checks import (
    check_page_count,
    check_pdf_fonts,
    check_pptx_fit,
    coming_soon_violations,
    docx_text,
    pdf_text,
    pptx_text,
    unresolved_placeholders,
)
from sitewatch.docs.fonts import write_fonts
from sitewatch.docs.model import Brand, BuildError, DocContent, load_brand, load_content
from sitewatch.docs.prepare import prepare
from sitewatch.docs.render_docx import write_docx
from sitewatch.docs.render_pdf import REPO, write_pdf
from sitewatch.docs.render_pptx import write_pptx

WARDLINE = REPO / "docs" / "wardline"
DESCRIPTION = "Build the Wardline PDF, PPTX and DOCX documents into dist/docs."
Renderer = Callable[[DocContent, Brand, Path, Path], None]
RENDERERS: dict[str, Renderer] = {"pdf": write_pdf, "pptx": write_pptx, "docx": write_docx}
TEXT: dict[str, Callable[[Path], str]] = {"pdf": pdf_text, "pptx": pptx_text, "docx": docx_text}


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="wardline-docs", description=DESCRIPTION)
    ap.add_argument("--brand", type=Path, default=WARDLINE / "brand.yaml")
    ap.add_argument("--content-dir", type=Path, default=WARDLINE / "content")
    ap.add_argument("--screens", type=Path, default=WARDLINE / "screens")
    ap.add_argument("--out", type=Path, default=REPO / "dist" / "docs")
    return ap


def check_output(path: Path, fmt: str, doc: DocContent, brand: Brand) -> list[str]:
    problems = [f"{path.name}: {p}" for p in coming_soon_violations(TEXT[fmt](path), brand)]
    if fmt == "pdf":
        problems += check_pdf_fonts(path)
    if fmt == "pptx":
        problems += check_pptx_fit(path)
    if doc.target_pages is not None and fmt in ("pdf", "pptx"):
        problems += check_page_count(path, doc.target_pages)
    return problems


def build(brand_path: Path, content_dir: Path, screens: Path, out: Path) -> list[str]:
    """Build everything; return check problems. Raises BuildError for content errors."""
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
            print(f"wrote {path}")
            problems += check_output(path, fmt, doc, brand)
    return problems


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        problems = build(args.brand, args.content_dir, args.screens, args.out)
    except BuildError as exc:
        print(f"wardline-docs: error: {exc}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"wardline-docs: check failed: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
