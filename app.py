"""Poster Alchemy FastAPI application."""

import logging
import mimetypes
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from uvicorn.logging import AccessFormatter

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
log_format = "%(asctime)s %(levelname)s: %(name)s: %(message)s"
log_date_format = "%Y-%m-%d %H:%M:%S"
root_logger = logging.getLogger()
if root_logger.handlers:
    root_logger.setLevel(log_level)
    for handler in root_logger.handlers:
        handler.setFormatter(logging.Formatter(log_format, datefmt=log_date_format))
else:
    logging.basicConfig(level=log_level, format=log_format, datefmt=log_date_format)

# Without this only warnings reach the console (and Cloud Logging): the
# application's own info messages, such as arXiv formula matches, are dropped.
LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s"
LOG_TIME_FORMAT = "%H:%M:%S"
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "info").strip().upper(),
    format=LOG_FORMAT, datefmt=LOG_TIME_FORMAT,
)
# Uvicorn sets up its own loggers before importing the app; give them times too.
# Its access formatter is kept, as it is what adds the status text ("200 OK").
for _handler in logging.getLogger("uvicorn").handlers:
    _handler.setFormatter(logging.Formatter(
        LOG_FORMAT.replace("%(name)s: ", ""), datefmt=LOG_TIME_FORMAT,
    ))
for _handler in logging.getLogger("uvicorn.access").handlers:
    _handler.setFormatter(AccessFormatter(
        LOG_FORMAT.replace("%(name)s: %(message)s",
                           '%(client_addr)s - "%(request_line)s" %(status_code)s'),
        datefmt=LOG_TIME_FORMAT, use_colors=False,
    ))
# HTTP clients log every request at info level, and docling_core logs a
# deprecation notice for every picture.
for _noisy in ("httpx", "httpx2", "httpcore", "docling_core"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

import editing
import layout
import magic
from content import SourceFiles
from hosts import CanonicalHostMiddleware
from identity import application_name, identity_context
from memory import memory_context
from posters import poster_context
from routers import (
    account,
    conferences,
    content,
    images,
    posters,
    sharing,
    system,
    wikkit,
)
from sessions import RedisSessionMiddleware, configured_session_store


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    SourceFiles().prepare_directories()
    layout.prepare_template_previews()
    yield


app = FastAPI(
    title=application_name(),
    lifespan=lifespan,
    # identity_context installs the trusted user_id that memory_context relies on.
    dependencies=[
        Depends(identity_context),
        Depends(poster_context),
        Depends(editing.request_lease),
        Depends(memory_context, scope="function"),
    ],
)
secure_cookie = os.environ.get("SESSION_COOKIE_SECURE", "true")
if secure_cookie not in ("true", "false"):
    raise ValueError("SESSION_COOKIE_SECURE must be true or false")
app.add_middleware(
    RedisSessionMiddleware, store=configured_session_store(),
    secure=secure_cookie == "true",
)
# Added last so it runs first: www requests redirect before any session work.
app.add_middleware(CanonicalHostMiddleware)
mimetypes.add_type("text/javascript", ".does")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.include_router(wikkit.router)
app.include_router(account.router)
app.include_router(posters.router)
app.include_router(sharing.router)
app.include_router(layout.router)
app.include_router(magic.router)
app.include_router(content.router)
app.include_router(conferences.router)
app.include_router(system.router)
app.include_router(images.router)


@app.get("/", include_in_schema=False)
async def home() -> RedirectResponse:
    return RedirectResponse("/wikkit/home", status_code=307)
