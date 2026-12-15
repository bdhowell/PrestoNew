"""Section-specific selection and safe persistence of poster source graphics.

This module provides utilities for assessing image complexity and legibility,
generating QR codes, and handling additional information QR sections in poster
content."""

import base64
import html
import math
import os
import re
from urllib.parse import urlsplit
from uuid import uuid4

import cv2
from lxml import etree
from lxml import html as dom

import content
import elucidation
import source_processing as processing
from content import GraphicSource

GRAPHIC_TYPES = ("svg", "png", "jpg", "jpeg", "gif", "tables", "math")
GRAPHICS_SAFE_DPI = 150
MATH_SECTIONS = frozenset({"abstract", "introduction", "conclusion"})
ASSESSED_SECTIONS = frozenset({"materials and methods", "results"})
RATINGS = ("none", "weakly", "somewhat", "significantly", "highly", "definitively")
PLACEMENTS = frozenset({"left", "center", "right"})


def complexity_threshold() -> float:
    try:
        threshold = float(os.environ.get("IMAGE_COMPLEXITY_THRESHOLD", "0.5"))
    except ValueError as error:
        raise ValueError("Image complexity settings must be numbers.") from error
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("IMAGE_COMPLEXITY_THRESHOLD must be between 0 and 1.")
    return threshold


def legibility_threshold() -> float:
    try:
        threshold = float(os.environ.get("DIAGRAM_LEGIBILITY_THRESHOLD", "0.95"))
    except ValueError as error:
        raise ValueError("Diagram legibility settings must be numbers.") from error
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("DIAGRAM_LEGIBILITY_THRESHOLD must be between 0 and 1.")
    return threshold


def image_complexity(
    data: bytes, *, dpi: float | None = None, physical_width_mm: float | None = None,
) -> dict[str, float | bool]:
    """Score a raster image with blurred Canny edge density and an area penalty."""
    threshold = complexity_threshold()
    score = processing.image_complexity_score(data, dpi=dpi, physical_width_mm=physical_width_mm)
    return {"score": score, "threshold": threshold, "too_complex": score > threshold}


def image_legibility(
    data: bytes, mimetype: str, *, dpi: float | None = None, physical_width_mm: float | None = None,
) -> dict[str, float | bool]:
    """Score an image's legibility and compare it with the poster threshold."""
    threshold = legibility_threshold()
    score = processing.image_legibility_score(data, mimetype, dpi=dpi, physical_width_mm=physical_width_mm)
    return {"score": score, "threshold": threshold, "below_threshold": score < threshold}


def qr_png(url: str) -> bytes:
    """Generate a QR code locally without fetching the submitted URL."""
    if not isinstance(url, str) or not url or len(url) > 2048 or not url.isprintable():
        raise ValueError("Enter a valid HTTP or HTTPS URL of at most 2048 characters.")
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError
        if any(character.isspace() for character in url):
            raise ValueError
        _ = parts.port # Access the port to trigger ValueError if invalid (.port is a property getter)
    except ValueError:
        raise ValueError("Enter a valid HTTP or HTTPS URL of at most 2048 characters.") from None
    return encode_qr_png(url)


def encode_qr_png(value: str) -> bytes:
    try:
        matrix = cv2.QRCodeEncoder.create().encode(value)
        matrix = cv2.copyMakeBorder(matrix, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
        matrix = cv2.resize(matrix, None, fx=16, fy=16, interpolation=cv2.INTER_NEAREST)
        success, encoded = cv2.imencode(".png", matrix)
    except cv2.error as error:
        raise ValueError("The content is too long to encode as a QR code.") from error
    if not success:
        raise ValueError("The QR code could not be generated.")
    return encoded.tobytes()


def additional_information_qr(value: str) -> str:
    """Render a QR image for the visible content of the dedicated review section."""
    root = dom.fragment_fromstring(value, create_parent="div")
    if (
        len(root)
        and root[0].tag in ("h2", "h3")
        and root[0].text_content().strip() == "(Additional Information QR code)"
    ):
        root[0].drop_tree()
    for node in root.iterdescendants():
        if node.tag in ("p", "div", "li", "h2", "h3", "ul", "ol"):
            node.text = "\n" + (node.text or "")
            node.tail = "\n" + (node.tail or "")
        elif node.tag == "br":
            node.tail = "\n" + (node.tail or "")
    text = root.text_content().strip()
    if not text:
        return ""
    image = base64.b64encode(encode_qr_png(text)).decode("ascii")
    return (
        '<div class="additional-information-qr" contenteditable="false">'
        f'<img src="data:image/png;base64,{image}" alt="QR code for additional information" '
        'draggable="false"></div>'
    )


def replace_qr(section_html: str, sid: int) -> str:
    """Replace only the QR graphic, retaining surrounding section content."""
    root, nodes = _graphic_nodes(clean_section(section_html))
    replacement = (
        f'<span class="graphic" contenteditable="false" draggable="true" data-sid="{sid}" '
        f'data-type="qrcode" data-placement="center" data-width="240" style="width:240px">'
        f'<img src="/layout/source?sid={sid}" alt="QR code" draggable="false"></span>'
    )
    qr_nodes = [node for node in nodes if node.get("data-type") == "qrcode"]
    if qr_nodes:
        first = qr_nodes[0]
        parent = first.getparent()
        if parent is None:
            raise ValueError("A QR graphic must be inside a section.")
        marker = dom.fragment_fromstring(replacement, create_parent=False)
        marker.tail = first.tail
        parent.replace(first, marker)
        for node in qr_nodes[1:]:
            _remove_element(node)
    else:
        root.append(dom.fragment_fromstring(replacement, create_parent=False))
    value = (root.text or "") + "".join(
        etree.tostring(child, encoding="unicode", method="html") for child in root
    )
    return value


def _graphic_nodes(value: str) -> tuple[etree._Element, list[etree._Element]]:
    root = dom.fragment_fromstring(value, create_parent=True)
    nodes = root.xpath('.//span[contains(concat(" ", normalize-space(@class), " "), " graphic ")]')
    return root, nodes


def _remove_element(node: etree._Element) -> None:
    parent = node.getparent()
    if parent is None:
        return
    previous = node.getprevious()
    tail = node.tail
    parent.remove(node)
    if tail:
        if previous is None:
            parent.text = (parent.text or "") + tail
        else:
            previous.tail = (previous.tail or "") + tail


def graphic_ids(value: str) -> set[int]:
    _, nodes = _graphic_nodes(value)
    ids = set()
    for node in nodes:
        sid = node.get("data-sid", "")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", sid):
            raise ValueError("A graphic has an invalid source ID.")
        ids.add(int(sid))
    return ids


def clean_section(
    value: str, *, sources: list[GraphicSource] | None = None, section: str | None = None,
) -> str:
    """Keep only constrained graphic markers while applying the normal HTML sanitizer."""
    root, nodes = _graphic_nodes(value)
    if not nodes:
        return elucidation.clean_html(value)
    allowed = None
    if sources is not None:
        if section == "additional information":
            allowed = {item.sid: item for item in sources if item.kind == "qrcode"}
        elif section not in MATH_SECTIONS | ASSESSED_SECTIONS:
            raise ValueError("Graphics are not available for this section.")
        else:
            types = ("math",) if section in MATH_SECTIONS else GRAPHIC_TYPES
            allowed = {
                item.sid: item for item in sources
                if item.kind != "qrcode" and item.type in types
            }
    replacements: dict[str, str] = {}
    for node in nodes:
        if node.getparent() is None or any(parent in nodes for parent in node.iterancestors()):
            raise ValueError("Nested graphics are not supported.")
        sid = node.get("data-sid", "")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", sid):
            raise ValueError("A graphic has an invalid source ID.")
        source = allowed.get(int(sid)) if allowed is not None else None
        if allowed is not None and source is None:
            raise ValueError("This graphic is not available for this poster section.")
        kind = ("qrcode" if source.kind == "qrcode" else source.type) if source is not None else node.get("data-type")
        if kind not in (*GRAPHIC_TYPES, "qrcode"):
            raise ValueError("A graphic has an invalid type.")
        placement = node.get("data-placement", "center")
        if placement not in PLACEMENTS:
            raise ValueError("A graphic has an invalid placement.")
        width = node.get("data-width", "240")
        height = node.get("data-height", "")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", width) or int(width) > 10000:
            raise ValueError("A graphic has an invalid width.")
        if height and (not re.fullmatch(r"[1-9][0-9]{0,4}", height) or int(height) > 10000):
            raise ValueError("A graphic has an invalid height.")
        math_font_size = node.get("data-math-font-size", "") if kind == "math" else ""
        if math_font_size and (
            not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,6})?", math_font_size)
            or not 0 < float(math_font_size) <= 10000
        ):
            raise ValueError("A math graphic has an invalid font size.")
        style = f"width:{width}px" + (f";height:{height}px" if height else "")
        if math_font_size:
            style += f";font-size:{math_font_size}px"
        if kind == "math":
            expressions = source.math_expressions if source is not None else [
                child.text_content() for child in node.xpath('./span[@class="graphic-math"]')
            ]
            if source is not None:
                expressions = [rf"\[{expression}\]" for expression in expressions]
            body = "".join(
                f'<span class="graphic-math">{html.escape(expression)}</span>'
                for expression in expressions
            )
        else:
            label = source.filename if source is not None else (
                node.xpath("./img/@alt") or ["Poster graphic"]
            )[0]
            body = f'<img src="/layout/source?sid={sid}" alt="{html.escape(label, quote=True)}" draggable="false">'
        marker = f"POSTERGRAPHIC{uuid4().hex}TOKEN"
        replacements[marker] = (
            f'<span class="graphic" contenteditable="false" draggable="true" data-sid="{sid}" '
            f'data-type="{kind}" data-placement="{placement}" data-width="{width}"'
            + (f' data-height="{height}"' if height else "")
            + (f' data-math-font-size="{math_font_size}"' if math_font_size else "")
            + f' style="{style}">{body}</span>'
        )
        placeholder = etree.Element("span")
        placeholder.text = marker
        placeholder.tail = node.tail
        parent = node.getparent()
        if parent is None:
            raise ValueError("A graphic must be inside a section.")
        parent.replace(node, placeholder)
    serialized = (root.text or "") + "".join(
        etree.tostring(child, encoding="unicode", method="html") for child in root
    )
    result = elucidation.clean_html(serialized)
    for marker, markup in replacements.items():
        result = result.replace(f"&lt;span&gt;{marker}&lt;/span&gt;", markup)
    return result


async def embed_sources(rendered: str, uid: int, pid: int) -> str:
    """Embed owner-scoped graphic bytes for browser renders without a session."""
    document = dom.document_fromstring(rendered)
    images = document.xpath(
        '//span[contains(concat(" ", normalize-space(@class), " "), " graphic ")]/img'
    )
    if not images:
        return rendered
    assets: dict[int, str] = {}
    for image in images:
        match = re.fullmatch(r"/layout/source\?sid=([1-9][0-9]{0,9})", image.get("src", ""))
        if match is None:
            raise ValueError("A poster graphic has an invalid source.")
        sid = int(match.group(1))
        if sid not in assets:
            result = await content.store().graphic_source(uid, pid, sid)
            if result is None:
                raise ValueError("A poster graphic source is unavailable.")
            data, mimetype = result
            assets[sid] = f"data:{mimetype};base64,{base64.b64encode(data).decode('ascii')}"
        image.set("src", assets[sid])
    return etree.tostring(document, encoding="unicode", method="html", doctype="<!DOCTYPE html>")


def suitable_graphics(section: str, graphics: list[GraphicSource]) -> list[GraphicSource]:
    """Return insertable source types in the review panel's order."""
    if section in MATH_SECTIONS:
        return [
            graphic for graphic in graphics
            if graphic.type == "math" and graphic.kind != "qrcode"
        ]
    if section not in ASSESSED_SECTIONS:
        raise ValueError("Graphics are not available for this section.")

    candidates = [
        graphic for graphic in graphics
        if (
            graphic.type in GRAPHIC_TYPES
            and graphic.kind != "qrcode"
            and any(
                graphic.assessments.get(assessed_section, {}).get("rating")
                in RATINGS[RATINGS.index("significantly"):]
                for assessed_section in ASSESSED_SECTIONS
            )
        )
    ]

    def order(graphic: GraphicSource) -> tuple[int, int]:
        assessment = graphic.assessments.get(section, {})
        rating = assessment.get("rating")
        rank = RATINGS.index(rating) if isinstance(rating, str) and rating in RATINGS else -1
        return GRAPHIC_TYPES.index(graphic.type), -rank

    return sorted(candidates, key=order)
