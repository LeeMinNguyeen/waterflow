"""An AI app signing in: register, the user approves, the code becomes tokens; and the switches and connections."""
import base64
import hashlib
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import text

from api_helpers import _book, auth, signed_up

BACK = "https://app.example.com/callback"
VERIFIER = "v" * 43
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
RESOURCE = "http://testserver/v1/mcp"


@pytest.fixture(autouse=True)
def on(database):
    from app.api.routes.v1 import mcp_oauth
    from app.core import sign_in
    saved = mcp_oauth.registrations, mcp_oauth.token_requests
    mcp_oauth.registrations = mcp_oauth.token_requests = sign_in.RateLimit(100_000, 60)
    with database.connect() as c:
        c.execute(text("update instance_settings set mcp_on = true"))
    yield
    mcp_oauth.registrations, mcp_oauth.token_requests = saved
    with database.connect() as c:
        c.execute(text("update instance_settings set mcp_on = false"))


def switch_server(database, value):
    with database.connect() as c:
        c.execute(text("update instance_settings set mcp_on = :v"), {"v": value})


def allow(client, user, book, on=True):
    return client.put(f"/v1/books/{book}/mcp", headers=auth(user), json={"on": on, "confirm": True})


def registered(client, uri=BACK, name="Claude"):
    r = client.post("/v1/oauth/register", json={"client_name": name, "redirect_uris": [uri], "scope": "ignored"})
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def ask(app, **over):
    return {"client_id": app, "redirect_uri": BACK, "response_type": "code", "code_challenge": CHALLENGE,
            "code_challenge_method": "S256", "state": "s&1", "resource": RESOURCE} | over


def approve(client, user, app, books, write=[], **over):
    r = client.post("/v1/oauth/authorize", headers=auth(user),
                    json=ask(app, **over) | {"approve": True, "books": books, "write": write})
    assert r.status_code == 200, r.text
    return parse_qs(urlsplit(r.json()["redirect"]).query)


def exchange(client, app, issued, **over):
    return client.post("/v1/oauth/token", data={"grant_type": "authorization_code", "client_id": app, "code": issued,
                                                "redirect_uri": BACK, "code_verifier": VERIFIER,
                                                "resource": RESOURCE} | over)


def refresh(client, app, token):
    return client.post("/v1/oauth/token",
                       data={"grant_type": "refresh_token", "client_id": app, "refresh_token": token})


def session(database, access):
    with database.connect() as c:
        return c.execute(text("select user_id from mcp_session(:a, :r)"),
                         {"a": hashlib.sha256(access.encode()).digest(), "r": RESOURCE}).scalar()


def test_the_setup_guide_is_the_project_s_page(client, monkeypatch):
    user = signed_up(client)
    monkeypatch.setenv("PROJECT_SITE_URL", "https://example.com/")
    mine = client.get("/v1/me/mcp", headers=auth(user)).json()
    assert mine["guide_url"] == "https://example.com/docs/how-it-works/ai-apps/"
    monkeypatch.delenv("PROJECT_SITE_URL")
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["guide_url"] is None


def set_up(client):
    user = signed_up(client)
    book = _book(client, user)
    assert allow(client, user, book).status_code == 204
    return user, book, registered(client)


def test_an_app_signs_in_and_is_listed_until_disconnected(client, database):
    user, book, app = set_up(client)
    seen = client.get("/v1/oauth/authorize", headers=auth(user), params=ask(app)).json()
    assert seen == {"app": "Claude", "sends_to": "app.example.com",
                    "books": [{"id": book, "name": "B", "role": "owner", "allowed": True, "changes": False,
                              "shared": False}]}
    back = approve(client, user, app, [book])
    assert back["state"] == ["s&1"] and back["iss"] == ["http://testserver"]
    tokens = exchange(client, app, back["code"][0])
    assert tokens.status_code == 200, tokens.text
    assert tokens.headers["cache-control"] == "no-store"
    first = tokens.json()
    assert (first["token_type"], first["expires_in"]) == ("Bearer", 3600)
    assert session(database, first["access_token"]) == user
    # An AI app's token is no sign-in.
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {first['access_token']}"}).status_code == 401
    second = refresh(client, app, first["refresh_token"]).json()
    assert session(database, second["access_token"]) == user
    assert refresh(client, app, first["refresh_token"]).json() == {"error": "invalid_grant"}

    mine = client.get("/v1/me/mcp", headers=auth(user)).json()
    assert mine["on"] and mine["address"] == RESOURCE
    [connection] = mine["connections"]
    assert (connection["app"], connection["sends_to"], connection["books"]) == ("Claude", "app.example.com", [book])

    other = signed_up(client)
    assert client.get("/v1/me/mcp", headers=auth(other)).json()["connections"] == []
    path = f"/v1/me/mcp/connections/{connection['id']}"
    assert client.delete(path, headers=auth(other)).status_code == 404
    assert client.delete(path, headers=auth(user)).status_code == 204
    assert session(database, second["access_token"]) is None


def test_refusing_sends_back_no_code(client):
    user, book, app = set_up(client)
    r = client.post("/v1/oauth/authorize", headers=auth(user), json=ask(app) | {"approve": False})
    back = parse_qs(urlsplit(r.json()["redirect"]).query)
    assert back["error"] == ["access_denied"] and "code" not in back
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["connections"] == []


@pytest.mark.parametrize("wrong", [{"redirect_uri": "https://evil.example.com/callback"}, {"response_type": "token"},
                                   {"code_challenge_method": "plain"}, {"code_challenge": "short"},
                                   {"client_id": str(uuid.uuid4())}, {"resource": "https://other.example.com/v1/mcp"}])
def test_a_wrong_request_is_never_sent_anywhere(client, wrong):
    user, book, app = set_up(client)
    for r in (client.get("/v1/oauth/authorize", headers=auth(user), params=ask(app, **wrong)),
              client.post("/v1/oauth/authorize", headers=auth(user),
                          json=ask(app, **wrong) | {"approve": False})):
        assert (r.status_code, r.json()) == (400, {"detail": "mcp_request_invalid"})


def test_only_a_signed_in_member_approves_and_only_allowed_books(client):
    user, book, app = set_up(client)
    body = ask(app) | {"approve": True, "books": [book]}
    assert client.post("/v1/oauth/authorize", json=body).status_code == 401
    other = signed_up(client)
    r = client.post("/v1/oauth/authorize", headers=auth(other), json=body)
    assert (r.status_code, r.json()) == (422, {"detail": "mcp_books_invalid"})
    assert allow(client, other, book).status_code == 404
    assert allow(client, user, book, on=False).status_code == 204
    r = client.post("/v1/oauth/authorize", headers=auth(user), json=body)
    assert r.json() == {"detail": "mcp_books_invalid"}
    r = client.put(f"/v1/books/{book}/mcp", headers=auth(user), json={"on": True})
    assert r.json() == {"detail": "mcp_confirm_required"}


def test_only_the_admin_switches_the_server(client, database):
    user = signed_up(client)
    with database.connect() as c:
        c.execute(text("update users set is_admin = false where id = :u"), {"u": user})
    r = client.put("/v1/admin/mcp", headers=auth(user), json={"on": False})
    assert r.json() == {"detail": "admin_only"}
    with database.connect() as c:
        c.execute(text("update users set is_admin = true where id = :u"), {"u": user})
    assert client.put("/v1/admin/mcp", headers=auth(user), json={"on": False}).status_code == 204
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["on"] is False


def test_off_the_server_offers_nothing_but_keeps_tokens(client, database):
    user, book, app = set_up(client)
    tokens = exchange(client, app, approve(client, user, app, [book])["code"][0]).json()
    switch_server(database, False)
    for path in ("oauth-protected-resource/v1/mcp", "oauth-authorization-server"):
        assert client.get(f"/.well-known/{path}").status_code == 404
    assert client.post("/v1/oauth/register", json={"redirect_uris": [BACK]}).status_code == 404
    assert client.get("/v1/oauth/authorize", headers=auth(user), params=ask(app)).json() == {"detail": "mcp_off"}
    assert refresh(client, app, tokens["refresh_token"]).status_code == 503
    switch_server(database, True)
    assert refresh(client, app, tokens["refresh_token"]).status_code == 200


def test_the_metadata_names_the_address_it_was_reached_at(client):
    host = {"Host": "money.example.com"}
    r = client.get("/.well-known/oauth-protected-resource/v1/mcp", headers=host).json()
    assert r["resource"] == "http://money.example.com/v1/mcp"
    assert r["authorization_servers"] == ["http://money.example.com"]
    r = client.get("/.well-known/oauth-authorization-server", headers=host).json()
    assert r["token_endpoint"] == "http://money.example.com/v1/oauth/token"
    assert r["authorization_endpoint"] == "http://money.example.com/connect"
    assert r["code_challenge_methods_supported"] == ["S256"]


@pytest.mark.parametrize("uri", ["http://app.example.com/cb", "javascript:alert(1)", "https://a@evil.example.com/cb",
                                 "https://app.example.com/cb#x", "https://evil.example.com\\@app.example.com/",
                                 "https:///cb", "https://%65vil.example.com/cb",
                                 "http://localhost.evil.example.com/cb", "https://app.example.com:x/"])
def test_an_app_cannot_register_an_unsafe_return_address(client, uri):
    r = client.post("/v1/oauth/register", json={"redirect_uris": [uri]})
    assert (r.status_code, r.json()) == (400, {"error": "invalid_redirect_uri"})


def test_an_app_on_this_computer_may_change_its_port(client):
    user = signed_up(client)
    book = _book(client, user)
    allow(client, user, book)
    app = registered(client, "http://localhost:3118/callback", name=None)
    now = "http://localhost:52000/callback"
    back = approve(client, user, app, [book], redirect_uri=now)
    assert exchange(client, app, back["code"][0], redirect_uri=now).status_code == 200
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["connections"][0]["app"] == "localhost"


@pytest.mark.parametrize("wrong,error", [
    ({"code_verifier": "w" * 43}, "invalid_grant"), ({"code_verifier": ""}, "invalid_request"),
    ({"redirect_uri": ""}, "invalid_grant"), ({"code": "nope"}, "invalid_grant"),
    ({"grant_type": "password"}, "unsupported_grant_type"), ({"client_id": "nope"}, "invalid_client"),
    ({"client_id": str(uuid.uuid4())}, "invalid_client")])
def test_a_wrong_token_request_gets_no_token(client, wrong, error):
    user, book, app = set_up(client)
    code = approve(client, user, app, [book])["code"][0]
    r = exchange(client, app, code, **wrong)
    assert r.json() == {"error": error} and r.status_code in (400, 401)


def test_a_code_used_twice_ends_the_connection_for_good(client, database):
    user, book, app = set_up(client)
    code = approve(client, user, app, [book])["code"][0]
    tokens = exchange(client, app, code).json()
    assert exchange(client, app, code).json() == {"error": "invalid_grant"}
    assert session(database, tokens["access_token"]) is None


@pytest.mark.parametrize("path", ["/v1/oauth/token", "/v1/oauth/register"])
def test_a_large_or_unsized_body_is_refused_unread(client, path):
    kind = {"content-type": "application/x-www-form-urlencoded" if path.endswith("token") else "application/json"}
    assert client.post(path, headers=kind, content=b"x" * 17_000).status_code == 413
    assert client.post(path, headers=kind, content=iter([b"x"])).status_code == 413
    assert client.post(path, files={"code": ("a", b"x")}).status_code == 415


def test_a_nul_in_the_resource_is_refused(client):
    user, book, app = set_up(client)
    assert exchange(client, app, "x", resource="a\x00").json() == {"error": "invalid_target"}


def test_the_owner_of_a_connection_changes_its_books(client, database):
    user, book, app = set_up(client)
    second = _book(client, user)
    exchange(client, app, approve(client, user, app, [book])["code"][0])
    [connection] = client.get("/v1/me/mcp", headers=auth(user)).json()["connections"]
    path = f"/v1/me/mcp/connections/{connection['id']}"

    def change(who, books):
        return client.put(path, headers=auth(who), json={"books": books})

    def read():
        return client.get("/v1/me/mcp", headers=auth(user)).json()["connections"][0]["books"]

    assert change(user, [second]).json() == {"detail": "mcp_books_invalid"}
    assert change(user, []).json() == {"detail": "mcp_books_invalid"}
    assert read() == [book]
    allow(client, user, second)
    other = signed_up(client)
    assert change(other, [second]).status_code == 404
    assert change(user, [second]).status_code == 204
    assert read() == [second]
    switch_server(database, False)
    assert change(user, [second]).json() == {"detail": "mcp_off"}


def test_a_book_with_another_member_says_it_is_shared(client, database):
    user, book, app = set_up(client)
    other = signed_up(client)
    with database.connect() as c:
        c.execute(text("insert into book_members (book_id, user_id, role, accepted_at) values (:b, :u, 'viewer', now())"),
                  {"b": book, "u": other})
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["books"][0]["shared"] is True


def test_an_ipv6_caller_is_limited_by_its_network():
    from types import SimpleNamespace

    from app.api.routes.v1.mcp_oauth import _network
    of = lambda host: _network(SimpleNamespace(client=SimpleNamespace(host=host)))
    assert of("2001:db8:1:2:aaaa::1") == of("2001:db8:1:2:bbbb::2") != of("2001:db8:1:3::1")
    assert of("192.0.2.7") == of("::ffff:192.0.2.7") == "192.0.2.7" != of("::ffff:192.0.2.8")
    assert of("x:y") == "x:y"


def test_changes_are_allowed_by_an_owner_and_chosen_book_by_book(client, database):
    user, book, app = set_up(client)
    other = _book(client, user)
    assert allow(client, user, other).status_code == 204
    ask_for = ask(app) | {"approve": True, "books": [book, other], "write": [book]}
    refused = client.post("/v1/oauth/authorize", headers=auth(user), json=ask_for)
    assert (refused.status_code, refused.json()["detail"]) == (422, "mcp_books_invalid")

    changes = f"/v1/books/{book}/mcp-changes"
    r = client.put(changes, headers=auth(user), json={"on": True})
    assert (r.status_code, r.json()["detail"]) == (422, "mcp_confirm_required")
    assert client.put(changes, headers=auth(user), json={"on": True, "confirm": True}).status_code == 204
    stranger = signed_up(client)
    assert client.put(changes, headers=auth(stranger), json={"on": True, "confirm": True}).status_code == 404
    shown = {b["id"]: b["changes"] for b in client.get("/v1/me/mcp", headers=auth(user)).json()["books"]}
    assert (shown[book], shown[other]) == (True, False)

    code = approve(client, user, app, [book, other], write=[book])["code"][0]
    assert exchange(client, app, code).status_code == 200
    [connection] = client.get("/v1/me/mcp", headers=auth(user)).json()["connections"]
    assert (sorted(connection["books"]), connection["write"]) == (sorted([book, other]), [book])

    path = f"/v1/me/mcp/connections/{connection['id']}"
    assert client.put(path, headers=auth(user), json={"books": [book], "write": [other]}).status_code == 422
    assert client.put(path, headers=auth(user), json={"books": [book]}).status_code == 204
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["connections"][0]["write"] == []
    assert client.put(path, headers=auth(user), json={"books": [book], "write": [book]}).status_code == 204
    assert client.put(changes, headers=auth(user), json={"on": False}).status_code == 204
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["connections"][0]["write"] == []
