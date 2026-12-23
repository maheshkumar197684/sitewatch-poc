from pathlib import Path
from typing import Any

import pytest
import yaml
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
REAL_BRAND = REPO / "docs" / "wardline" / "brand.yaml"


def _chromium_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:
        return False


@pytest.fixture(scope="session")
def chromium() -> None:
    if not _chromium_installed():
        pytest.skip("Chromium missing: run `uv run playwright install chromium`")


def tiny_brand(**company: str) -> dict[str, Any]:
    """A minimal brand document; company fields default to unresolved placeholders."""
    base = {
        "legal_name": "[Company legal name]",
        "website": "[Website]",
        "email": "[Email]",
        "phone": "[Phone]",
        "address": "[Address]",
    }
    base.update(company)
    return {
        "product": "Wardline",
        "company": base,
        "features": {
            "live_cameras": {"name": "Live cameras", "status": "available"},
            "live_video": {"name": "Live video", "status": "coming_soon"},
            "camera_discovery": {
                "name": "Camera discovery",
                "aliases": ["Find cameras"],
                "status": "coming_soon",
            },
        },
        "packages": [
            {
                "key": "alert",
                "name": "Wardline Alert",
                "mode": "Self-monitored",
                "summary": "Alerts with a photo.",
                "includes": ["Phone alerts with photo"],
            }
        ],
        "privacy": {
            "lead": "No facial recognition.",
            "points": ["No audio."],
            "legal_context": "Not legal advice.",
        },
        "screens": [
            {"pattern": "noise-*.png", "caption_must_include": ["Sample data from test footage"]},
            {"pattern": "live-video-*.png", "allowed_kinds": ["guide"]},
        ],
    }


def tiny_content(**over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": "fixture",
        "kind": "guide",
        "edition": "business",
        "title": "Fixture guide",
        "formats": ["pdf", "pptx", "docx"],
        "sections": [
            {
                "heading": "Getting started",
                "body": "Run by {{legal_name}}. See {{feature:live_video}}.\n\n- **Bold** point",
                "screenshot": "alerts-navy.png",
                "caption": "The alerts page",
                "features": ["live_cameras"],
            }
        ],
        "slides": [
            {
                "title": "Getting started",
                "bullets": ["Run by {{legal_name}}", "{{feature:live_video}}"],
                "screenshot": "alerts-navy.png",
                "caption": "The alerts page",
                "notes": "Say hello.",
            }
        ],
    }
    doc.update(over)
    return doc


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.brand = root / "brand.yaml"
        self.content = root / "content"
        self.screens = root / "screens"
        self.out = root / "dist"
        self.content.mkdir()
        self.screens.mkdir()
        self.write_brand(tiny_brand())

    def write_brand(self, data: dict[str, Any]) -> None:
        self.brand.write_text(yaml.safe_dump(data), encoding="utf-8")

    def write_content(self, data: dict[str, Any], name: str = "fixture.yaml") -> Path:
        path = self.content / name
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    def screen(self, name: str) -> None:
        Image.new("RGB", (192, 108), (15, 34, 56)).save(self.screens / name)

    def argv(self) -> list[str]:
        return [
            "--brand", str(self.brand),
            "--content-dir", str(self.content),
            "--screens", str(self.screens),
            "--out", str(self.out),
        ]  # fmt: skip


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    w = Workspace(tmp_path)
    w.screen("alerts-navy.png")
    return w
