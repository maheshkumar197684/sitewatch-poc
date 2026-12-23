"""Deck diagrams drawn as editable python-pptx shapes (the PDF uses the SVGs in templates/diagrams).

Labels follow the reviewed SVG wording, shortened for the slide. No numbers in diagram labels.
Every shape is named "Diagram ..." so the word-limit test can count them apart from the body.
"""

from collections.abc import Callable

from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.slide import Slide
from pptx.util import Inches

from sitewatch.docs.pptx_kit import Deck, plain_runs


def site_flow(deck: Deck, slide: Slide, left: int, top: int, width: int, height: int) -> None:
    """Cameras -> site box -> console -> your team, each with one line on what it does."""
    c = deck.colors
    steps = [
        ("Your cameras", "The cameras already on your site", False),
        ("Site box", "Finds people and vehicles and applies your rules", True),
        ("Wardline console", "Each alert with a snapshot, a short clip and the reason", False),
        ("Your team", "A phone alert with a photo. With Guarded, our operators respond", False),
    ]
    gap = Inches(0.55)
    box_w = (width - gap * (len(steps) - 1)) // len(steps)
    head_h = Inches(0.8)
    body_h = max(Inches(1.2), height - head_h)
    box_top = top
    for i, (name, what, key) in enumerate(steps):
        x = left + i * (box_w + gap)
        head = deck.rect(
            slide,
            x,
            box_top,
            box_w,
            head_h,
            f"Diagram {name}",
            fill=c.navy if key else c.white,
            line=c.navy,
        )
        deck.box_text(head, [(plain_runs(name, bold=True), 18, c.white if key else c.navy)])
        body = deck.rect(
            slide, x, box_top + head_h, box_w, body_h, f"Diagram {name} detail", fill=c.panel
        )
        deck.box_text(body, [(plain_runs(what), 15, c.ink_2)], anchor=MSO_ANCHOR.TOP)
        if i:
            y = box_top + head_h // 2
            deck.arrow(slide, x - gap + Inches(0.08), y, x - Inches(0.08), y, f"Diagram arrow {i}")


def architecture(deck: Deck, slide: Slide, left: int, top: int, width: int, height: int) -> None:
    """Site box (Frigate, MQTT broker, site agent) -> outbound only -> console, push, people."""
    c = deck.colors
    label_h = Inches(0.4)
    site_w = int(width * 0.49)
    link_w = int(width * 0.13)
    central_x = left + site_w + link_w
    central_w = left + width - central_x

    def panel(x: int, w: int, title: str) -> None:
        deck.rect(slide, x, top, w, height, f"Diagram {title.casefold()} panel", fill=c.panel)
        tf = deck.frame(
            slide,
            x + Inches(0.15),
            top + Inches(0.08),
            w - Inches(0.3),
            label_h,
            f"Diagram {title}",
        )
        deck.text(tf, [plain_runs(title)], 12, c.muted, bold=True)

    def box(x: int, y: int, w: int, h: int, name: str, what: str, navy: bool = False) -> None:
        shape = deck.rect(
            slide, x, y, w, h, f"Diagram {name}", fill=c.navy if navy else c.white, line=c.navy
        )
        deck.box_text(
            shape,
            [
                (plain_runs(name, bold=True), 14, c.white if navy else c.navy),
                (plain_runs(what), 11, c.line if navy else c.ink_2),
            ],
            inset=Inches(0.08),
        )

    panel(left, site_w, "AT YOUR SITE")
    panel(central_x, central_w, "CENTRAL SERVICE AND PHONES")

    inner_top = top + label_h + Inches(0.15)
    inner_h = height - label_h - Inches(0.3)
    pad = Inches(0.25)
    # cameras, then the site box with its three parts stacked
    cam_w = int(site_w * 0.28)
    cam_h = Inches(1.0)
    cam_y = inner_top + (inner_h - cam_h) // 2
    box(left + pad, cam_y, cam_w, cam_h, "Your cameras", "RTSP sub-stream")
    sb_x = left + pad + cam_w + Inches(0.45)
    sb_w = left + site_w - pad - sb_x
    deck.rect(slide, sb_x, inner_top, sb_w, inner_h, "Diagram site box", line=c.navy)
    tf = deck.frame(
        slide, sb_x + Inches(0.1), inner_top + Inches(0.04), sb_w - Inches(0.2), Inches(0.36),
        "Diagram Site box",
    )  # fmt: skip
    deck.text(tf, [plain_runs("Site box")], 13, c.navy, bold=True)
    deck.arrow(
        slide, left + pad + cam_w + Inches(0.06), cam_y + cam_h // 2, sb_x - Inches(0.06),
        cam_y + cam_h // 2, "Diagram arrow cameras",
    )  # fmt: skip
    parts = [
        ("Frigate", "detection and recording"),
        ("MQTT broker", "events, login required"),
        ("Site agent", "rules, verdicts, outbox"),
    ]
    part_gap = Inches(0.12)
    part_top = inner_top + Inches(0.42)
    part_h = (inner_top + inner_h - Inches(0.12) - part_top - part_gap * 2) // 3
    part_x = sb_x + Inches(0.15)
    part_w = sb_w - Inches(0.3)
    for i, (name, what) in enumerate(parts):
        box(part_x, part_top + i * (part_h + part_gap), part_w, part_h, name, what)

    # central side: the console, the push server, then operators and phones
    cx = central_x + pad
    cw = central_w - 2 * pad
    row_h = (inner_h - 2 * Inches(0.2)) // 3
    console_y = inner_top
    box(cx, console_y, cw, row_h, "Wardline console", "incidents, audit trail", navy=True)
    push_y = console_y + row_h + Inches(0.2)
    box(cx, push_y, cw, row_h, "Push server (ntfy)", "self-hosted, login required")
    people_y = push_y + row_h + Inches(0.2)
    half = (cw - Inches(0.2)) // 2
    box(cx, people_y, half, row_h, "Operators", "browser, after sign-in")
    box(cx + half + Inches(0.2), people_y, half, row_h, "Phone", "push over Tailscale")

    # the one link between the two sides: outbound only, from the site box to the console
    y = console_y + row_h // 2
    deck.arrow(slide, sb_x + sb_w + Inches(0.06), y, cx - Inches(0.06), y, "Diagram arrow outbound")
    tf = deck.frame(
        slide, sb_x + sb_w + Inches(0.1), y + Inches(0.12),
        central_x - sb_x - sb_w - Inches(0.2), Inches(1.2), "Diagram Outbound only",
    )  # fmt: skip
    deck.text(tf, [plain_runs("Outbound only")], 13, c.navy, bold=True, align=PP_ALIGN.CENTER)
    deck.text(
        tf, [plain_runs("incidents, snapshots, clips, heartbeats")], 11, c.ink_2,
        append=True, align=PP_ALIGN.CENTER,
    )  # fmt: skip


DIAGRAMS: dict[str, Callable[[Deck, Slide, int, int, int, int], None]] = {
    "site-flow": site_flow,
    "architecture": architecture,
}
