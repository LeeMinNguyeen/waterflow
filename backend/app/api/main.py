"""The server: the API under /v1, and the web app's files for everything else.
Run for development: uvicorn app.api.main:app --reload
"""
import logging
import os
from urllib.parse import urlsplit

from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
from starlette.routing import Route

from app.api import errors
from app.api.deps import get_public_db
from app.api.proxy import Forwarded
from app.api.routes.v1 import (accounts, admin, ai, assistant, books, budgets, calendar, categories, contacts, dashboard, installments, me,
                               members, mcp, mcp_changes, mcp_oauth, recurring, reference, restore, sign_in, transactions, upcoming)
from app.core import updates, users
from app.core.settings import settings

# Additive changes only within /v1: a client that needs something newer checks api_version.
API_VERSION = 1
SERVER_VERSION = updates.current_version()



class _WithoutSecrets(logging.Filter):
    """uvicorn's access log, minus query strings (reset and invite links carry their secret there) and calendar links'
    tokens."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = args[2].split("?", 1)[0]
            if path.startswith("/v1/calendar/"):
                path = "/v1/calendar/…"
            record.args = (*args[:2], path, *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_WithoutSecrets())

if os.environ.get("LAUNCHER_ALIVE_FD"):
    users.watch_launcher(int(os.environ["LAUNCHER_ALIVE_FD"]))

app = FastAPI(title="Waterflow API", docs_url=None, redoc_url=None, openapi_url="/v1/openapi.json")
errors.install(app)

# Added before the middlewares below, so it's innermost and sees each answer whole: its size floor works. Backups are
# compressed already.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6,
                   exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/x-tar", "application/octet-stream"))

# Uploads refused by size before FastAPI reads the whole body (to disk, for a file), which it does before any check of
# who's asking. OAUTH needs no account, and the token route takes a form, which would accept a file.
MAX_BODY = 2**20
RESTORES = {"/v1/admin/restore", "/v1/setup/restore"}
OAUTH = {"/v1/oauth/token": "application/x-www-form-urlencoded", "/v1/oauth/register": "application/json"}


class BodyLimit:
    """No body is read past MAX_BODY, counted as it arrives: FastAPI holds a whole one in memory before it checks who's
    asking. Restores have their own limit below."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (scope["method"] == "POST" and scope["path"] in RESTORES):
            return await self.app(scope, receive, send)
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            body += message.get("body", b"")
            if len(body) > MAX_BODY:
                refusal = JSONResponse({"detail": "request_too_large"}, status_code=413)
                return await refusal(scope, receive, send)
            more = message.get("more_body", False)
        # one message: replaying each piece as it came would hold up the event loop
        read = [message] if more else [{"type": "http.request", "body": bytes(body), "more_body": False}]

        async def again():
            return read.pop() if read else await receive()

        await self.app(scope, again, send)


app.add_middleware(BodyLimit)


@app.middleware("http")
async def refuse_oversized_uploads(request: Request, call_next):
    path = request.url.path
    if request.method == "POST" and (path in RESTORES or path in OAUTH):
        length = request.headers.get("content-length", "")
        limit = 16 * 1024 if path in OAUTH else restore.MAX_DUMP + restore.MAX_PURGED + 2**20
        if "transfer-encoding" in request.headers or not length.isdigit() or int(length) > limit:
            return JSONResponse({"detail": "restore_too_large"} if path in RESTORES else {"error": "invalid_request"},
                                status_code=413)
        if path in OAUTH and request.headers.get("content-type", "").split(";")[0].strip().lower() != OAUTH[path]:
            return JSONResponse({"error": "invalid_request"}, status_code=415)
    return await call_next(request)


# Only this server's own web app may call the API from a browser: browsers send Origin, so a copy of the web app
# hosted anywhere else is refused before anything runs. Phones send no Origin. Behind a reverse proxy the browser's
# address is in Host (Caddy, Tailscale and Cloudflare Tunnel keep it) or X-Forwarded-Host, which Vite's proxy also
# sends in development.
def own_origin(origin: str, request: Request) -> bool:
    host = urlsplit(origin).netloc.lower()
    allowed = {request.headers.get("host", ""), *request.headers.get("x-forwarded-host", "").split(",")}
    return bool(host) and host in {h.strip().lower() for h in allowed if h.strip()}


@app.middleware("http")
async def own_web_app_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.url.path.startswith("/v1/") and origin is not None and not own_origin(origin, request):
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403, headers={"Cache-Control": "no-store"})
    return await call_next(request)


# MUI's styling (Emotion) adds <style> tags at runtime; QR codes are data: images.
CSP = "; ".join([
    "default-src 'self'", "connect-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:", "font-src 'self'", "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'",
])


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/v1/"):
        # Personal finance data: no cache anywhere may keep a response.
        response.headers["Cache-Control"] = "no-store"
    else:
        response.headers["Content-Security-Policy"] = CSP
        immutable = request.url.path.startswith("/assets/") and response.status_code in (200, 206)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"     # reset and invite links carry secrets
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


app.add_middleware(Forwarded)     # added last, so the others see the client it works out

v1 = APIRouter(prefix="/v1")


@v1.get("/health")
def health() -> dict:
    return {"ok": True}


class Instance(BaseModel):
    name: str
    server_version: str
    api_version: int
    signup: str             # invite | open
    setup_needed: bool      # no admin yet
    account_purge: Literal["on", "off"]    # off: closed accounts aren't deleted after their 30 days
    usage_stats: Literal["on", "off"]      # on: the admin collects counts of people and features used


@v1.get("/instance")
def instance(db: Session = Depends(get_public_db)) -> Instance:
    row = db.execute(text("select * from instance_info()")).mappings().one()
    purge = "on" if db.execute(text("select account_purge_on()")).scalar() else "off"
    counting = "on" if db.execute(text("select usage_on()")).scalar() else "off"
    return Instance(server_version=SERVER_VERSION, api_version=API_VERSION, account_purge=purge, usage_stats=counting, **row)


for module in (sign_in, admin, ai, assistant, restore, me, reference, books, members, accounts, contacts, categories, budgets,
               recurring, transactions, installments, dashboard, upcoming, calendar, mcp_oauth, mcp_changes):
    v1.include_router(module.router)
# An ASGI endpoint of the MCP library's, so not part of the router or of openapi.json.
app.router.routes.append(Route("/v1/mcp", mcp.Endpoint()))
app.include_router(v1)
app.include_router(mcp_oauth.well_known)


@app.api_route("/v1/{path:path}", methods=["GET", "POST", "PATCH", "PUT", "DELETE"], include_in_schema=False)
def unknown_api(path: str):
    return JSONResponse({"detail": "not_found"}, status_code=404)


@app.get("/{path:path}", include_in_schema=False)
def web(path: str):
    root = settings.web_dir.resolve()
    if not root.is_dir():
        return JSONResponse({"detail": "not_found"}, status_code=404)
    file = (root / path).resolve()
    if path and file.is_file() and file.is_relative_to(root):
        return FileResponse(file)
    if path.startswith("assets/"):       # a file of an earlier build: the page asking for it has to reload
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return FileResponse(root / "index.html")
