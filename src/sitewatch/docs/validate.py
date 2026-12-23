"""Pre-render checks on content: screenshots exist and follow the brand's screenshot rules."""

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
