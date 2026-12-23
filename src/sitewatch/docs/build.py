"""``uv run wardline-docs``: build every Wardline document in docs/wardline/content into dist/docs.

The work is in ``pipeline``; it is imported here lazily so a missing dev dependency (python-pptx,
python-docx, pypdf, fontTools, Playwright) gives a clear message instead of a traceback.
"""

import argparse
import sys
from pathlib import Path

from sitewatch.docs.model import BuildError

REPO = Path(__file__).resolve().parents[3]
WARDLINE = REPO / "docs" / "wardline"
DESCRIPTION = "Build the Wardline PDF, PPTX and DOCX documents into dist/docs."


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="wardline-docs", description=DESCRIPTION)
    ap.add_argument("--brand", type=Path, default=WARDLINE / "brand.yaml")
    ap.add_argument("--content-dir", type=Path, default=WARDLINE / "content")
    ap.add_argument("--screens", type=Path, default=WARDLINE / "screens")
    ap.add_argument("--out", type=Path, default=REPO / "dist" / "docs")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        from sitewatch.docs.pipeline import build
    except ImportError as exc:
        print(
            f"wardline-docs: error: {exc}; install the dev dependencies (uv sync)",
            file=sys.stderr,
        )
        return 1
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
