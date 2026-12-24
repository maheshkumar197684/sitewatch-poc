"""Form-field borders reach the WCAG 1.4.11 3:1 floor for UI parts, in both looks (no browser).

The border is the only visual boundary of an empty field: its background is the panel color in
Navy and about 1.1:1 against the panel in Control room. So the border token must reach 3:1
against the field background and against the panels fields sit on.
"""

import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parents[2] / "src/sitewatch/console/static/css/app.css"
FLOOR = 3.0
# Selectors whose rule draws a text field's or a select's border.
FIELD_RULES = ("input,\nselect,\ntextarea", ".live-select")
# Backgrounds a field sits on: its own fill, and the panels that hold forms.
SURFACES = ("--field-bg", "--panel", "--panel-2", "--bg")


def block(css: str, selector: str) -> str:
    m = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"no rule for {selector!r} in app.css"
    return m.group(1)


def tokens(body: str) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})\b", body))


def looks() -> dict[str, dict[str, str]]:
    css = CSS.read_text(encoding="utf-8")
    navy = tokens(block(css, ":root"))
    control = {**navy, **tokens(block(css, '[data-look="control-room"]'))}
    return {"navy": navy, "control-room": control}


def luminance(hex_color: str) -> float:
    rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def border_token(selector: str) -> str:
    body = block(CSS.read_text(encoding="utf-8"), selector)
    m = re.search(r"(?m)^\s*border:\s*1px solid var\((--[\w-]+)\)", body)
    assert m, f"{selector!r} has no 'border: 1px solid var(--token)'"
    return m.group(1)


def test_contrast_helper_matches_known_pairs() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#bcc5d0", "#ffffff") == pytest.approx(1.74, abs=0.01)  # the old Navy border


@pytest.mark.parametrize("selector", FIELD_RULES)
@pytest.mark.parametrize("look", ["navy", "control-room"])
def test_field_border_reaches_3_to_1(selector: str, look: str) -> None:
    values = looks()[look]
    token = border_token(selector)
    for surface in SURFACES:
        got = contrast(values[token], values[surface])
        assert got >= FLOOR, f"{look}: {selector!r} border {token} on {surface} is {got:.2f}:1"
