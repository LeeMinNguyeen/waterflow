"""AI apps signing in to read books: OAuth 2.1 with PKCE, where an app registers itself and a signed-in user approves
it for chosen books. Also the server's and each book's switch, and a user's connections. The database checks codes,
tokens and who may do what (the mcp_* functions)."""
import base64
import ipaddress
import re
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_public_db
from app.api.routes.v1.books import get_book
from app.core import sign_in as si
from app.core import updates
from app.core.auth import Caller, current_caller
from app.domain import mcp_changes
from app.domain.assistant_book import HIDDEN

router = APIRouter()
well_known = APIRouter(prefix="/.well-known", include_in_schema=False)

# AI services call from a few addresses of their own, shared by all their users.
registrations = si.RateLimit(30, 60 * 60)
token_requests = si.RateLimit(600, 15 * 60)
approvals = si.RateLimit(20, 15 * 60)

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")


def origin(request: Request) -> str:
    """The address the server was reached at."""
    return str(request.base_url).rstrip("/")


def resource(request: Request) -> str:
    return origin(request) + "/v1/mcp"


def _return_address(uri: str) -> str | None:
    """The address as it's stored and compared, None when a code may not be sent there. https, or http on this
    computer, where the port doesn't count: an app listens on whichever is free (RFC 8252)."""
    if len(uri) > 500 or not uri.isascii() or any(c <= " " or c in "\\\x7f" for c in uri):
        return None
    try:
        u = urlsplit(uri)
        host, _ = u.hostname, u.port
    except ValueError:
        return None
    if not host or "%" in host or u.fragment or "@" in u.netloc:
        return None
    if u.scheme == "http" and host in LOOPBACK:
        return urlunsplit(("http", f"[{host}]" if ":" in host else host, u.path, u.query, ""))
    return uri if u.scheme == "https" else None


def _network(request: Request) -> str:
    """The caller's address, or its /64 for IPv6, where one caller has that many."""
    host = request.client.host if request.client else "unknown"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if ip.version == 4:
        return host
    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network((ip, 64), strict=False))


def _on(db: Session) -> bool:
    return db.execute(text("select mcp_on()")).scalar()


def _oauth_error(error: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status)


@well_known.get("/oauth-protected-resource")
@well_known.get("/oauth-protected-resource/v1/mcp")
def protected_resource(request: Request, db: Session = Depends(get_public_db)) -> dict:
    if not _on(db):
        raise HTTPException(404, "not_found")
    return {"resource": resource(request), "authorization_servers": [origin(request)],
            "bearer_methods_supported": ["header"], "resource_name": "Waterflow"}


@well_known.get("/oauth-authorization-server")
def authorization_server(request: Request, db: Session = Depends(get_public_db)) -> dict:
    if not _on(db):
        raise HTTPException(404, "not_found")
    at = origin(request)
    return {"issuer": at, "authorization_endpoint": f"{at}/connect", "token_endpoint": f"{at}/v1/oauth/token",
            "registration_endpoint": f"{at}/v1/oauth/register", "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
            "authorization_response_iss_parameter_supported": True}


@router.post("/oauth/register", status_code=201)
def register(request: Request, body: Annotated[dict[str, Any], Body()], db: Session = Depends(get_public_db)):
    """RFC 7591. Public clients only: PKCE stands in for a client secret."""
    if not _on(db):
        raise HTTPException(404, "not_found")
    if not registrations.allow(_network(request)):
        return _oauth_error("slow_down", 429)
    uris = body.get("redirect_uris")
    if not (isinstance(uris, list) and 1 <= len(uris) <= 5 and all(isinstance(u, str) for u in uris)):
        return _oauth_error("invalid_redirect_uri")
    stored = [_return_address(u) for u in uris]
    if None in stored:
        return _oauth_error("invalid_redirect_uri")
    name = body.get("client_name")
    name = "".join(c for c in name if c not in HIDDEN and c.isprintable()).strip()[:100] if isinstance(name, str) else ""
    name = name or urlsplit(uris[0]).hostname[:100]
    client = db.execute(text("select mcp_register_client(:n, :u)"), {"n": name, "u": stored}).scalar()
    db.commit()
    return {"client_id": str(client), "client_name": name, "redirect_uris": uris, "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}


class Ask(BaseModel):
    """What the app put in the address of the page that asks the user."""
    client_id: UUID
    redirect_uri: str = Field(max_length=500)
    response_type: str
    code_challenge: str
    code_challenge_method: str
    state: str | None = Field(None, max_length=2000)
    resource: str | None = Field(None, max_length=500)


def _app_asking(db: Session, request: Request, ask: Ask) -> str:
    row = db.execute(text("select * from mcp_client(:c)"), {"c": ask.client_id}).first()
    if (row is None or _return_address(ask.redirect_uri) not in row.redirect_uris or ask.response_type != "code"
            or ask.code_challenge_method != "S256" or not CHALLENGE.fullmatch(ask.code_challenge)
            or ask.resource not in (None, resource(request))):
        raise HTTPException(400, "mcp_request_invalid")
    return row.name


BOOKS = ("select b.id, b.name, m.role::text as role, b.mcp_allowed_at is not null as allowed,"
         " b.mcp_write_allowed_at is not null as changes,"
         " exists (select 1 from book_members o where o.book_id = b.id and o.user_id <> m.user_id"
         " and o.accepted_at is not null) as shared"
         " from books b join book_members m on m.book_id = b.id and m.user_id = current_app_user()"
         " where m.accepted_at is not null order by b.archived_at nulls first, b.created_at")


class McpBook(BaseModel):
    id: UUID
    name: str
    role: str
    allowed: bool           # by an owner, for AI apps
    changes: bool           # an owner also lets them prepare changes
    shared: bool            # someone else is a member too


class Consent(BaseModel):
    app: str                # the name the app gave itself
    sends_to: str           # the host the user is sent back to
    books: list[McpBook]


def _books(db: Session) -> list[McpBook]:
    return [McpBook(**r) for r in db.execute(text(BOOKS)).mappings()]


@router.get("/oauth/authorize")
def consent(ask: Annotated[Ask, Query()], request: Request, db: Session = Depends(get_db)) -> Consent:
    if not _on(db):
        raise HTTPException(409, "mcp_off")
    name = _app_asking(db, request, ask)
    return Consent(app=name, sends_to=urlsplit(ask.redirect_uri).hostname, books=_books(db))


class Answer(Ask):
    approve: bool
    books: list[UUID] = Field(default_factory=list, max_length=200)
    write: list[UUID] = Field(default_factory=list, max_length=200)     # of books: may prepare changes


class Redirect(BaseModel):
    redirect: str           # where the browser goes next


@router.post("/oauth/authorize")
def answer(body: Answer, request: Request, caller: Caller = Depends(current_caller),
           db: Session = Depends(get_db)) -> Redirect:
    if not approvals.allow(str(caller.id)):
        raise HTTPException(429, "rate_limited")
    _app_asking(db, request, body)
    if body.approve:
        code, digest = si.new_token()
        db.execute(text("select mcp_approve(:c, :r, :res, :code, :ch, :books, :s, cast(:w as uuid[]))"),
                   {"c": body.client_id, "r": _return_address(body.redirect_uri), "res": resource(request),
                    "code": digest, "ch": body.code_challenge, "books": body.books, "s": caller.token_sha256,
                    "w": body.write})
        db.commit()
        back = {"code": code}
    else:
        back = {"error": "access_denied"}
    if body.state is not None:
        back["state"] = body.state
    u = urlsplit(body.redirect_uri)
    query = urlencode([*parse_qsl(u.query, keep_blank_values=True), *back.items(), ("iss", origin(request))])
    return Redirect(redirect=urlunsplit((u.scheme, u.netloc, u.path, query, "")))


@router.post("/oauth/token")
def token(request: Request, grant_type: Annotated[str, Form()] = "", client_id: Annotated[str, Form()] = "",
          code: Annotated[str, Form()] = "", redirect_uri: Annotated[str, Form()] = "",
          code_verifier: Annotated[str, Form()] = "", refresh_token: Annotated[str, Form()] = "",
          asked: Annotated[str | None, Form(alias="resource")] = None, db: Session = Depends(get_public_db)):
    if not token_requests.allow(request.client.host if request.client else "unknown"):
        return _oauth_error("slow_down", 429)
    # Not invalid_grant: the app would throw its tokens away.
    if not _on(db):
        return _oauth_error("temporarily_unavailable", 503)
    try:
        client = UUID(client_id)
    except ValueError:
        return _oauth_error("invalid_client", 401)
    if db.execute(text("select 1 from mcp_client(:c)"), {"c": client}).first() is None:
        return _oauth_error("invalid_client", 401)
    if asked and "\x00" in asked:
        return _oauth_error("invalid_target")
    access, access_hash = si.new_token()
    refresh, refresh_hash = si.new_token()
    new = {"c": client, "res": asked, "a": access_hash, "f": refresh_hash}
    if grant_type == "authorization_code":
        if not VERIFIER.fullmatch(code_verifier):
            return _oauth_error("invalid_request")
        challenge = base64.urlsafe_b64encode(si.sha256(code_verifier)).rstrip(b"=").decode()
        ok = db.execute(text("select mcp_exchange_code(:code, :c, :r, :ch, :res, :a, :f)"),
                        new | {"code": si.sha256(code), "r": _return_address(redirect_uri), "ch": challenge}).scalar()
    elif grant_type == "refresh_token":
        ok = db.execute(text("select mcp_refresh(:c, :old, :res, :a, :f)"),
                        new | {"old": si.token_hash(refresh_token)}).scalar()
    else:
        return _oauth_error("unsupported_grant_type")
    db.commit()         # also when refused: a code or token used again has ended its connection
    if not ok:
        return _oauth_error("invalid_grant")
    return {"access_token": access, "token_type": "Bearer", "expires_in": 3600, "refresh_token": refresh}


class Switch(BaseModel):
    on: bool


class BookSwitch(Switch):
    confirm: bool = False


@router.put("/admin/mcp", status_code=204)
def switch_server(body: Switch, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select admin_set_mcp(:on)"), {"on": body.on})
    db.commit()
    return Response(status_code=204)


@router.put("/books/{book_id}/mcp-changes", status_code=204)
def switch_book_changes(book_id: UUID, body: BookSwitch, db: Session = Depends(get_db)) -> Response:
    get_book(db, book_id)
    db.execute(text("select set_book_mcp_write(:b, :on, :c)"), {"b": book_id, "on": body.on, "c": body.confirm})
    db.commit()
    return Response(status_code=204)


@router.put("/books/{book_id}/mcp", status_code=204)
def switch_book(book_id: UUID, body: BookSwitch, db: Session = Depends(get_db)) -> Response:
    get_book(db, book_id)
    db.execute(text("select set_book_mcp(:b, :on, :c)"), {"b": book_id, "on": body.on, "c": body.confirm})
    db.commit()
    return Response(status_code=204)


class Connection(BaseModel):
    id: UUID
    app: str
    sends_to: str
    created_at: datetime
    last_used_at: datetime
    books: list[UUID]
    write: list[UUID]       # of books: may prepare changes


class Mcp(BaseModel):
    on: bool                # the server's switch
    address: str            # what to copy into the AI app
    guide_url: str | None   # the project's page on connecting one; None: unset
    books: list[McpBook]
    connections: list[Connection]
    waiting: int            # changes prepared and not saved yet


@router.get("/me/mcp")
def mine(request: Request, db: Session = Depends(get_db)) -> Mcp:
    rows = db.execute(text(
        "select c.id, c.client_name, c.redirect_uri, c.created_at, c.last_used_at,"
        " array(select b.book_id from mcp_connection_books b where b.connection_id = c.id) as books,"
        " array(select b.book_id from mcp_connection_books b where b.connection_id = c.id and b.can_write) as write"
        " from mcp_connections c where c.activated_at is not null order by c.created_at, c.id"))
    waiting = db.execute(text(f"select count(*) from mcp_drafts where saved_at is null and {mcp_changes.KEPT}")).scalar()
    return Mcp(on=_on(db), waiting=waiting, address=resource(request), guide_url=updates.docs_url("how-it-works/ai-apps"), books=_books(db), connections=[
        Connection(id=r.id, app=r.client_name, sends_to=urlsplit(r.redirect_uri).hostname, created_at=r.created_at,
                   last_used_at=r.last_used_at, books=r.books, write=r.write) for r in rows])


class Books(BaseModel):
    books: list[UUID] = Field(max_length=200)
    write: list[UUID] = Field(default_factory=list, max_length=200)     # of books; left out: none


@router.put("/me/mcp/connections/{connection_id}", status_code=204)
def change_books(connection_id: UUID, body: Books, db: Session = Depends(get_db)) -> Response:
    if not db.execute(text("select mcp_set_books(:i, :b, cast(:w as uuid[]))"),
                      {"i": connection_id, "b": body.books, "w": body.write}).scalar():
        raise HTTPException(404, "not_found")
    db.commit()
    return Response(status_code=204)


@router.delete("/me/mcp/connections/{connection_id}", status_code=204)
def disconnect(connection_id: UUID, db: Session = Depends(get_db)) -> Response:
    if db.execute(text("delete from mcp_connections where id = :i"), {"i": connection_id}).rowcount == 0:
        raise HTTPException(404, "not_found")
    db.commit()
    return Response(status_code=204)
