"""Owner-managed invitations and permission changes for shared posters."""

import asyncio
import logging
import os
import re
import smtplib
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

import identity
import editing
import mailer
import posters
import sharing
import users
from routers.wikkit import read_json, render_page

logger = logging.getLogger(__name__)
router = APIRouter(tags=["sharing"])
EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+\Z")


async def owner(request: Request, pid: int) -> posters.Poster:
    uid = getattr(request.state, "user_id", None)
    if uid is None:
        raise HTTPException(401, "Please sign in to share your poster.")
    poster = await posters.store().get(uid, pid)
    if poster is None:
        raise HTTPException(404, "Poster not found")
    if not poster.owner:
        raise HTTPException(403, "Only the owner can manage sharing.")
    return poster


def email_address(value: object) -> str:
    if not isinstance(value, str) or len(value) > 254 or not EMAIL.fullmatch(value):
        raise HTTPException(422, "Please enter valid email addresses.")
    return value.lower()


@router.get("/posters/share", include_in_schema=False)
@router.get("/posters/sharing")
async def sharing_page(request: Request, pid: int = Query(gt=0)) -> Response:
    if getattr(request.state, "user_id", None) is None:
        return RedirectResponse("/account/signin", status_code=303)
    try:
        poster = await owner(request, pid)
        people = await sharing.store().people(request.state.user_id, pid)
    except psycopg.Error:
        logger.exception("Could not load sharing for poster %s", pid)
        raise HTTPException(503, "Poster sharing could not be loaded. Please try again.") from None
    return render_page(
        request, "posters/sharing.html", "posters-sharing", poster=poster,
        viewers=[person for person in people if not person["editor"]],
        editors=[person for person in people if person["editor"]],
    )


@router.post("/posters/share")
async def invite(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        raise HTTPException(422, "A valid poster ID is required.")
    addresses = data.get("emails")
    if isinstance(addresses, str):
        addresses = re.split(r"[\s,;]+", addresses.strip())
    if not isinstance(addresses, list) or not 1 <= len(addresses) <= 50:
        raise HTTPException(422, "Enter between 1 and 50 email addresses.")
    emails = list(dict.fromkeys(email_address(address) for address in addresses))
    message = data.get("message", "")
    editor = data.get("editor", False)
    if not isinstance(message, str) or len(message) > 10000 or type(editor) is not bool:
        raise HTTPException(422, "Enter a message of at most 10,000 characters and a sharing privilege.")
    try:
        expiration = data.get("expires")
        if not isinstance(expiration, str):
            raise ValueError
        expires = datetime.fromisoformat(expiration)
        if expires.utcoffset() is None or expires <= datetime.now(timezone.utc):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Choose a future expiration time including its time zone.") from None
    try:
        poster = await owner(request, pid)
        sharing.cipher()
        base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
        parts = urlsplit(base)
        if parts.scheme not in ("https", "http") or not parts.netloc or parts.query or parts.fragment:
            raise RuntimeError("PUBLIC_BASE_URL must be the application's public URL")
    except (psycopg.Error, RuntimeError):
        logger.exception("Could not prepare sharing for poster %s", pid)
        raise HTTPException(503, "Poster sharing is not configured. Please contact support.") from None
    sent: list[str] = []
    failed: list[str] = []
    for email in emails:
        try:
            invitation = await sharing.store().invite(
                request.state.user_id, pid, email, message, expires, editor,
            )
            if invitation is None:
                raise HTTPException(403, "You no longer own this poster.")
            link = f"{base}/poster/share?{urlencode({'token': sharing.token(invitation)})}"
            sender = (getattr(request.state, "user", None) or {}).get("user-name", "A colleague")
            await asyncio.to_thread(
                mailer.send_email, email, f"A poster has been shared with you on {identity.application_name()}",
                f"{sender} shared the poster \"{poster.name}\" with you.\n\n{message}\n\n"
                f"Open your invitation:\n{link}\n\n"
                f"Sign in with {email}, or register and confirm that address first. "
                f"This invitation expires at {expires.isoformat()}.\n",
            )
            sent.append(email)
        except (psycopg.Error, smtplib.SMTPException, OSError, RuntimeError, ValueError):
            logger.exception("Could not send sharing invitation for poster %s", pid)
            failed.append(email)
    return JSONResponse({
        "ok": not failed, "sent": sent, "failed": failed,
        "message": (
            "Some invitations could not be sent. Please retry the failed recipients."
            if failed else "Invitations sent." if os.environ.get("MAIL_BACKEND") == "smtp"
            else "Invitations saved in the development email console; no emails were sent."
        ),
    }, status_code=503 if failed else 200)


@router.post("/posters/sharing/revoke")
async def revoke(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid = data.get("pid")
    email = email_address(data.get("email"))
    if type(pid) is not int or pid <= 0:
        raise HTTPException(422, "Choose a valid poster.")
    try:
        await owner(request, pid)
        if not await sharing.store().revoke(request.state.user_id, pid, email):
            raise HTTPException(404, "Shared recipient not found.")
        recipient = await users.store().get_by_email(email)
        if recipient is not None:
            try:
                await editing.release(pid, recipient.uid)
            except HTTPException:
                logger.warning(
                    "Could not release editing lease after revoking poster %s for user %s",
                    pid, recipient.uid,
                )
    except psycopg.Error:
        logger.exception("Could not revoke sharing for poster %s", pid)
        raise HTTPException(503, "Sharing access could not be deleted. Please try again.") from None
    return JSONResponse({"ok": True})


@router.post("/posters/sharing")
async def permission(request: Request) -> JSONResponse:
    data = await read_json(request)
    pid, editor = data.get("pid"), data.get("editor")
    email = email_address(data.get("email"))
    if type(pid) is not int or pid <= 0 or type(editor) is not bool:
        raise HTTPException(422, "Choose a poster, recipient, and sharing privilege.")
    try:
        await owner(request, pid)
        if not await sharing.store().permission(request.state.user_id, pid, email, editor):
            raise HTTPException(404, "Shared recipient not found.")
        if not editor:
            recipient = await users.store().get_by_email(email)
            if recipient is not None:
                await editing.release(pid, recipient.uid)
    except psycopg.Error:
        logger.exception("Could not change permission for poster %s", pid)
        raise HTTPException(503, "The sharing privilege could not be changed. Please try again.") from None
    return JSONResponse({"ok": True})


@router.get("/poster/share")
async def accept(request: Request, token: str = Query(max_length=4096)) -> Response:
    data = identity.session(request)
    try:
        invitation = sharing.decode(token)
        if not await sharing.store().valid(invitation):
            raise ValueError("This sharing link is invalid or expired.")
        recipient = await users.store().get_by_email(invitation.email)
        uid = getattr(request.state, "user_id", None)
        if recipient is None or uid is None or uid != recipient.uid or recipient.verified is None:
            if data is None:
                raise HTTPException(503, "Accepting an invitation requires server-side sessions.")
            data["sharing_token"] = token
            if uid is not None and (recipient is None or uid != recipient.uid):
                raise HTTPException(403, "Please sign out and sign in with the invited email address.")
            page = "/account/register" if recipient is None else "/account/signin"
            return RedirectResponse(f"{page}?{urlencode({'email': invitation.email})}", status_code=303)
        if not await sharing.store().accept(invitation, uid):
            raise ValueError("This sharing link is invalid or expired.")
        if data is not None:
            data.pop("sharing_token", None)
    except ValueError as error:
        if data is not None and data.get("sharing_token") == token:
            data.pop("sharing_token", None)
        raise HTTPException(400, str(error)) from None
    except (psycopg.Error, RuntimeError):
        logger.exception("Could not accept sharing invitation")
        raise HTTPException(503, "The sharing invitation could not be accepted. Please try again.") from None
    return RedirectResponse("/posters/list", status_code=303, headers={
        "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
    })
