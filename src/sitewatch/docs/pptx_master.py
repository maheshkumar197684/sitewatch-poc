"""The deck master, generated in code rather than kept as a binary template.

python-pptx starts from a 4:3 default with eleven layouts, Arial bullets and Calibri themes.
``brand_master`` turns that into a 16:9 master with two branded layouts:

- Title Only: the short navy accent rule, a title placeholder, the footer rule, and footer and
  slide-number placeholders, at the positions the deck renderer uses;
- Blank: the footer rule and the footer and slide-number placeholders.

Text styles use the theme fonts, and both themes (the slide master's and the notes master's)
set IBM Plex Sans and the brand colors, so a slide someone adds later in PowerPoint starts in
the brand look.
"""

import importlib
from typing import Any, cast
from xml.sax.saxutils import escape

from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.util import Emu, Inches

from sitewatch.docs.model import Brand
from sitewatch.docs.pptx_kit import (
    FOOTER_H,
    FOOTER_PT,
    FOOTER_TOP,
    FULL_W,
    INSET_Y,
    LANG,
    LAYOUT_BLANK,
    LAYOUT_TITLE_ONLY,
    MARGIN,
    NUMBER_W,
    RULE_H,
    RULE_TOP,
    RULE_W,
    SLIDE_H,
    SLIDE_W,
    TITLE_PT,
    TITLE_TOP,
    bullet_indent,
)

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
FOOTER_RULE_TOP = FOOTER_TOP - Inches(0.04)
TITLE_H = Inches(0.62)
BODY_TOP = Inches(1.6)
BODY_SIZES = (20, 18, 16, 14, 14)  # points, bullet levels 1 to 5


def _hex(color: str) -> str:
    return color.lstrip("#").upper()


def _xfrm(left: int, top: int, width: int, height: int) -> str:
    return (
        f'<a:xfrm><a:off x="{int(left)}" y="{int(top)}"/>'
        f'<a:ext cx="{int(width)}" cy="{int(height)}"/></a:xfrm>'
    )


def _rule(sid: int, name: str, left: int, top: int, width: int, height: int, color: str) -> str:
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="{name}"/><p:cNvSpPr/>'
        f'<p:nvPr userDrawn="1"/></p:nvSpPr><p:spPr>{_xfrm(left, top, width, height)}'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:solidFill><a:srgbClr val="{_hex(color)}"/></a:solidFill><a:ln><a:noFill/></a:ln>'
        "</p:spPr></p:sp>"
    )


def _body_pr(anchor: str = "t") -> str:
    return (
        f'<a:bodyPr vert="horz" wrap="square" lIns="0" tIns="{INSET_Y}" rIns="0"'
        f' bIns="{INSET_Y}" rtlCol="0" anchor="{anchor}"><a:noAutofit/></a:bodyPr>'
    )


def _ph(
    sid: int, name: str, ph: str, box: tuple[int, int, int, int], text: str, body_pr: str = ""
) -> str:
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="{name}"/><p:cNvSpPr>'
        f'<a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr>{ph}</p:nvPr></p:nvSpPr>'
        f"<p:spPr>{_xfrm(*box)}</p:spPr><p:txBody>{body_pr or '<a:bodyPr/>'}<a:lstStyle/>"
        f"<a:p>{text}</a:p></p:txBody></p:sp>"
    )


def _run(text: str) -> str:
    return f'<a:r><a:rPr lang="{LANG}"/><a:t>{escape(text)}</a:t></a:r>'


_NUMBER_FIELD = (
    '<a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum">'
    f'<a:rPr lang="{LANG}"/><a:t>‹#›</a:t></a:fld>'
)

TITLE_BOX = (MARGIN, TITLE_TOP, FULL_W, TITLE_H)
FOOTER_BOX = (MARGIN, FOOTER_TOP, FULL_W - NUMBER_W, FOOTER_H)
NUMBER_BOX = (MARGIN + FULL_W - NUMBER_W, FOOTER_TOP, NUMBER_W, FOOTER_H)


def _footer_shapes(first_id: int, footer: str) -> str:
    return (
        _ph(first_id, "Footer", '<p:ph type="ftr" sz="quarter" idx="11"/>', FOOTER_BOX,
            _run(footer))
        + _ph(first_id + 1, "Slide number", '<p:ph type="sldNum" sz="quarter" idx="12"/>',
              NUMBER_BOX, _NUMBER_FIELD)
    )  # fmt: skip


def _tree(shapes: str) -> Any:
    tree: Any = cast(Any, parse_xml)(
        f'<p:spTree {nsdecls("a", "p")}><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
        '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/>'
        '<a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm>'
        f"</p:grpSpPr>{shapes}</p:spTree>"
    )
    return tree


def _replace_tree(element: Any, shapes: str) -> None:
    c_sld = element.find(qn("p:cSld"))
    old = c_sld.find(qn("p:spTree"))
    old.addprevious(_tree(shapes))
    c_sld.remove(old)


def _def_rpr(size: float, color: str, font: str, bold: bool = False) -> str:
    b = ' b="1"' if bold else ""
    return (
        f'<a:defRPr sz="{int(size * 100)}"{b} kern="1200"><a:solidFill>'
        f'<a:srgbClr val="{_hex(color)}"/></a:solidFill><a:latin typeface="+{font}-lt"/>'
        f'<a:ea typeface="+{font}-ea"/><a:cs typeface="+{font}-cs"/></a:defRPr>'
    )


def _tx_styles(brand: Brand) -> Any:
    c = brand.colors
    body = ""
    for level, size in enumerate(BODY_SIZES, 1):
        indent = bullet_indent(size)
        mar = indent * level
        body += (
            f'<a:lvl{level}pPr marL="{mar}" indent="{-indent}" algn="l" rtl="0">'
            '<a:spcBef><a:spcPts val="0"/></a:spcBef><a:spcAft><a:spcPts val="1000"/></a:spcAft>'
            f'<a:buClr><a:srgbClr val="{_hex(c.navy)}"/></a:buClr><a:buChar char="•"/>'
            f"{_def_rpr(size, c.ink, 'mn')}</a:lvl{level}pPr>"
        )
    styles: Any = cast(Any, parse_xml)(
        f'<p:txStyles {nsdecls("a", "p")}><p:titleStyle><a:lvl1pPr algn="l" rtl="0">'
        '<a:spcBef><a:spcPts val="0"/></a:spcBef><a:buNone/>'
        f"{_def_rpr(TITLE_PT, c.navy, 'mj', bold=True)}</a:lvl1pPr></p:titleStyle>"
        f'<p:bodyStyle>{body}</p:bodyStyle><p:otherStyle><a:lvl1pPr algn="l" rtl="0">'
        f"{_def_rpr(FOOTER_PT, c.muted, 'mn')}</a:lvl1pPr></p:otherStyle></p:txStyles>"
    )
    return styles


def _master(prs: Any, brand: Brand) -> None:
    master: Any = prs.slide_master.element
    footer_pr = _body_pr()
    shapes = (
        _ph(2, "Title", '<p:ph type="title"/>', TITLE_BOX, _run("Click to add title"), _body_pr())
        + _ph(3, "Text", '<p:ph type="body" idx="1"/>',
              (MARGIN, BODY_TOP, FULL_W, FOOTER_RULE_TOP - BODY_TOP - Inches(0.2)),
              _run("Click to add text"), _body_pr())
        + _ph(4, "Footer", '<p:ph type="ftr" sz="quarter" idx="3"/>', FOOTER_BOX, "", footer_pr)
        + _ph(5, "Slide number", '<p:ph type="sldNum" sz="quarter" idx="4"/>', NUMBER_BOX,
              _NUMBER_FIELD, footer_pr)
    )  # fmt: skip
    _replace_tree(master, shapes)
    old = master.find(qn("p:txStyles"))
    old.addprevious(_tx_styles(brand))
    master.remove(old)
    # the slide-number placeholder is right-aligned
    for sp in master.iter(qn("p:sp")):
        ph = sp.find(f".//{qn('p:ph')}")
        if ph is not None and ph.get("type") == "sldNum":
            sp.find(qn("p:txBody")).find(qn("a:p")).insert(
                0, parse_xml(f'<a:pPr {nsdecls("a")} algn="r"/>')
            )


def _layouts(prs: Any, brand: Brand, footer: str) -> None:
    keep = {LAYOUT_TITLE_ONLY, LAYOUT_BLANK}  # in this order in the default master
    for layout in list(prs.slide_layouts):
        if layout.name not in keep:
            prs.slide_layouts.remove(layout)
    c = brand.colors
    footer_rule = _rule(3, "Footer rule", MARGIN, FOOTER_RULE_TOP, FULL_W, Emu(9525), c.line)
    for layout in prs.slide_layouts:
        if layout.name == LAYOUT_TITLE_ONLY:
            shapes = (
                _rule(2, "Accent rule", MARGIN, RULE_TOP, RULE_W, RULE_H, c.navy)
                + footer_rule
                + _ph(4, "Title", '<p:ph type="title"/>', TITLE_BOX, _run("Click to add title"))
                + _footer_shapes(5, footer)
            )
        else:
            shapes = footer_rule + _footer_shapes(4, footer)
        _replace_tree(layout.element, shapes)


def _theme(part: Any, brand: Brand) -> None:
    """Theme fonts IBM Plex Sans and theme colors from the brand, in one theme part."""
    etree: Any = importlib.import_module("lxml.etree")  # untyped; python-pptx depends on it
    # the notes master's theme is an XML part (edit its element), the slide master's a blob
    xml_part = hasattr(part, "_element")
    root: Any = part._element if xml_part else etree.fromstring(part.blob)
    c = brand.colors
    scheme = {
        "dk1": c.ink,
        "lt1": c.white,
        "dk2": c.navy,
        "lt2": c.panel,
        "accent1": c.navy,
        "accent2": c.ink_2,
        "accent3": c.muted,
        "accent4": c.line,
        "accent5": c.panel,
        "accent6": c.alert_red,
        "hlink": c.navy,
        "folHlink": c.muted,
    }
    clr: Any = root.find(f".//{{{_A}}}clrScheme")
    assert clr is not None
    clr.set("name", brand.product)
    for tag, value in scheme.items():
        slot: Any = clr.find(f"{{{_A}}}{tag}")
        assert slot is not None
        for child in list(slot):
            slot.remove(child)
        etree.SubElement(slot, f"{{{_A}}}srgbClr", val=_hex(value))
    fonts: Any = root.find(f".//{{{_A}}}fontScheme")
    assert fonts is not None
    fonts.set("name", brand.product)
    for tag in ("majorFont", "minorFont"):
        latin: Any = fonts.find(f"{{{_A}}}{tag}/{{{_A}}}latin")
        assert latin is not None
        latin.set("typeface", brand.font.family)
    if not xml_part:
        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def brand_master(prs: Any, brand: Brand, footer: str = "") -> None:
    """16:9 slide size, the branded master and layouts, and both themes branded."""
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H
    size: Any = prs.element.find(qn("p:sldSz"))
    size.attrib.pop("type", None)  # the default says screen4x3
    _master(prs, brand)
    _layouts(prs, brand, footer)
    _theme(prs.slide_master.part.part_related_by(RT.THEME), brand)
    _theme(prs.notes_master.part.part_related_by(RT.THEME), brand)
