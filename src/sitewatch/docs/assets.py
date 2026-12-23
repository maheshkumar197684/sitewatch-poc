"""Where the shared font files live, kept free of renderer imports (metrics, fonts, the DOCX
and PPTX renderers and the PDF renderer all read it; none of them needs Playwright for it)."""

from pathlib import Path

# The console's own IBM Plex woff2 files and their licence (OFL.txt).
FONTS_DIR = Path(__file__).resolve().parents[1] / "console" / "static" / "fonts"
MONO_FAMILY = "IBM Plex Mono"
