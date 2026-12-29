"""Routes for viewing and editing the selected poster layout."""

import html
import json
import logging
import math
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from lxml import etree
from lxml import html as dom
from playwright.async_api import Error as PlaywrightError
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

import common
import content
import editing
import graphics
import identity
import posters
from common import clean_response
from poster_rendering import balance_header_widths
from routers import wikkit
from routers.content import STORAGE_ERRORS
from routers.wikkit import read_json, render_page, templates
from wikkit import Chatbot

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/layout", tags=["layout"])
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
MAX_PROFILE_VALIDATION_INTERVAL = 2_147_483_647
SCALE = {"cm": 1.0, "mm": 0.1, "in": 2.54}
ALIASES = {
    "methods": "materials and methods", "conclusions": "conclusion",
    "citations": "literature cited", "information": "additional information",
}
SECTION_WHICH = frozenset({
    "title", "abstract", "introduction", "materials and methods", "results",
    "conclusion", "qrcode", "literature cited", "additional information",
    "acknowledgements",
})
MANUAL_ADJUSTMENT_SECTIONS = {
    "literature cited": "Literature Cited",
    "acknowledgements": "Acknowledgements",
    "additional information": "Additional Information",
}

PREVIEW_SIZES = {"landscape": (48, 36), "portrait": (36, 48), "square": (48, 48)}
PREVIEW_SECTIONS = [
    ("title", "Your Poster Title Appears Here"),
    ("abstract", (
        "<p>Summarize the question, approach, key findings, and conclusions of your work.</p>"
    )),
    ("introduction", (
        "<p>Introduce the problem, summarize what is already known, and explain why the "
        "question matters to your audience.</p>"
        "<p>Close with the hypothesis or objective that the rest of the poster addresses.</p>"
    )),
    ("materials and methods", (
        "<p>Describe how the work was carried out, in enough detail to be understood at a glance.</p>"
        "<ul><li>Study design and setting</li><li>Participants or samples</li>"
        "<li>Measurements and instruments</li><li>Statistical analysis</li></ul>"
    )),
    ("results", (
        "<p>Present the most important findings first, supported by figures and tables.</p>"
        "<ul><li>The primary outcome and its size</li><li>Secondary outcomes</li>"
        "<li>Unexpected observations</li></ul>"
        "<p>Keep the text brief so that your graphics have room to tell the story.</p>"
    )),
    ("conclusion", (
        "<p>State what the findings mean and how they answer the original question.</p>"
        "<p>Note the main limitations and the next steps.</p>"
    )),
    ("literature cited", "<p>Author A, Author B. Title of the article. Journal. Year.</p>"),
    ("acknowledgements", "<p>Thank your funders, collaborators, and advisors.</p>"),
    ("additional information", "<p>Share contact details and links to further reading.</p>"),
]
PREVIEW_AUTHORS = [
    ("First Author", "Institution"), ("Second Author", "Institution"), ("Third Author", "Institution"),
]
PREVIEW_SCRIPTS = frozenset({
    "/static/javascript/layout-zoom.js",
    "/static/javascript/layout-authors.js",
    "/static/javascript/layout-geometry.js",
    "/static/javascript/layout-resize.js",
    "/static/javascript/mathjax.js",
    "https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-chtml.js",
})
PREVIEW_STYLE = """
        body > .basic-menu, #controls { display: none !important; }
        #poster-content {
            --primary: var(--palette-color);
            --complementary-background: oklch(from var(--primary) l c calc(h + 180));
            --complementary-foreground: contrast-color(var(--primary));
            background-color: var(--complementary-background);
        }
        #title, #authors { color: var(--complementary-foreground); }
        #title { text-wrap: balance; }
        .layout .section > .header {
            font-size: 2.4em;
            line-height: 1.15;
            white-space: normal;
            word-break: normal;
            overflow-wrap: break-word;
            hyphens: manual;
        }
    """
SYLLABLES = {
    "Abstract": "Ab-stract",
    "Introduction": "In-tro-duc-tion",
    "Materials": "Ma-te-ri-als",
    "Methods": "Meth-ods",
    "Results": "Re-sults",
    "Conclusion": "Con-clu-sion",
    "Conclusions": "Con-clu-sions",
    "Literature": "Lit-er-a-ture",
    "Cited": "Cit-ed",
    "Acknowledgements": "Ac-knowl-edge-ments",
    "Additional": "Ad-di-tion-al",
    "Information": "In-for-ma-tion",
}
# Filled at server start-up, keyed by (template, orientation).
template_previews: dict[tuple[str, str], str] = {}


def manual_adjustment_message(which: str) -> str:
    label = MANUAL_ADJUSTMENT_SECTIONS[which]
    return f"I&rsquo;m sorry, {{{{user.username}}}}, you have to adjust {label} yourself."


def uid_for(request: HTTPConnection) -> int:
    uid = getattr(request.state, "user_id", None)
    if type(uid) is not int:
        raise HTTPException(401, "Please sign in to access your poster.")
    return uid


def profile_validation_interval() -> int:
    value = int(os.environ.get("PROFILE_VALIDATION_INTERVAL", '300'))
    if not 0 <= value <= MAX_PROFILE_VALIDATION_INTERVAL:
        raise ValueError(
            f"PROFILE_VALIDATION_INTERVAL must be between 0 and {MAX_PROFILE_VALIDATION_INTERVAL} milliseconds"
        )
    return value


async def owned(request: HTTPConnection, pid: int | None = None, *, draft: bool = False) -> posters.Poster:
    uid = uid_for(request)
    session = identity.session(request)
    selected = pid if pid is not None else (session.get("poster_id") if session is not None else None)
    if type(selected) is not int:
        raise HTTPException(409, "Please create or open a poster first.")
    poster = await posters.store().get(uid, selected)
    if poster is None:
        raise HTTPException(404, "Poster not found")
    if draft and poster.purchased:
        raise HTTPException(409, "Purchased posters cannot be edited.")
    if draft:
        if not poster.editor:
            raise HTTPException(403, "You have view-only access to this poster.")
        await editing.require(request, poster.pid, uid)
    return poster


def append_html(element: etree._Element, value: str) -> None:
    for fragment in dom.fragments_fromstring(value):
        if isinstance(fragment, str):
            if len(element):
                element[-1].tail = (element[-1].tail or "") + fragment
            else:
                element.text = (element.text or "") + fragment
        else:
            element.append(fragment)


def horizontal_resize_groups(document: etree._Element) -> dict[str, int]:
    groups: dict[str, int] = {}
    for pane in document.xpath('//*[@data-sections]'):
        if "horizontal" not in pane.get("class", "").split():
            continue
        sections = [
            [item.strip() for item in group.split("|") if item.strip()]
            for group in pane.get("data-sections", "").split(",") if group.strip()
        ]
        if len(sections) > 1:
            groups[pane.attrib["id"]] = len(sections)
        for items in sections:
            if len(items) > 1:
                groups[f"{'-'.join(items)}-parent"] = len(items)
    return groups


def vertical_resize_boundaries(document: etree._Element) -> set[str]:
    boundaries: set[str] = set()
    for pane in document.xpath('//*[@id="layout"]/*[@data-sections]'):
        if "horizontal" in pane.get("class", "").split():
            continue
        groups = [
            [item.strip() for item in group.split("|") if item.strip()]
            for group in pane.get("data-sections", "").split(",")
        ]
        groups = [items for items in groups if items]
        boundaries.update(
            items[0] if len(items) == 1 else f"{'-'.join(items)}-parent"
            for items in groups[:-1]
        )
    return boundaries


def geometry_matches_layout(document: etree._Element, geometry: posters.LayoutGeometry) -> bool:
    panes = document.xpath('//*[@id="layout"]/*[@data-sections]')
    expected: dict[str, dict[str, int]] = {"vertical": {}, "horizontal": {}}
    for pane in panes:
        classes = pane.get("class", "").split()
        direction = "horizontal" if "horizontal" in classes else "vertical"
        groups = [group.split("|") for group in pane.get("data-sections", "").split(",")]
        expected[direction][pane.attrib["id"]] = len(groups)
        for items in groups:
            if len(items) > 1:
                parent_direction = "vertical" if "vertical" in classes else "horizontal"
                expected[parent_direction][f"{'-'.join(items)}-parent"] = len(items)
    bottom_panes = [pane for pane in panes if "horizontal" in pane.get("class", "").split()]
    return (
        len(geometry.columns) == len(panes) - len(bottom_panes)
        and len(geometry.rows) == (2 if bottom_panes else 1)
        and all(
            {key: len(shares) for key, shares in getattr(geometry, direction).items()} == groups
            for direction, groups in expected.items()
        )
    )


async def layout(
    template: str, pid: int, *, uid: int, request: Request | None = None,
    read_only: bool = False,
) -> str:
    """Render a fresh template, using the trusted owner's ID for all database reads."""
    if template not in posters.TEMPLATES:
        raise ValueError("Unknown poster template")
    poster = await posters.store().get(uid, pid)
    if poster is None:
        raise HTTPException(404, "Poster not found")
    sections, authors = await posters.store().content(uid, pid)
    aliases = await posters.store().section_aliases(uid, pid)
    if request is None:
        request = Request({"type": "http", "headers": [], "state": {"user_id": uid}})
    document = layout_document(
        template, poster, sections, authors, aliases, request=request, read_only=read_only,
    )
    rendered = etree.tostring(document, method="html", encoding="unicode", doctype="<!DOCTYPE html>")
    widths = await balance_header_widths(rendered, poster.inches[0] * 96)
    for selector, percentage in widths.items():
        element = document.get_element_by_id(selector.removeprefix("#"))
        element.set("style", f"width: {percentage:.6f}%")
    return etree.tostring(document, method="html", encoding="unicode", doctype="<!DOCTYPE html>")


def layout_document(
    template: str, poster: posters.Poster, sections: list[tuple[str, str]],
    authors: list[tuple[str, str | None]], aliases: dict[str, str], *,
    request: Request, read_only: bool,
) -> dom.HtmlElement:
    """Build a template's markup from already loaded poster content."""
    pid = poster.pid
    values = {which: graphics.clean_section(value) for which, value in sections}
    try:
        additional_information_qr = graphics.additional_information_qr(
            values.get("qrcode", ""),
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    values["authors"] = ", ".join(
        '<span class="poster-author">'
        + html.escape(name).replace(" ", "&nbsp;")
        + (f"&nbsp;({html.escape(affiliation)})" if affiliation else "")
        + "</span>"
        for name, affiliation in authors
    )
    values["author"] = values["authors"]
    raw = templates.env.get_template(f"layouts/{template}.html").render(
        request=request, poster=poster, layout_template=template, read_only=read_only,
        user_name=(
            (getattr(request.state, "user", None) or {}).get("user-name")
            or identity.DEFAULT_NAME
        ),
        theme=posters.theme_classes(poster.theme, poster.theme_settings),
        fonts=poster.fonts if poster.fonts in posters.installed_fonts() else "",
        themes=posters.installed_themes(),
        theme_options=posters.THEME_PICKER_COLORS,
        font_sets=posters.installed_fonts(),
    )
    document = dom.document_fromstring(raw)
    sizing = posters.LayoutSizing.model_validate((poster.layout_settings or {}).get(template, {}))
    layout_element = document.get_element_by_id("layout")
    layout_element.set("data-resize-settings", sizing.model_dump_json())
    layout_element.set("data-pid", str(pid))
    layout_element.set("data-purchased", "true" if poster.purchased else "false")
    layout_element.set("data-template", template)
    layout_element.set("data-graphics-safe-dpi", str(graphics.GRAPHICS_SAFE_DPI))
    layout_element.set("data-profile-validation-interval", str(profile_validation_interval()))
    stored_geometry = (poster.layout_geometry or {}).get(template)
    geometry = (
        posters.LayoutGeometry.model_validate(stored_geometry)
        if stored_geometry is not None else None
    )
    layout_element.set("data-initial-geometry", (
        geometry.model_dump_json()
        if geometry is not None and geometry_matches_layout(document, geometry) else "null"
    ))
    if poster.logo:
        logo = document.get_element_by_id("logo")
        etree.SubElement(logo, "img", src=f"/layout/logo?pid={pid}", alt="Poster logo")
    for pane in document.xpath('//*[@data-sections or @data-section]'):
        groups = pane.get("data-sections", pane.get("data-section", "")).split(",")
        for group in groups:
            items: list[str] = [item.strip() for item in group.split("|") if item.strip()]
            if not items:
                continue
            parent = pane
            vertical = "vertical" in pane.get("class", "").split()
            if len(items) > 1:
                parent = etree.SubElement(
                    pane, "div", id=f"{'-'.join(items)}-parent",
                    attrib={"class": "section-parent vertical" if vertical else "section-parent"},
                )
            for item in items:
                which = ALIASES.get(item, item)
                value = values.get(which, "")
                if item in ("title", "author", "authors"):
                    append_html(parent, value)
                    continue
                section = etree.SubElement(
                    parent, "div", id=item,
                    attrib={"class": "section vertical" if vertical else "section"},
                )
                if which in MANUAL_ADJUSTMENT_SECTIONS:
                    section.set("data-manual-adjustment", html.unescape(
                        manual_adjustment_message(which).replace(
                            "{{user.username}}", identity.display_name(request),
                        )
                    ))
                if which == "qrcode":
                    heading = etree.SubElement(section, "div", attrib={"class": "header"})
                    heading.text = "(Additional Information QR code)"
                else:
                    heading = etree.SubElement(section, "div", attrib={
                        "class": "header", "contenteditable": "plaintext-only",
                        "role": "textbox", "aria-label": "Section name",
                        "title": "Edit section name",
                        "data-section-alias": which,
                    })
                    heading.text = aliases.get(which) or {
                        "methods": "Materials and Methods",
                        "citations": "Literature Cited",
                        "information": "Additional Information",
                    }.get(item, item.title())
                if which == "additional information" and additional_information_qr:
                    append_html(section, additional_information_qr)
                body = etree.SubElement(
                    section, "div", attrib={
                        "class": "content",
                        "contenteditable": "true",
                        "data-section": which,
                    },
                )
                append_html(body, value)
                # Elucidation stores its own heading; the layout supplies it instead.
                if len(body) and body[0].tag in ("h2", "h3"):
                    body.text = (body.text or "") + (body[0].tail or "")
                    body.remove(body[0])
    width, height = poster.inches
    canvas = document.get_element_by_id("poster-canvas")
    canvas.set("style", (
        f"width: {width * 96:.6f}px; height: {height * 96:.6f}px; "
        f"--poster-font-scale: {poster.font_scale:.9f}; "
        + "; ".join(f"--{target}-font-scale: {value:g}" for target, value in poster.font_sizes.model_dump().items())
    ))
    if not read_only:
        font_controls = document.get_element_by_id("font-size-controls")
        font_controls.set("data-pid", str(pid))
        font_controls.set("data-sizing", poster.font_sizes.model_dump_json())
    if read_only or poster.purchased:
        for element in document.xpath('//*[@contenteditable]'):
            element.set("contenteditable", "false")
    return document


def render_template_preview(template: str, orientation: str) -> str:
    """Render a template with sample content at a standard size for the orientation."""
    width, height = PREVIEW_SIZES[orientation]
    poster = posters.Poster(
        0, "Sample poster", None, width, height, template, None, False, None, units="in",
    )
    document = layout_document(
        template, poster, PREVIEW_SECTIONS, PREVIEW_AUTHORS, {},
        request=Request({"type": "http", "headers": [], "state": {}}), read_only=True,
    )
    for heading in document.xpath(
        '//*[@id="layout"]//*[contains(concat(" ", normalize-space(@class), " "), " section ")]'
        '/*[contains(concat(" ", normalize-space(@class), " "), " header ")]'
    ):
        heading.text = re.sub(
            r"[A-Za-z]+",
            lambda word: SYLLABLES.get(word[0], word[0]).replace("-", "\u00ad"),
            heading.text or "",
        )
    for script in document.xpath("//script"):
        if script.get("src") not in PREVIEW_SCRIPTS:
            script.getparent().remove(script)
    head = document.find("head")
    if head is None:
        raise RuntimeError("Rendered template preview has no document head.")
    etree.SubElement(head, "style").text = PREVIEW_STYLE
    return etree.tostring(document, method="html", encoding="unicode", doctype="<!DOCTYPE html>")


def prepare_template_previews() -> None:
    """Render every supported preview once, so that requests only read them from memory."""
    template_previews.update({
        (template, orientation): render_template_preview(template, orientation)
        for template, orientations in posters.TEMPLATES.items()
        for orientation in orientations
    })


@router.get("")
async def layout_home() -> RedirectResponse:
    return RedirectResponse("/layout/layout", status_code=303)


@router.get("/edit")
@router.get("/layout")
async def edit_layout(
    request: Request, pid: int | None = Query(default=None),
) -> Response:
    uid = getattr(request.state, "user_id", None)
    if type(uid) is not int:
        return RedirectResponse("/account/signin", status_code=303)

    session = identity.session(request)
    selected_pid = pid if pid is not None else (
        session.get("poster_id") if session is not None else None
    )
    if type(selected_pid) is not int:
        return RedirectResponse("/posters/list", status_code=303)

    try:
        poster = await posters.store().get(uid, selected_pid)
    except psycopg.Error:
        logger.exception("Could not load poster layout for poster %s", selected_pid)
        raise HTTPException(503, "Your poster could not be loaded.") from None
    if poster is None:
        if pid is not None:
            raise HTTPException(404, "Poster not found")
        return RedirectResponse("/posters/list", status_code=303)
    if not poster.editor or (poster.purchased and not poster.owner):
        return RedirectResponse(f"/posters/view?pid={poster.pid}", status_code=303)
    if not poster.purchased:
        await editing.require(request, poster.pid, uid)
    if pid is not None:
        session = identity.session(request)
        if session is None:
            raise HTTPException(503, "Poster editing requires server-side sessions.")
        session["poster_id"] = poster.pid

    if poster.width is None or poster.height is None:
        return RedirectResponse("/layout/dimensions", status_code=303)

    await common.resume(request)

    template = poster.template if poster.template in posters.TEMPLATES else "arena"
    try:
        rendered = await layout(template, poster.pid, uid=uid, request=request)
    except (psycopg.Error, PlaywrightError, OSError, ValueError):
        logger.exception("Could not render poster %s", poster.pid)
        raise HTTPException(503, "Your layout could not be loaded.") from None
    if poster.purchased and session is not None and session.get("purchase_download") == poster.pid:
        document = dom.document_fromstring(rendered)
        body = document.find("body")
        if body is None:
            logger.error("Could not render purchased poster %s: missing HTML body", poster.pid)
            raise HTTPException(503, "Your layout could not be loaded.")
        body.set("data-purchase-download", "true")
        rendered = etree.tostring(document, method="html", encoding="unicode", doctype="<!DOCTYPE html>")
        session.pop("purchase_download")
    return HTMLResponse(rendered, headers=PRIVATE)


def poster_orientation(width: float, height: float) -> str:
    return "landscape" if width > height else "portrait" if height > width else "square"


def template_cancel_url(request: Request) -> str:
    referer = request.headers.get("referer")
    if referer:
        parsed = urlsplit(referer)
        if (
            parsed.netloc == request.headers.get("host")
            and parsed.path in {"/layout/dimensions", "/layout/edit", "/layout/layout"}
        ):
            return parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return "/layout/edit"


def conference_templates(details: dict) -> tuple[list[str], bool]:
    features = details.get("special_features") or {}
    required = "abstracts" in features.get("required", [])
    allowed = "abstracts" in features.get("allowed", [])
    choices = [
        template for template in posters.TEMPLATES
        if (template.endswith("-abstract") and (required or allowed))
        or (not template.endswith("-abstract") and not required)
    ]
    return choices, allowed and not required


@router.get("/template")
async def template_page(request: Request) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    try:
        poster = await owned(request)
    except psycopg.Error:
        logger.exception("Could not load poster template choices")
        raise HTTPException(503, "Your poster could not be loaded.") from None
    if poster.purchased:
        return RedirectResponse(f"/posters/{poster.pid}/open", status_code=303)
    if not poster.editor:
        return RedirectResponse(f"/posters/view?pid={poster.pid}", status_code=303)
    await editing.require(request, poster.pid, uid_for(request))
    if poster.width is None or poster.height is None:
        return RedirectResponse("/layout/dimensions", status_code=303)
    try:
        display_dimensions = poster.display_dimensions
    except (KeyError, ValueError):
        logger.exception("Poster %s has invalid dimensions", poster.pid)
        raise HTTPException(503, "Your poster dimensions could not be loaded.") from None
    try:
        _, details = await posters.store().conference_details(uid_for(request), poster.pid)
    except psycopg.Error:
        logger.exception("Could not load conference template rules for poster %s", poster.pid)
        raise HTTPException(503, "Your conference requirements could not be loaded.") from None
    eligible_templates, abstract_discouraged = conference_templates(details)
    orientation = poster_orientation(poster.width, poster.height)
    available_templates = [
        template for template in eligible_templates
        if orientation in posters.TEMPLATES[template]
    ]
    display_templates = [
        template for template in eligible_templates
        if template in available_templates or template == poster.template
    ]
    # A current template that no longer fits is previewed in an orientation it supports.
    previews = {}
    for template in display_templates:
        supported = posters.TEMPLATES[template]
        preview_orientation = orientation if orientation in supported else supported[0]
        width, height = PREVIEW_SIZES[preview_orientation]
        previews[template] = {"orientation": preview_orientation, "aspect": width / height}
    cancel_url = template_cancel_url(request)
    origin = request.query_params.get("from")
    cancel = urlsplit(cancel_url)
    cancel_from_editor = (
        cancel.path == "/layout/dimensions" and parse_qs(cancel.query).get("from") == ["editor"]
    )
    from_dimensions = origin == "dimensions" or (
        origin != "editor" and cancel.path == "/layout/dimensions" and not cancel_from_editor
    )
    await common.resume(request)
    return render_page(
        request, "layout/template.html", "layout-template-select",
        poster=poster, orientation=orientation, display_dimensions=display_dimensions,
        available_templates=available_templates,
        display_templates=display_templates, previews=previews,
        abstract_discouraged=abstract_discouraged,
        cancel_url=cancel_url, from_dimensions=from_dimensions,
    )


@router.get("/template-preview/{template}/{orientation}")
async def template_preview(request: Request, template: str, orientation: str) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    rendered = template_previews.get((template, orientation))
    if rendered is None:
        raise HTTPException(404, "Template preview not found.")
    return HTMLResponse(rendered, headers=PRIVATE)


@router.post("/template")
async def update_template(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid, template = data.get("pid"), data.get("template")
    from_dimensions = data.get("from_dimensions", False)
    if (
        type(pid) is not int or pid <= 0
        or not isinstance(template, str) or template not in posters.TEMPLATES
        or not isinstance(from_dimensions, bool)
    ):
        raise HTTPException(422, "Choose a valid poster template.")
    try:
        poster = await owned(request, pid, draft=True)
        if poster.width is None or poster.height is None:
            raise HTTPException(409, "Set the poster dimensions before choosing a template.")
        orientation = poster_orientation(poster.width, poster.height)
        if orientation not in posters.TEMPLATES[template]:
            raise HTTPException(422, "Choose a template for this poster's orientation.")
        _, details = await posters.store().conference_details(uid_for(request), poster.pid)
        eligible_templates, _ = conference_templates(details)
        if template not in eligible_templates:
            raise HTTPException(422, "Choose a template allowed by your conference.")
        width, height = poster.centimeters
        saved = await posters.store().set_dimensions(
            uid_for(request), poster.pid, width, height, poster.units, template,
        )
    except (KeyError, ValueError):
        logger.exception("Could not save poster template for poster %s", pid)
        raise HTTPException(
            409, "Your poster dimensions are invalid. Update them before choosing a template.",
        ) from None
    except psycopg.Error:
        logger.exception("Could not save poster template for poster %s", pid)
        raise HTTPException(503, "Your poster template could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({
        "ok": True, "redirect": "/content/upload?from=template" if from_dimensions else "/layout/edit",
    }, headers=PRIVATE)


@router.post("/geometry")
async def initialize_geometry(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid, template = data.get("pid"), data.get("template")
    if (type(pid) is not int or pid <= 0 or not isinstance(template, str)
            or template not in posters.TEMPLATES):
        raise HTTPException(422, "Choose a valid poster and template.")
    try:
        geometry = posters.LayoutGeometry.model_validate(data.get("geometry"))
    except ValidationError:
        raise HTTPException(422, "Initial poster layout dimensions are invalid.") from None
    try:
        poster = await owned(request, pid, draft=True)
        if template != (poster.template or "arena"):
            raise HTTPException(409, "The poster template changed. Reload before initializing its layout.")
        raw = templates.env.get_template(f"layouts/{template}.html").render(
            request=request, poster=poster, layout_template=template, themes=[], font_sets=[],
        )
        document = dom.document_fromstring(raw)
        if not geometry_matches_layout(document, geometry):
            raise HTTPException(422, "Initial dimensions must match the poster's layout areas.")
        stored_geometry = (poster.layout_geometry or {}).get(template)
        replace_stale = None
        if stored_geometry is not None:
            previous = posters.LayoutGeometry.model_validate(stored_geometry)
            if not geometry_matches_layout(document, previous):
                replace_stale = previous
        if replace_stale is None:
            saved = await posters.store().set_layout_geometry(uid_for(request), pid, template, geometry)
        else:
            saved = await posters.store().set_layout_geometry(
                uid_for(request), pid, template, geometry, replace_stale=replace_stale,
            )
    except psycopg.Error:
        logger.exception("Could not initialize layout dimensions for poster %s", pid)
        raise HTTPException(503, "Your initial layout dimensions could not be saved.") from None
    if saved is None:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({"ok": True, "geometry": saved.model_dump()})


@router.post("/sizing")
async def update_sizing(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid, template = data.get("pid"), data.get("template")
    if (type(pid) is not int or pid <= 0 or not isinstance(template, str)
            or template not in posters.TEMPLATES):
        raise HTTPException(422, "Choose a valid poster and template.")
    if not isinstance(data.get("sizing"), dict):
        raise HTTPException(422, "Poster resizing settings are invalid.")
    try:
        sizing = posters.LayoutSizing.model_validate(data["sizing"])
    except ValidationError:
        raise HTTPException(422, "Poster resizing settings are outside the permitted limits.") from None
    try:
        poster = await owned(request, pid, draft=True)
        if template != (poster.template or "arena"):
            raise HTTPException(409, "The poster template changed. Reload before resizing.")
        raw = templates.env.get_template(f"layouts/{template}.html").render(
            request=request, poster=poster, layout_template=template, themes=[], font_sets=[],
        )
        document = dom.document_fromstring(raw)
        groups = horizontal_resize_groups(document)
        if any(group not in groups or len(shares) != groups[group]
               for group, shares in sizing.sections.items()):
            raise HTTPException(422, "Choose a valid row of poster sections.")
        boundaries = vertical_resize_boundaries(document)
        if any(boundary not in boundaries or boundary in ("introduction", "conclusions")
               for boundary in sizing.splits):
            raise HTTPException(422, "Choose a valid section height boundary.")
        if sizing.bottom and not document.xpath(
            '//*[@id="layout"]/*[contains(concat(" ", normalize-space(@class), " "), " horizontal ")]'
        ):
            raise HTTPException(422, "This layout has no bottom pane.")
        if sizing.conclusions is not None and "conclusions" not in boundaries:
            raise HTTPException(422, "This layout has no conclusions boundary.")
        saved = await posters.store().set_layout_sizing(uid_for(request), pid, template, sizing)
    except psycopg.Error:
        logger.exception("Could not save poster resizing for poster %s", pid)
        raise HTTPException(503, "Your layout sizing could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({"ok": True})


@router.post("/content")
async def update_content(request: Request) -> JSONResponse:
    data = await read_json(request)
    which = data.get("section")
    value = data.get("content")
    if not isinstance(which, str) or which not in SECTION_WHICH:
        raise HTTPException(422, "Choose a valid poster section.")
    if not isinstance(value, str) or len(value) > 100_000:
        raise HTTPException(422, "Poster section content is invalid or too long.")
    pid = data.get("pid")
    if pid is not None and (type(pid) is not int or pid <= 0):
        raise HTTPException(422, "Choose a valid poster.")

    try:
        poster = await owned(request, pid, draft=True)
        sources = (
            await content.store().graphic_sources(uid_for(request), poster.pid)
            if graphics.graphic_ids(value) else None
        )
        cleaned = graphics.clean_section(value, sources=sources, section=which)
        if which == "qrcode":
            graphics.additional_information_qr(cleaned)
        saved = await posters.store().save_section(
            uid_for(request), poster.pid, which, cleaned,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except STORAGE_ERRORS:
        logger.exception("Could not save poster section %s", which)
        raise HTTPException(503, "Your changes could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited. "
                                "Copy your edits and reload before trying again.")
    return JSONResponse({"ok": True, "content": cleaned}, headers=PRIVATE)


@router.post("/section-alias")
async def update_section_alias(request: Request) -> JSONResponse:
    data = await read_json(request)
    which, alias, pid = data.get("section"), data.get("alias"), data.get("pid")
    if not isinstance(which, str) or which not in SECTION_WHICH:
        raise HTTPException(422, "Choose a valid poster section.")
    if which == "qrcode":
        raise HTTPException(422, "This section name cannot be changed.")
    if not isinstance(alias, str) or not alias.strip() or len(alias.strip()) > 200:
        raise HTTPException(422, "Section names must contain 1 to 200 characters.")
    if pid is not None and (type(pid) is not int or pid <= 0):
        raise HTTPException(422, "Choose a valid poster.")
    alias = alias.strip()
    try:
        poster = await owned(request, pid, draft=True)
        saved = await posters.store().save_section_alias(uid_for(request), poster.pid, which, alias)
    except STORAGE_ERRORS:
        logger.exception("Could not save poster section name %s", which)
        raise HTTPException(503, "Your section name could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({"ok": True, "alias": alias}, headers=PRIVATE)


@router.post("/font-sizing")
async def update_font_sizing(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid, target = data.get("pid"), data.get("target")
    if type(pid) is not int or pid <= 0 or target not in ("sections", "title", "authors"):
        raise HTTPException(422, "Choose a valid poster and font-sizing target.")
    try:
        sizing = posters.FontSizing.model_validate({target: data.get("value")})
    except ValidationError:
        raise HTTPException(422, "Font sizing must be between 50% and 150%.") from None
    try:
        poster = await owned(request, pid, draft=True)
        saved = await posters.store().set_font_sizing(
            uid_for(request), poster.pid, target, sizing.model_dump()[target],
        )
    except psycopg.Error:
        logger.exception("Could not save font sizing for poster %s", pid)
        raise HTTPException(503, "Your font sizing could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({"ok": True})


@router.post("/fonts")
async def update_fonts(request: Request) -> JSONResponse:
    data = await read_json(request)
    fonts = data.get("fonts")
    pid = data.get("pid")
    if not isinstance(fonts, str) or fonts not in posters.installed_fonts():
        raise HTTPException(422, "Choose an installed poster font set.")
    if type(pid) is not int or pid <= 0:
        raise HTTPException(422, "Choose a valid poster.")
    try:
        poster = await owned(request, pid, draft=True)
        saved = await posters.store().set_fonts(uid_for(request), poster.pid, fonts)
    except psycopg.Error:
        logger.exception("Could not save poster font set for poster %s", pid)
        raise HTTPException(503, "Your font set could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({"ok": True})


@router.post("/theme")
async def update_theme(request: Request) -> JSONResponse:
    data = await read_json(request)
    color = data.get("color")
    pid = data.get("pid")
    legacy_theme: str | None = None
    if color is None:
        candidate = data.get("theme")
        if isinstance(candidate, str) and candidate in posters.LEGACY_THEME_COLORS:
            legacy_theme = candidate
            color = posters.LEGACY_THEME_COLORS[candidate]
    if not isinstance(color, str) or color not in posters.installed_themes():
        raise HTTPException(422, "Choose an installed theme color.")
    if type(pid) is not int or pid <= 0:
        raise HTTPException(422, "Choose a valid poster.")
    try:
        if legacy_theme is not None:
            settings = posters.ThemeSettings(
                corners=(
                    "very-rounded" if legacy_theme in posters.LEGACY_ROUNDED_THEMES else "square"
                ),
                colored_poster_header=True,
                colored_section_headers=True,
            )
        else:
            settings = posters.ThemeSettings.model_validate({
                "corners": data.get("corners"),
                "colored_poster_header": data.get("colored_poster_header", False),
                "colored_section_headers": data.get("colored_section_headers", False),
            })
    except ValidationError:
        raise HTTPException(422, "Choose valid theme settings.") from None
    try:
        poster = await owned(request, pid, draft=True)
        saved = await posters.store().set_theme(uid_for(request), poster.pid, color, settings)
    except psycopg.Error:
        logger.exception("Could not save poster theme for poster %s", pid)
        raise HTTPException(503, "Your theme could not be saved.") from None
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")
    return JSONResponse({"ok": True})


@router.get("/graphics")
async def available_graphics(
    request: Request, section: str, pid: int = Query(gt=0),
) -> JSONResponse:
    if section not in graphics.MATH_SECTIONS | graphics.ASSESSED_SECTIONS:
        raise HTTPException(422, "Graphics are not available for this section.")
    try:
        poster = await owned(request, pid, draft=True)
        sources = await content.store().graphic_sources(
            uid_for(request), poster.pid, include_stale_assessments=True,
        )
        candidates = graphics.suitable_graphics(section, sources)
        available = []
        for item in candidates:
            # A formula with LaTeX is drawn with MathJax, so its image's complexity doesn't matter.
            if item.mimetype in ("image/png", "image/jpeg") and not item.math_expressions:
                threshold = graphics.complexity_threshold()
                if item.complexity is not None and item.complexity > threshold:
                    continue
            available.append(item)
    except (*STORAGE_ERRORS, ValueError):
        logger.exception("Could not load poster graphics for section %s", section)
        raise HTTPException(503, "Your graphics could not be loaded. Please try again.") from None
    return JSONResponse({
        "ok": True,
        "graphics": [asdict(item) for item in available],
    }, headers=PRIVATE)


@router.get("/qrcode")
async def qrcode(request: Request, pid: int = Query(gt=0)) -> Response:
    try:
        poster = await owned(request, pid)
    except psycopg.Error:
        logger.exception("Could not load QR code for poster %s", pid)
        raise HTTPException(503, "Your QR code could not be loaded.") from None
    if not poster.moreinfopng:
        raise HTTPException(404, "Poster QR code not found")
    return Response(bytes(poster.moreinfopng), media_type="image/png", headers=PRIVATE)


@router.get("/qrcode/status")
async def qrcode_status(request: Request, pid: int = Query(gt=0)) -> JSONResponse:
    try:
        poster = await owned(request, pid, draft=True)
        exists = await content.store().qr_exists(uid_for(request), poster.pid)
    except content.SourceConflictError as error:
        raise HTTPException(409, str(error)) from None
    except STORAGE_ERRORS:
        logger.exception("Could not check poster QR code")
        raise HTTPException(503, "Your QR code could not be checked. Please try again.") from None
    return JSONResponse({"ok": True, "exists": exists}, headers=PRIVATE)


@router.post("/qrcode")
async def create_qrcode(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid, url, replace = data.get("pid"), data.get("url"), data.get("replace")
    if type(pid) is not int or pid <= 0 or not isinstance(url, str) or type(replace) is not bool:
        raise HTTPException(422, "Choose a poster, a URL, and whether to replace an existing QR code.")
    try:
        poster = await owned(request, pid, draft=True)
        png = await run_in_threadpool(graphics.qr_png, url)
        section = await content.store().save_qr(uid_for(request), poster.pid, png, replace=replace)
        posters.store().invalidate(uid_for(request), poster.pid)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except content.SourceConflictError as error:
        raise HTTPException(409, str(error)) from None
    except STORAGE_ERRORS:
        logger.exception("Could not save poster QR code")
        raise HTTPException(503, "Your QR code could not be saved. Please try again.") from None
    return JSONResponse({"ok": True, "content": section}, headers=PRIVATE)


@router.get("/logo")
async def logo(request: Request, pid: int = Query(gt=0)) -> Response:
    try:
        poster = await owned(request, pid)
    except psycopg.Error:
        logger.exception("Could not load logo for poster %s", pid)
        raise HTTPException(503, "Your logo could not be loaded.") from None
    if not poster.logo:
        raise HTTPException(404, "Poster logo not found")
    media_type = {
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "svg": "image/svg+xml",
        "image/png": "image/png", "image/jpeg": "image/jpeg", "image/svg+xml": "image/svg+xml",
    }.get(poster.logotype or "")
    if media_type is None:
        logger.error("Unsupported logo type for poster %s: %r", pid, poster.logotype)
        raise HTTPException(415, "Unsupported poster logo type")
    return Response(bytes(poster.logo), media_type=media_type, headers={
        **PRIVATE, "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
    })


@router.get("/source")
async def source(request: Request, sid: int = Query(gt=0)) -> Response:
    try:
        result = await content.store().source_file(uid_for(request), sid)
    except FileNotFoundError:
        raise HTTPException(404, "Source file not found") from None
    except STORAGE_ERRORS:
        logger.exception("Could not load source file %s", sid)
        raise HTTPException(503, "Your source file could not be loaded.") from None
    if result is None:
        raise HTTPException(404, "Source file not found")
    data, media_type = result
    return Response(data, media_type=media_type, headers={
        **PRIVATE, "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
    })


def number(value: object) -> float | None:
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        result = float(value)
    except ValueError:
        return None
    return result if math.isfinite(result) and result > 0 else None


@dataclass(frozen=True)
class DimensionRules:
    name: str
    units: str
    required_width: float | None
    required_height: float | None
    max_width: float | None
    max_height: float | None

    @classmethod
    def from_details(cls, name: str, details: dict) -> "DimensionRules":
        unit = str(details.get("poster_units") or details.get("units") or "cm").lower()
        unit = {"inches": "in", "inch": "in", "centimeters": "cm", "millimeters": "mm"}.get(unit, unit)
        if unit not in SCALE:
            raise ValueError("Conference poster units must be cm, mm, or in.")
        values = []
        for kind in ("required", "maximum"):
            width = number(details.get(f"{kind}_poster_width"))
            height = number(details.get(f"{kind}_poster_height"))
            dimensions = details.get(f"{kind}_poster_dimensions")
            if isinstance(dimensions, str):
                match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)", dimensions.strip())
                if match:
                    width = width or number(match[1])
                    height = height or number(match[2])
            values.extend(value * SCALE[unit] if value else None for value in (width, height))
        return cls(name, unit, *values)

    @property
    def fixed(self) -> bool:
        return self.required_width is not None and self.required_height is not None

    def preset_errors(self) -> dict[str, dict[str, list[list[str]]]]:
        return {
            units: {
                category: [
                    self.errors(
                        (max(width, height) if category == "landscape" else min(width, height)) * SCALE[units],
                        (min(width, height) if category == "landscape" else max(width, height)) * SCALE[units],
                        units,
                    )
                    for _, width, height in presets
                ]
                for category in ("square", "portrait", "landscape")
            }
            for units, presets in posters.POSTER_PRESETS.items()
        }

    def eligible_dimension_pairs(self, pairs: list[list[list]]) -> list[list[list]]:
        eligible = []
        for group in pairs:
            fitting = [
                pair for pair in group
                if len(pair) >= 3
                and not self.errors(pair[0] * SCALE[pair[2]], pair[1] * SCALE[pair[2]], pair[2])
            ]
            if fitting:
                eligible.append(fitting)
        return eligible

    def errors(self, width: float, height: float, units: str | None = None) -> list[str]:
        units = units or self.units
        scale = SCALE[units]
        errors = []
        is_preset = any(
            math.isclose(min(width, height), min(preset_width, preset_height) * SCALE[preset_units], abs_tol=0.001)
            and math.isclose(max(width, height), max(preset_width, preset_height) * SCALE[preset_units], abs_tol=0.001)
            for preset_units, presets in posters.POSTER_PRESETS.items()
            for _, preset_width, preset_height in presets
        )
        for label, value, minimum, required, maximum in (
            ("width", width, posters.POSTER_MIN_WIDTH_CM, self.required_width,
             min(self.max_width, posters.POSTER_MAX_WIDTH_CM)
             if self.max_width is not None else posters.POSTER_MAX_WIDTH_CM),
            ("height", height, posters.POSTER_MIN_HEIGHT_CM, self.required_height,
             min(self.max_height, posters.POSTER_MAX_HEIGHT_CM)
             if self.max_height is not None else posters.POSTER_MAX_HEIGHT_CM),
        ):
            if not math.isfinite(value) or value <= 0:
                errors.append(f"Poster {label} must be a positive finite number.")
            elif required is not None and not math.isclose(value, required, abs_tol=0.001):
                errors.append(f"Poster {label} must match the conference requirement.")
            elif value < minimum and required is None and not is_preset:
                errors.append(f"Your poster {label} is too small. Nobody will be able to read it. The minimum is {minimum / scale:g} {units}.")
            if value > maximum + 0.001:
                errors.append(f"Poster {label} is too big. The maximum is {maximum / scale:g} {units}.")
        return errors


def parse_dimensions(text: str, default_units: str) -> tuple[float, float, str]:
    match = re.fullmatch(
        r'\s*(\d+(?:\.\d+)?)\s*(cm|mm|in|")?\s*(?:by|[x×])\s*(\d+(?:\.\d+)?)\s*(cm|mm|in|")?\s*',
        text, re.IGNORECASE,
    )
    if match is None:
        raise ValueError("Enter height x width, with units cm, mm, or in (for example, 36 in x 48 in).")
    first, second = match[2], match[4]
    if first == '"':
        first = "in"
    if second == '"':
        second = "in"
    units = (second or first or default_units).lower()
    second = (second or units).lower()
    first = (first or units).lower()
    width = float(match[3]) * SCALE[second]
    height = float(match[1]) * SCALE[first]
    if not all(math.isfinite(value) for value in (width, height)):
        raise ValueError("Poster dimensions must be finite numbers.")
    return width, height, units


async def rules_for(uid: int, pid: int) -> DimensionRules:
    name, details = await posters.store().conference_details(uid, pid)
    return DimensionRules.from_details(name, details)


def dimensions_payload(width: float, height: float, units: str) -> dict[str, object]:
    return {"width": width / SCALE[units], "height": height / SCALE[units], "units": units}


async def save_dimensions(
    uid: int, pid: int, width: float, height: float, units: str,
    template: str | None = None,
) -> None:
    if template is None:
        saved = await posters.store().set_dimensions(uid, pid, width, height, units)
    else:
        saved = await posters.store().set_dimensions(uid, pid, width, height, units, template)
    if not saved:
        raise HTTPException(409, "This poster can no longer be edited.")


@router.get("/dimensions")
async def dimensions_page(request: Request) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    try:
        poster = await owned(request)
    except psycopg.Error:
        logger.exception("Could not load poster dimensions")
        raise HTTPException(503, "Your poster could not be loaded.") from None
    if poster.purchased:
        return RedirectResponse(f"/posters/{poster.pid}/open", status_code=303)
    if not poster.editor:
        return RedirectResponse(f"/posters/view?pid={poster.pid}", status_code=303)
    await editing.require(request, poster.pid, uid_for(request))
    await common.resume(request)
    sizes = json.loads((Path(__file__).resolve().parent / "stipulations" / "sizes.json").read_text())
    rules = await rules_for(uid_for(request), poster.pid)
    from_editor = request.query_params.get("from") == "editor"
    return render_page(
        request, "layout/dimensions.html", "layout-dimensions", poster=poster,
        from_editor=from_editor,
        wikkit_workflow="layout-dimensions-edit" if from_editor else "layout-dimensions",
        dimension_pairs=rules.eligible_dimension_pairs(sizes["poster_dimension_pairs"]),
    )


@router.post("/dimensions")
async def update_dimensions(request: Request) -> JSONResponse:
    data = await read_json(request)
    text = data.get("dimensions")
    if not isinstance(text, str) or len(text) > 100:
        raise HTTPException(422, "Enter height x width and units.")
    template = data.get("template")
    if template is not None and (not isinstance(template, str) or template not in posters.TEMPLATES):
        raise HTTPException(422, "Choose a valid poster template.")
    from_editor = data.get("from_editor", False)
    if not isinstance(from_editor, bool):
        raise HTTPException(422, "Invalid dimensions source.")
    try:
        poster = await owned(request, draft=True)
        name, details = await posters.store().conference_details(uid_for(request), poster.pid)
        rules = DimensionRules.from_details(name, details)
        width, height, units = parse_dimensions(text, rules.units if rules.name else poster.units)
        errors = rules.errors(width, height, units)
        payload = dimensions_payload(width, height, units)
        if errors:
            return JSONResponse({"ok": False, "errors": errors, "preview": payload}, status_code=422)
        eligible_templates, _ = conference_templates(details)
        if template is not None and template not in eligible_templates:
            raise HTTPException(422, "Choose a template allowed by your conference.")
        if template is None and from_editor:
            orientation = poster_orientation(width, height)
            if (
                poster.template in eligible_templates
                and orientation in posters.TEMPLATES[poster.template]
            ):
                template = poster.template
        if template is None:
            fallback = "arena" if width >= height else "vertical"
            if fallback not in eligible_templates:
                template = f"{fallback}-abstract"
        await save_dimensions(uid_for(request), poster.pid, width, height, units, template)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except psycopg.Error:
        logger.exception("Could not save poster dimensions")
        raise HTTPException(503, "Your poster dimensions could not be saved.") from None
    return JSONResponse({
        "ok": True, "preview": payload,
        "redirect": "/layout/edit" if from_editor or data.get("template") is not None
        else "/layout/template?from=dimensions",
    })


async def dimensions_edit_workflow(bot: Chatbot) -> None:
    uid = getattr(bot.websocket.state, "user_id", None)
    pid = getattr(bot.websocket.state, "poster_id", None)
    if type(uid) is not int or type(pid) is not int:
        await bot.send({"say": "<p>Please create or open a poster first.</p>"})
        return
    try:
        poster = await posters.store().get(uid, pid)
        if poster is None or poster.purchased or not poster.editor:
            await bot.send({"say": "<p>This poster is not available for editing.</p>"})
            return
        rules = await rules_for(uid, pid)
        prompt = (
            "<p>Choose a size or enter height x width in cm, mm, or in.</p>"
            '<button class="action" data-sends="return">Return to Poster</button>'
        )
        while True:
            reply = await bot.request_response(prompt)
            if reply.strip().lower() == "return":
                await bot.send({"command": {"does": "redirect", "payload": "/layout/edit"}})
                return
            try:
                width, height, units = parse_dimensions(reply, rules.units if rules.name else poster.units)
            except ValueError as error:
                prompt = f"<p>{html.escape(str(error))}</p>"
                await bot.send({"command": {"does": "correct-dimensions", "payload": None}})
            else:
                errors = rules.errors(width, height, units)
                if not errors:
                    await owned(bot.websocket, pid, draft=True)
                    await save_dimensions(uid, pid, width, height, units)
                    await bot.send({"command": {"does": "redirect", "payload": "/layout/template?from=dimensions"}})
                    return
                prompt = "<p>" + " ".join(errors) + "</p>"
                await bot.send({"command": {
                    "does": "correct-dimensions", "payload": dimensions_payload(width, height, units),
                }})
            prompt += '<button class="action" data-sends="return">Return to Poster</button>'
    except (psycopg.Error, ValueError, HTTPException):
        logger.exception("Could not set dimensions for poster %s", pid)
        await bot.send({"say": "<p>Your poster dimensions could not be saved. Please reload and try again.</p>"})


async def dimensions_workflow(bot: Chatbot) -> None:
    uid = getattr(bot.websocket.state, "user_id", None)
    pid = getattr(bot.websocket.state, "poster_id", None)
    if type(uid) is not int or type(pid) is not int:
        await bot.send({"say": "<p>Please create or open a poster first.</p>"})
        return
    try:
        poster = await posters.store().get(uid, pid)
        if poster is None or poster.purchased or not poster.editor:
            await bot.send({"say": "<p>This poster is not available for editing.</p>"})
            return
        rules = await rules_for(uid, pid)
        name = identity.display_name(bot.websocket)
        conference = html.escape(rules.name)
        if rules.fixed:
            width, height = rules.required_width, rules.required_height
            assert width is not None and height is not None
            errors = rules.errors(width, height, rules.units)
            if errors:
                raise ValueError(" ".join(errors))
            await owned(bot.websocket, pid, draft=True)
            await save_dimensions(uid, pid, width, height, rules.units)
            await bot.request_response(
                f"<p>Okay, {name}, {conference} requires a poster height of "
                f"{height / SCALE[rules.units]:g} {rules.units} and width of "
                f"{width / SCALE[rules.units]:g} {rules.units}.</p>"
                "<p>I&rsquo;ve set your poster dimensions to the required values. "
                "Let me know when you&rsquo;re ready to proceed.</p>"
                '<button class="action" data-sends="ok">I&rsquo;m ready</button>'
            )
        else:
            width = height = None
            using_maximum = False
            if rules.max_width is not None and rules.max_height is not None:
                reply = await bot.request_response(
                    f"<p>Okay, {name}, {conference} has a maximum poster height of "
                    f"{rules.max_height / SCALE[rules.units]:g} {rules.units} and width of "
                    f"{rules.max_width / SCALE[rules.units]:g} {rules.units}.</p>"
                    "<p>I can set your poster dimensions to these maximum values or you can specify your own."
                    "You can always change them later.</p>"
                    '<button class="action" data-sends="ok">Set the dimensions to maximum</button>'
                )
                if (clean_response(reply) or {}).get("response") in ("yes", "idk"):
                    width, height = rules.max_width, rules.max_height
                    using_maximum = True
            prompt = (
                f"<p>So what are the dimensions of your poster, {name}? "
                "Enter height x width in cm, mm, or in. You can always change them later.</p>"
            )
            while True:
                units = rules.units
                if width is None or height is None:
                    reply = await bot.request_response(prompt)
                    if (clean_response(reply) or {}).get("response") == "idk":
                        if rules.max_width is None or rules.max_height is None:
                            prompt = "<p>No maximum dimensions are available. Please enter height x width and units.</p>"
                            continue
                        width, height = rules.max_width, rules.max_height
                        using_maximum = True
                        await bot.send({"say": "<p>I&rsquo;ll use the maximum dimensions. You can adjust them later.</p>"})
                    else:
                        try:
                            width, height, units = parse_dimensions(
                                reply, rules.units if rules.name else poster.units,
                            )
                        except ValueError as error:
                            prompt = f"<p>{html.escape(str(error))}</p>"
                            await bot.send({"command": {"does": "correct-dimensions", "payload": None}})
                            continue
                errors = rules.errors(width, height, units)
                if not errors:
                    await owned(bot.websocket, pid, draft=True)
                    await save_dimensions(uid, pid, width, height, units)
                    await bot.send({"say": "<p>Done!</p>"})
                    if using_maximum:
                        await bot.send({"command": {"does": "maximum-dimensions-ready"}})
                        return
                    break
                prompt = "<p>" + " ".join(errors) + "</p>"
                await bot.send({"command": {
                    "does": "correct-dimensions", "payload": dimensions_payload(width, height, units),
                }})
                width = height = None
                using_maximum = False
        await bot.send({"command": {"does": "redirect", "payload": "/layout/template?from=dimensions"}})
    except (psycopg.Error, ValueError, HTTPException):
        logger.exception("Could not set dimensions for poster %s", pid)
        await bot.send({"say": "<p>Your poster dimensions could not be saved. Please reload and try again.</p>"})


wikkit.WORKFLOWS["layout-dimensions"] = dimensions_workflow
wikkit.WORKFLOWS["layout-dimensions-edit"] = dimensions_edit_workflow