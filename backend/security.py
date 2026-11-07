"""Only Kaira's own dashboard may talk to the backend.

Browsers let any web page open WebSockets and send POSTs to localhost. They always attach an
Origin header, though, so we accept a browser request only when its Origin is the dashboard's own
address. Scripts and tests send no Origin and are allowed: they already run on this machine.
"""

import os

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

_PORT = os.environ.get("KAIRA_PUBLIC_PORT", "8765")
_DEFAULT = f"http://localhost:{_PORT},http://127.0.0.1:{_PORT},http://localhost:5173,http://127.0.0.1:5173"
ALLOWED_ORIGINS = {o.strip().rstrip("/") for o in os.environ.get("KAIRA_ALLOWED_ORIGINS", _DEFAULT).split(",")
                   if o.strip()}

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def origin_allowed(origin: str | None) -> bool:
    if origin is None:
        return True  # not a browser
    return origin.rstrip("/") in ALLOWED_ORIGINS


class OriginGuard(BaseHTTPMiddleware):
    """Rejects state-changing API calls from other websites (CSRF)."""

    async def dispatch(self, request: Request, call_next):
        if request.method not in SAFE_METHODS and request.url.path.startswith("/api/"):
            if not origin_allowed(request.headers.get("origin")):
                return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)
