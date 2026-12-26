"""PrestoPresentations FastAPI application."""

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

import editing
import layout
import magic
from content import SourceFiles
from identity import identity_context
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
    title="PrestoPresentations",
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
