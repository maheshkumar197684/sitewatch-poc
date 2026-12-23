"""Pre-render checks on content: screenshots exist and follow the brand's screenshot rules;
source notes point at files that exist and print no internal file names."""

import re
from fnmatch import fnmatch
from pathlib import Path

from sitewatch.docs.model import Brand, BuildError, DocContent
from sitewatch.docs.text import resolve_tokens


def _figures(doc: DocContent) -> list[tuple[str, str, str | None]]:
    """(where, screenshot, caption) for every screenshot the document references."""
    found: list[tuple[str, str, str | None]] = []
    for i, s in enumerate(doc.sections, 1):
        if s.screenshot:
            found.append((f"{doc.id} section {i}", s.screenshot, s.caption))
        for shot in s.figures:
            found.append((f"{doc.id} section {i}", shot.screenshot, shot.caption))
    for i, s in enumerate(doc.slides, 1):
        if s.screenshot:
            found.append((f"{doc.id} slide {i}", s.screenshot, s.caption))
    return found


# What a customer must never read in a source note (Ruling D5-2): repo paths of internal poc,
# demo or planning documents.
INTERNAL_NAME = re.compile(r"\bpoc\b|demo-|\.md\b|docs/superpowers", re.IGNORECASE)


def validate_sources(doc: DocContent, repo: Path) -> None:
    """Raise BuildError if a source note's repo path does not exist, or its printed title
    names an internal file."""
    for key, source in doc.footnotes.items():
        where = f"{doc.id} footnote [^{key}]"
        if not (repo / source.path).exists():
            raise BuildError(f"{where}: source path {source.path} not found in the repository")
        if INTERNAL_NAME.search(source.title):
            raise BuildError(
                f"{where}: title {source.title!r} names an internal file; use a neutral title"
            )


def validate_screens(doc: DocContent, brand: Brand, screens_dir: Path) -> None:
    """Raise BuildError naming the file if a screenshot is missing or breaks a usage rule.

    Rules (brand.yaml ``screens``): every screenshot needs a caption; a matching rule may limit
    the document kinds or ids it may appear in and require text in its caption (case-insensitive).
    """
    for where, name, caption in _figures(doc):
        if Path(name).name != name:
            raise BuildError(f"{where}: screenshot {name} must be a bare file name")
        if not (screens_dir / name).is_file():
            raise BuildError(f"{where}: screenshot {name} not found in {screens_dir}")
        if not caption or not caption.strip():
            raise BuildError(f"{where}: screenshot {name} needs a caption")
        text = resolve_tokens(caption, brand, where).casefold()
        for rule in brand.screens:
            if not fnmatch(name, rule.pattern):
                continue
            if rule.allowed_kinds is not None and doc.kind not in rule.allowed_kinds:
                raise BuildError(
                    f"{where}: screenshot {name} is not allowed in {doc.kind} documents"
                    f" (rule {rule.pattern}: only {', '.join(rule.allowed_kinds)})"
                )
            if rule.allowed_docs is not None and doc.id not in rule.allowed_docs:
                raise BuildError(
                    f"{where}: screenshot {name} is not allowed in {doc.id} ({doc.kind})"
                    f" (rule {rule.pattern}: only {', '.join(rule.allowed_docs)})"
                )
            for needed in rule.caption_must_include:
                if needed.casefold() not in text:
                    raise BuildError(
                        f"{where}: screenshot {name} caption must include {needed!r}"
                        f" (rule {rule.pattern})"
                    )
