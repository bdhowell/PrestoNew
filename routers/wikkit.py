"""Wikkit the Wizard: landing/pricing/help pages and websocket."""

import html
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Form, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
import psycopg

import identity
import pricing as pricing_store
from common import clean_response
from wikkit import Chatbot, Workflow

logger = logging.getLogger(__name__)
DEFAULT_URL = "/wikkit/magic"
SOCKET_PATH = "/wikkit/ws"
BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
templates = Jinja2Templates(directory=BASE_DIR / "templates")
router = APIRouter(prefix="/wikkit", tags=["wikkit"])

_PAGE_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")


def page_assets(page_name: str) -> dict[str, str | None]:
    if not _PAGE_NAME_PATTERN.fullmatch(page_name):
        raise ValueError(f"Invalid page asset name: {page_name!r}")

    assets: dict[str, str | None] = {}
    for asset_type, extension in (
        ("css", "css"), ("javascript", "js"), ("javascript", "does")
    ):
        asset_path = STATIC_DIR / asset_type / "pages" / f"{page_name}.{extension}"
        assets["does" if extension == "does" else asset_type] = (
            f"/static/{asset_type}/pages/{page_name}.{extension}"
            if asset_path.is_file()
            else None
        )
    return assets


templates.env.globals["page_assets"] = page_assets
templates.env.globals["app_name"] = identity.application_name


def navigation_url(url: str | None) -> str:
    """Return a same-origin navigation path, or the default page."""
    if url is None:
        return DEFAULT_URL
    url = url.strip()
    # Browsers treat "\" as "/" and strip tabs/newlines, so "/\evil" or
    # "/\t/evil" would otherwise become protocol-relative URLs.
    if not url.startswith("/") or "\\" in url or not url.isprintable():
        return DEFAULT_URL
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return DEFAULT_URL
    return url


def chat_window_transition_ms() -> int:
    duration = int(os.environ.get("CHAT_WINDOW_TRANSITION", "440"))
    if duration < 0:
        raise ValueError("CHAT_WINDOW_TRANSITION must be non-negative.")
    return duration


def chat_input_transition_ms() -> int:
    duration = int(os.environ.get("CHAT_INPUT_TRANSITION", "500"))
    if duration < 0:
        raise ValueError("CHAT_INPUT_TRANSITION must be non-negative.")
    return duration


def chat_word_timing() -> dict[str, int]:
    interval = int(os.environ.get("CHAT_WORD_INTERVAL", "400"))
    deviation = int(os.environ.get("CHAT_WORD_DEVIATION", "100"))
    if interval < 0 or deviation < 0:
        raise ValueError("CHAT_WORD_INTERVAL and CHAT_WORD_DEVIATION must be non-negative.")
    if deviation > interval:
        raise ValueError("CHAT_WORD_DEVIATION must not exceed CHAT_WORD_INTERVAL.")
    return {"CHAT_WORD_INTERVAL": interval, "CHAT_WORD_DEVIATION": deviation}


@router.get("")
async def wikkit(request: Request) -> RedirectResponse:
    return RedirectResponse(DEFAULT_URL, status_code=303)


@router.post("")
async def wikkit_with_url(
    request: Request, url: Annotated[str | None, Form()] = None
) -> RedirectResponse:
    return RedirectResponse(navigation_url(url), status_code=303)


def render_page(
    request: Request, template: str, page_name: str, says: str | None = None,
    status_code: int = 200, **context: object,
) -> HTMLResponse:
    """Render a page with Wikkit; `says` is trusted HTML Wikkit says on load."""
    session = identity.session(request)
    pending = session.pop("wikkit_says", None) if session is not None else None
    if isinstance(pending, str):
        says = pending + (says or "")
    return templates.TemplateResponse(
        request, template,
        {
            "page_name": page_name, "wikkit_says": says,
            "socket_path": SOCKET_PATH,
            "chat_window_transition_ms": chat_window_transition_ms(),
            "chat_input_transition_ms": chat_input_transition_ms(),
            **context,
        },
        status_code=status_code,
    )


def check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Cross-origin request rejected")


async def read_json(request: Request) -> dict[str, object]:
    """Read a same-origin JSON object body.

    Requiring application/json forces a CORS preflight for cross-site callers,
    which together with SameSite=Lax cookies protects these state changes.
    """
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    if content_type != "application/json":
        raise HTTPException(415, "Expected application/json")
    check_origin(request)
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    return data


def _app_name() -> str:
    return html.escape(identity.application_name())


_NAME_PREFIX = re.compile(
    r"^(?:(?:hi|hello|hey)\b[\s,!.]*)?"
    r"(?:(?:my name is|my name's|i am|i'm|im|it's|it is|this is|call me|you can call me)\s+)?",
    re.IGNORECASE,
)
_NAME_PATTERN = re.compile(r"[^\W\d_](?:[^\W\d_]|[ .'’-])*")


def extract_name(response: str) -> str | None:
    """Return the name in a reply such as "Ada" or "Call me Ada.", if there is one."""
    name = _NAME_PREFIX.sub("", " ".join(response.split())).strip(" .,!?;:\"'")
    if (
        not name or len(name.split()) > 4 or not _NAME_PATTERN.fullmatch(name)
        or (clean_response(name) or {}).get("type") == "system"
    ):
        return None
    return identity.clean_name(name)


async def magic_workflow(bot: Chatbot) -> None:
    app_name = _app_name()
    await bot.send({"say": f"""
<div>
Welcome to {app_name}. I&rsquo;m Wikkit, {app_name}&rsquo;s resident wizard.
</div>
<div>
With a few minutes and a little magic, we can quickly and easily prepare your conference or fair poster.
</div>
<p>
Can I have your name to start?
</p>
"""})
    prompt = None
    tries = 3
    while True:
        name = extract_name(await bot.request_response(prompt))
        if name is not None:
            await bot.send({"say": f"""
<p>
Nice to meet you, {html.escape(name)}!
</p>
"""})
            break
        tries -= 1
        if tries == 0:
            await bot.send({"say": """
<p>
I&rsquo;m sorry, I didn't catch your name.
You can always tell me later.
For now I&rsquo;ll call you <em>Friend</em>.
</p>
"""})
            name = identity.DEFAULT_NAME
            break
        prompt = """
<p>
I&rsquo;m sorry, I didn&rsquo;t catch your name. Could you please tell it to me?
</p>
"""
    user = getattr(bot.websocket.state, "user", None)
    if isinstance(user, dict):
        user["user-name"] = name
    await bot.send({"command": {"does": "remember-name", "payload": {"name": name}}})
    await bot.send({"command": {"does": "redirect", "payload": "/account/register"}})


async def pricing_workflow(bot: Chatbot) -> None:
    response = await bot.request_response()
    answer = (clean_response(response) or {}).get("response")
    if answer == "no":
        await bot.send({"say": "<p>Okay! Just let me know whenever you&rsquo;re ready.</p>"})
        return
    if answer == "yes":
        response = await bot.request_response("""
<p>
Sure, what else would you like to know?
</p>
""")
    await bot.handle_message(response)


FINISHED_RESPONSES = ["finished", "imfinished", "done", "imdone", "alldone"]


def finished_uploading(response: str) -> bool:
    return (clean_response(response, FINISHED_RESPONSES) or {}).get("type") == "caller"


async def upload_workflow(bot: Chatbot) -> None:
    await bot.send({"command": {"does": "open-input"}})
    while True:
        response = await bot.request_response(remind=False)
        if finished_uploading(response):
            await bot.send({"command": {"does": "finished-uploading"}})
        else:
            await bot.handle_message(response)


async def editor_workflow(bot: Chatbot) -> None:
    await bot.send({"command": {"does": "open-input"}})


WORKFLOWS: dict[str, Workflow] = {
    "wikkit-magic": magic_workflow,
    "wikkit-pricing": pricing_workflow,
    "content-upload": upload_workflow,
    "layout-edit": editor_workflow,
}


@router.get("/home", response_class=HTMLResponse)
async def home_page(request: Request) -> HTMLResponse:
    return render_page(
        request, "wikkit/home.html", "wikkit-home",
        returning_name=identity.cookie_name(request), email="",
    )


@router.get("/learn-more", response_class=HTMLResponse)
async def learn_more(request: Request) -> HTMLResponse:
    return render_page(request, "wikkit/learn-more.html", "wikkit-learn-more")


@router.get("/introduction", response_class=HTMLResponse)
async def introduction(request: Request) -> HTMLResponse:
    return render_page(request, "wikkit/introduction.html", "wikkit-introduction")


@router.get("/magic", response_class=HTMLResponse)
async def magic(request: Request) -> Response:
    if identity.cookie_name(request) is not None:
        return RedirectResponse("/account/signin", status_code=303)
    return render_page(request, "wikkit/magic.html", "wikkit-magic")


@router.post("/name")
async def remember_name(request: Request) -> JSONResponse:
    """Remember the visitor's name in a cookie so returning visitors are greeted."""
    name = identity.clean_name((await read_json(request)).get("name"))
    if name is None:
        raise HTTPException(422, "A name is required")
    request.state.user["user-name"] = name
    response = JSONResponse({"ok": True})
    identity.set_name_cookie(response, name)
    return response


@router.get("/pricing", response_class=HTMLResponse)
async def pricing(request: Request) -> HTMLResponse:
    session = identity.session(request)
    uid = getattr(request.state, "user_id", None)
    pid = session.get("poster_id") if session else None
    try:
        plans = await pricing_store.plans(
            uid if type(uid) is int else None, pid if type(pid) is int else None,
        )
    except (psycopg.Error, KeyError):
        logger.exception("Could not load pricing plans")
        raise HTTPException(503, "Pricing is unavailable. Please try again later.") from None
    says = f"""
<p>
Here is our pricing information, {identity.display_name(request)}.
Choose a plan to get credits for your print-ready posters.
</p>
<p>
Do you have any questions?
</p>
"""
    response = render_page(
        request, "wikkit/pricing.html", "wikkit-pricing", says, plans=plans,
        checkout_token=str(uuid.uuid4()),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/pricing/quote")
async def pricing_quote(request: Request) -> JSONResponse:
    data = await read_json(request)
    prid, code = data.get("plan"), data.get("coupon", "")
    if type(prid) is not int or prid <= 0 or not isinstance(code, str) or len(code) > 200:
        raise HTTPException(422, "Choose a valid plan and coupon.")
    session = identity.session(request)
    pid = session.get("poster_id") if session else None
    uid = getattr(request.state, "user_id", None)
    try:
        async with await pricing_store.connect() as conn:
            if type(pid) is int and type(uid) is int:
                cursor = await conn.execute(
                    "SELECT pid FROM poster WHERE pid = %s AND uid = %s", (pid, uid),
                )
                if await cursor.fetchone() is None:
                    pid = None
            else:
                pid = None
            _, _, amount = await pricing_store.quote(conn, prid, code.strip(), pid, uid=uid)
    except pricing_store.InvalidCheckout as exc:
        raise HTTPException(400, str(exc)) from None
    except (psycopg.Error, KeyError):
        logger.exception("Could not quote pricing")
        raise HTTPException(503, "Pricing is unavailable. Please try again later.") from None
    return JSONResponse({"amount": f"{amount:.2f}"}, headers={"Cache-Control": "no-store"})


@router.post("/pricing/checkout")
async def pricing_checkout(request: Request) -> JSONResponse:
    data = await read_json(request)
    uid = getattr(request.state, "user_id", None)
    if type(uid) is not int or uid <= 0:
        raise HTTPException(401, "Please sign in before purchasing a plan.")
    session = identity.session(request)
    if session is None:
        raise HTTPException(409, "Please reload the pricing page before purchasing.")
    prid, code = data.get("plan"), data.get("coupon", "")
    expected_amount = data.get("amount")
    token = data.get("token")
    if (type(prid) is not int or prid <= 0 or not isinstance(code, str) or len(code) > 200
            or not isinstance(expected_amount, str)):
        raise HTTPException(422, "Choose a valid plan and coupon.")
    try:
        if not isinstance(token, str) or str(uuid.UUID(token, version=4)) != token:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Please reload the pricing page before purchasing.") from None
    pid = session.get("poster_id")
    try:
        await pricing_store.checkout(
            uid, prid, code.strip(), pid if type(pid) is int else None,
            token, data.get("eligible") is True, expected_amount,
        )
    except pricing_store.InvalidCheckout as exc:
        raise HTTPException(400, str(exc)) from None
    except (psycopg.Error, KeyError):
        logger.exception("Could not purchase pricing plan")
        raise HTTPException(503, "The plan could not be purchased. Please try again.") from None
    return JSONResponse({"ok": True, "redirect": "/account/download" if type(pid) is int else "/posters/list"})


@router.get("/help", response_class=HTMLResponse)
async def help_page(request: Request) -> HTMLResponse:
    says = f"""
<p>
What can I help you with, {identity.display_name(request)}?
</p>
"""
    return render_page(
        request, "wikkit/help.html", "wikkit-help", says,
        support_email=os.environ.get("SUPPORT_EMAIL", "support@prestopresentations.com"),
    )


@router.websocket("/ws")
async def wikkit_socket(websocket: WebSocket) -> None:
    configuration = chat_word_timing()
    await websocket.accept()
    chatbot = Chatbot(websocket, websocket.state.memory, WORKFLOWS)
    websocket.state.chatbot = chatbot
    await chatbot.send({"command": {"does": "configure", "payload": configuration}})
    await chatbot.run()
