"""Redirect the www alias to the canonical host named by PUBLIC_BASE_URL.

Both posteralchemy.ai and www.posteralchemy.ai are mapped to the service, but
session cookies are per host, so serving both would sign people out when they
switch. Only the www form of the canonical host is redirected; other hosts
(the run.app URLs, localhost) are served as before.
"""

import os
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class CanonicalHostMiddleware:
    def __init__(self, app: ASGIApp, base_url: str | None = None) -> None:
        self.app = app
        base = urlsplit(base_url if base_url is not None else os.environ.get("PUBLIC_BASE_URL", ""))
        self.scheme = base.scheme or "https"
        self.netloc = base.netloc.lower()
        self.alias = f"www.{self.netloc}" if self.netloc and not self.netloc.startswith("www.") else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.alias and scope["type"] == "http":
            host = Headers(scope=scope).get("host", "").lower()
            if host == self.alias:
                path = scope.get("raw_path") or scope["path"].encode()
                query = scope.get("query_string", b"")
                url = f"{self.scheme}://{self.netloc}{path.decode('latin-1')}"
                if query:
                    url += "?" + query.decode("latin-1")
                # 308 keeps the method and body for POSTs; 301 is cached by browsers.
                status = 301 if scope["method"] in ("GET", "HEAD") else 308
                await RedirectResponse(url, status_code=status)(scope, receive, send)
                return
        await self.app(scope, receive, send)
