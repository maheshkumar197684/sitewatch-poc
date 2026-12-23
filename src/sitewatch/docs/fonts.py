"""TTF copies of the console's IBM Plex fonts for PPTX/DOCX readers (Office cannot use woff2)."""

import shutil
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont  # pyright: ignore[reportMissingTypeStubs]

from sitewatch.docs.render_pdf import FONTS_DIR

README = (
    "IBM Plex Sans and IBM Plex Mono (SIL Open Font License 1.1, see OFL.txt): install these TTF"
    " files to see the Wardline PPTX and DOCX files as designed; without them Office substitutes"
    " Arial or a similar font.\n"
)


def write_fonts(out_dir: Path, fonts_dir: Path = FONTS_DIR) -> list[Path]:
    """Convert every IBMPlexSans-*.woff2 and IBMPlexMono-*.woff2 to TTF in ``out_dir`` and add
    OFL.txt and README.txt."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for woff2 in sorted(
        [*fonts_dir.glob("IBMPlexSans-*.woff2"), *fonts_dir.glob("IBMPlexMono-*.woff2")]
    ):
        # No timestamp or bbox recalculation: identical bytes on every build.
        font: Any = TTFont(str(woff2), recalcTimestamp=False, recalcBBoxes=False)
        font.flavor = None
        target = out_dir / f"{woff2.stem}.ttf"
        font.save(str(target))
        font.close()
        written.append(target)
    shutil.copyfile(fonts_dir / "OFL.txt", out_dir / "OFL.txt")
    (out_dir / "README.txt").write_text(README, encoding="utf-8")
    return written
