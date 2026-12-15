"""Poster listing, creation, deletion, and read-only previews."""

import base64
import html
import logging
from typing import Literal

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from lxml import etree
from lxml import html as dom
from markupsafe import Markup
from playwright.async_api import Error as PlaywrightError

import content
import graphics
import identity
import layout
import poster_rendering
import posters
from common import clean_response
from routers.wikkit import read_json, render_page, templates

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/posters", tags=["posters"])


def _uid(request: Request) -> int:
    uid = getattr(request.state, "user_id", None)
    if uid is None:
        raise HTTPException(401, "Please sign in to manage your posters.")
    return uid


def _select(request: Request, pid: int) -> None:
    session = identity.session(request)
    if session is None:
        raise HTTPException(503, "Poster editing requires server-side sessions.")
    session["poster_id"] = pid
    request.state.poster_id = pid
    request.state.poster = {"pid": pid}


async def _owned(request: Request, pid: int) -> posters.Poster:
    poster = await posters.store().get(_uid(request), pid)
    if poster is None:
        raise HTTPException(404, "Poster not found")
    return poster


def installed_themes() -> list[str]:
    return posters.installed_themes()


async def _ensure_thumbnail(request: Request, uid: int, pid: int) -> None:
    sources = content.store()
    for _ in range(3):
        state = await sources.thumbnail_state(uid, pid)
        if state is None or not state.stale:
            return
        poster = await _owned(request, pid)
        if poster.width is None or poster.height is None:
            preview_response = await preview(request, pid)
            body = preview_response.body
            if isinstance(body, str):
                rendered = body
            elif isinstance(body, (bytes, bytearray, memoryview)):
                rendered = bytes(body).decode("utf-8", errors="replace")
            else:
                rendered = str(body)
        else:
            template = poster.template if poster.template in posters.TEMPLATES else "arena"
            rendered = await layout.layout(template, pid, uid=uid, request=request, read_only=True)
        rendered = await graphics.embed_sources(rendered, uid, pid)
        logo = None
        if poster.logo:
            logo_type = {
                "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "svg": "image/svg+xml", "image/png": "image/png",
                "image/jpeg": "image/jpeg", "image/svg+xml": "image/svg+xml",
            }.get(poster.logotype or "")
            if logo_type is None:
                raise ValueError(f"Poster {pid} has an unsupported logo type")
            logo = f"data:{logo_type};base64,{base64.b64encode(poster.logo).decode('ascii')}"
        image = await poster_rendering.poster_thumbnail(rendered, logo=logo)
        if await sources.save_thumbnail(uid, pid, image, state.revision):
            return
    raise content.SourceConflictError("The poster changed while its thumbnail was being generated.")


@router.get("/list", response_class=HTMLResponse)
async def poster_list(
    request: Request, q: str = Query("", max_length=500),
    sort: posters.Sort = "name", direction: posters.Direction = "asc",
    view: Literal["list", "grid"] = "list",
    download: int | None = Query(default=None, gt=0),
) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    download_poster = None
    if download is not None:
        download_poster = await _owned(request, download)
        if not download_poster.owner:
            raise HTTPException(403, "Only the owner can download a poster.")
        if not download_poster.purchased:
            return RedirectResponse(f"/posters/{download}/open", status_code=303)
    query = " ".join(q.split())
    embedding, notice = await posters.query_embedding(query) if query else (None, None)
    try:
        uid = _uid(request)
        items = await posters.store().list(uid, query, embedding, sort, direction)
    except (
        psycopg.Error, content.SourceDeletionError, content.SourceConflictError,
        PlaywrightError, OSError, content.GoogleAPIError, content.GoogleAuthError,
        RuntimeError, ValueError,
    ):
        logger.exception("Could not list posters")
        return render_page(
            request, "posters/list.html", "posters-list",
            "<p>I couldn&rsquo;t load your posters. Please try again.</p>",
            status_code=503, items=[], q=q, sort=sort, direction=direction, view=view,
            notice="Your posters could not be loaded. Please reload to try again.",
        )
    return render_page(
        request, "posters/list.html", "posters-list",
        items=items, q=query, sort=sort, direction=direction, view=view, notice=notice,
        download_poster=download_poster,
    )


@router.post("/check")
async def check_poster(request: Request) -> JSONResponse:
    await read_json(request)
    uid = _uid(request)
    try:
        pid = await posters.store().unpurchased(uid)
    except psycopg.Error:
        logger.exception("Could not check for an unpurchased poster")
        raise HTTPException(503, "Your posters could not be checked. Please try again.") from None
    if pid is not None:
        return JSONResponse({
            "ok": False,
            "say": f"<p>I&rsquo;m sorry, {identity.display_name(request)}, "
                   "you can work on only one poster at a time. "
                   "Would you like me to open it for you?</p>"
                   '<p class="centered">'
                   '<button class="action" data-sends="yes" data-group="confirmation">Yes</button> &nbsp;'
                   '<button class="action" data-sends="no" data-group="confirmation">Not now</button></p>',
            "existing_poster": pid,
        }, status_code=409)
    return JSONResponse({"ok": True, "redirect": "/posters/create"})


@router.get("/view", response_class=HTMLResponse)
async def view_poster(request: Request, pid: int = Query(gt=0)) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    try:
        poster = await _owned(request, pid)
        if poster.width is None or poster.height is None:
            raise HTTPException(409, "This poster cannot be viewed because its dimensions are missing.")
        template = poster.template if poster.template in posters.TEMPLATES else "arena"
        rendered = await layout.layout(
            template, pid, uid=_uid(request), request=request, read_only=True,
        )
    except (psycopg.Error, PlaywrightError, OSError, ValueError):
        logger.exception("Could not render purchased poster %s", pid)
        raise HTTPException(503, "Your poster could not be loaded. Please try again.") from None
    return HTMLResponse(rendered, headers=layout.PRIVATE)


@router.post("/open")
async def open_current_poster(request: Request) -> JSONResponse:
    data = await read_json(request)
    uid = _uid(request)
    answer = data.get("response")
    if "response" in data:
        if not isinstance(answer, str) or not answer.strip() or len(answer) > 2000:
            raise HTTPException(422, "Please enter a response of up to 2000 characters.")
        if (clean_response(answer) or {}).get("response") != "yes":
            return JSONResponse({"ok": True, "opened": False})
    pid = await _open_current(request, uid)
    return JSONResponse({
        "ok": True, "opened": True, "redirect": f"/layout/edit?pid={pid}",
        "say": _current_poster_message(request),
    })


def _current_poster_message(request: Request) -> str:
    return f"<p>Here is your current unpurchased poster, {identity.display_name(request)}.</p>"


@router.get("/open")
async def open_current_page(request: Request) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    pid = await _open_current(request, _uid(request))
    session = identity.session(request)
    assert session is not None
    session["wikkit_says"] = _current_poster_message(request)
    return RedirectResponse(f"/layout/edit?pid={pid}", status_code=303)


async def _open_current(request: Request, uid: int) -> int:
    if identity.session(request) is None:
        raise HTTPException(503, "Poster editing requires server-side sessions.")
    try:
        pid = await posters.store().unpurchased(uid)
    except psycopg.Error:
        logger.exception("Could not open the current poster")
        raise HTTPException(503, "Your poster could not be opened. Please try again.") from None
    if pid is None:
        raise HTTPException(404, "You do not have an unpurchased poster.")
    _select(request, pid)
    request.state.pid = pid
    return pid


@router.post("/create")
async def create_poster(request: Request) -> JSONResponse:
    await read_json(request)
    uid = _uid(request)
    if identity.session(request) is None:
        raise HTTPException(503, "Creating a poster requires server-side sessions.")
    try:
        pid, created = await posters.store().new_or_existing(uid)
    except psycopg.Error:
        logger.exception("Could not create poster")
        raise HTTPException(503, "Your poster could not be created. Please try again.") from None
    name = identity.display_name(request)
    _select(request, pid)
    request.state.pid = pid
    if not created:
        return JSONResponse({
            "ok": True,
            "say": f"<p>I&rsquo;m sorry, {name}! You already have an existing "
                   "unpurchased poster. Here it is.</p>",
            "redirect": f"/layout/edit?pid={pid}",
        })
    return JSONResponse({"ok": True, "redirect": "/conferences/query"})


@router.get("/{pid}/open")
async def open_poster(request: Request, pid: int) -> RedirectResponse:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    poster = await _owned(request, pid)
    if not poster.editor:
        return RedirectResponse(f"/posters/view?pid={pid}", status_code=303)
    if poster.purchased:
        if not poster.owner:
            return RedirectResponse(f"/posters/view?pid={pid}", status_code=303)
        return RedirectResponse(f"/posters/list?download={pid}", status_code=303)
    _select(request, pid)
    return RedirectResponse("/layout/edit", status_code=303)


@router.post("/{pid}/delete")
async def delete_poster(request: Request, pid: int) -> JSONResponse:
    data = await read_json(request)
    uid = _uid(request)
    if data.get("confirmed") is not True:
        raise HTTPException(422, "Please confirm that you want to delete this poster.")
    return await _delete_confirmed(request, uid, pid)


@router.post("/delete")
async def confirm_delete(request: Request) -> JSONResponse:
    data = await read_json(request)
    uid = _uid(request)
    session = identity.session(request)
    if session is None:
        raise HTTPException(503, "Poster deletion requires server-side sessions.")
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        raise HTTPException(422, "A valid poster ID is required.")
    if "response" not in data:
        try:
            poster = await _owned(request, pid)
            if not poster.owner:
                raise HTTPException(403, "Only the owner can delete a poster.")
        except psycopg.Error:
            logger.exception("Could not load poster %s for deletion", pid)
            raise HTTPException(503, "Your poster could not be loaded. Please try again.") from None
        session["delete_poster_id"] = pid
        return JSONResponse({
            "ok": True, "confirmation_required": True,
            "say": (
                f'<p>Are you sure you want to delete "{html.escape(poster.name)}?"</p>'
                '<p class="centered">'
                '<button class="action" data-sends="yes" data-group="confirmation">Yes</button> &nbsp;'
                '<button class="action" data-sends="no" data-group="confirmation">No</button>'
                "</p>"
            ),
        })
    response = data["response"]
    if not isinstance(response, str) or not response.strip() or len(response) > 2000:
        raise HTTPException(422, "Please enter a response of up to 2000 characters.")
    if session.get("delete_poster_id") != pid:
        raise HTTPException(409, "Please request deletion again before confirming.")
    if (clean_response(response) or {}).get("response") != "yes":
        session.pop("delete_poster_id", None)
        return JSONResponse({
            "ok": True, "deleted": False,
            "say": "<p>Okay, I won&rsquo;t delete your poster.</p>",
        })
    reply = await _delete_confirmed(request, uid, pid)
    session.pop("delete_poster_id", None)
    return reply


async def _delete_confirmed(request: Request, uid: int, pid: int) -> JSONResponse:
    try:
        deleted = await content.store().delete(uid, pid)
    except (psycopg.Error, content.SourceDeletionError):
        logger.exception("Could not delete poster %s", pid)
        raise HTTPException(503, "Your poster could not be deleted. Please try again.") from None
    if not deleted:
        raise HTTPException(404, "Poster not found")
    session = identity.session(request)
    if session is not None and session.get("poster_id") == pid:
        session.pop("poster_id", None)
    return JSONResponse({
        "ok": True, "deleted": True,
        "say": "<p>Okay, I deleted your poster.</p>",
    })


@router.get("/{pid}/thumbnail")
async def poster_thumbnail(request: Request, pid: int) -> Response:
    uid = _uid(request)
    try:
        await _ensure_thumbnail(request, uid, pid)
        image = await content.store().poster_thumbnail(uid, pid)
    except (
        psycopg.Error, content.SourceDeletionError, content.SourceConflictError,
        PlaywrightError, OSError, content.GoogleAPIError, content.GoogleAuthError,
        RuntimeError, ValueError,
    ):
        logger.exception("Could not load poster thumbnail for poster %s", pid)
        raise HTTPException(503, "The poster thumbnail could not be loaded.") from None
    if image is None:
        raise HTTPException(404, "Poster thumbnail not found")
    return Response(
        image, media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{pid}/preview", response_class=HTMLResponse)
async def preview(request: Request, pid: int) -> Response:
    poster = await _owned(request, pid)
    if poster.width is None or poster.height is None:
        return HTMLResponse(
            "<p>Preview unavailable: poster dimensions have not been set.</p>",
            headers={"Cache-Control": "private, no-store"},
        )
    sections, authors = await posters.store().content(_uid(request), pid)
    aliases = await posters.store().section_aliases(_uid(request), pid)
    qrcode = next((text for which, text in sections if which == "qrcode"), "")
    try:
        additional_information_qr = graphics.additional_information_qr(qrcode)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    rendered_sections = []
    for which, text in sections:
        if which == "qrcode":
            continue
        cleaned = graphics.clean_section(text)
        alias = aliases.get(which)
        if alias or (which == "additional information" and additional_information_qr):
            body = dom.fragment_fromstring(cleaned, create_parent="div")
            if len(body) and body[0].tag in ("h2", "h3"):
                body[0].drop_tree()
            cleaned = html.escape(body.text or "") + "".join(
                etree.tostring(child, encoding="unicode", method="html") for child in body
            )
        rendered_sections.append((which, Markup(cleaned)))
    width, height = poster.inches
    return templates.TemplateResponse(
        request, "posters/document.html",
        {
            "poster": poster, "sections": rendered_sections, "authors": authors,
            "section_aliases": aliases,
            "additional_information_qr": Markup(additional_information_qr),
            "width": width * 96, "height": height * 96,
            "theme": posters.theme_classes(poster.theme, poster.theme_settings),
            "fonts": poster.fonts if poster.fonts in posters.installed_fonts() else "",
            "layout": poster.template if poster.template in posters.TEMPLATES else "arena",
        },
        headers={"Cache-Control": "private, no-store"},
    )
