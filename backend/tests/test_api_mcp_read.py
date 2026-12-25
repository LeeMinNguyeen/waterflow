"""/v1/mcp: what a connected AI app can read, and that it reads nothing else."""
import json

import pytest

from api_helpers import _account, _book, _expense, auth, signed_up
from test_api_mcp import allow, approve, exchange, on, registered  # noqa: F401  (on: the server's switch)

NEW = "2026-07-28"
OLD = "2025-11-25"


def rpc(client, token, method, params=None, version=OLD):
    params = dict(params or {})
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": version}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if version == NEW:
        headers["Mcp-Method"] = method
        if method == "tools/call":
            headers["Mcp-Name"] = params["name"]
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": NEW,
                           "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
                           "io.modelcontextprotocol/clientCapabilities": {}}
    return client.post("/v1/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def call(client, token, tool, **arguments):
    result = rpc(client, token, "tools/call", {"name": tool, "arguments": arguments}).json()["result"]
    return json.loads(result["content"][0]["text"]), result.get("isError", False)


def connected(client, books=1):
    user = signed_up(client)
    made = [_book(client, user) for _ in range(books)]
    for book in made:
        allow(client, user, book)
    app = registered(client)
    token = exchange(client, app, approve(client, user, app, made)["code"][0]).json()["access_token"]
    return user, made, token


def test_no_token_points_to_the_sign_in(client):
    for token in (None, "nope", signed_up(client)):
        r = rpc(client, token, "tools/list")
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == (
            'Bearer resource_metadata="http://testserver/.well-known/oauth-protected-resource/v1/mcp"')


@pytest.mark.parametrize("version", [OLD, NEW])
def test_an_app_lists_the_tools_and_reads(client, version):
    user, (book,), token = connected(client)
    _account(client, user, book, name="Wallet", opening_balance=12345)
    if version == OLD:
        r = rpc(client, token, "initialize", {"protocolVersion": OLD, "capabilities": {},
                                              "clientInfo": {"name": "t", "version": "1"}})
        assert r.json()["result"]["serverInfo"]["name"] == "Waterflow", r.text
    r = rpc(client, token, "tools/list", version=version)
    assert r.status_code == 200, r.text
    tools = r.json()["result"]["tools"]
    assert {"list_books", "accounts", "transactions", "monthly", "loans", "card_installments"} <= {t["name"] for t in tools}
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    r = rpc(client, token, "tools/call", {"name": "accounts", "arguments": {}}, version=version)
    assert r.status_code == 200, r.text
    assert "Wallet" in r.json()["result"]["content"][0]["text"]
    for tool in ("monthly", "loans", "card_installments", "budgets", "upcoming", "people", "transactions"):
        answer, failed = call(client, token, tool)
        assert not failed, (tool, answer)


def test_there_is_only_post_and_a_small_body(client):
    user, books, token = connected(client)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    assert client.get("/v1/mcp", headers=headers).status_code == 405
    assert client.post("/v1/mcp", headers=headers, content=b" " * 70_000).status_code == 413


def test_only_granted_and_still_allowed_books_are_read(client):
    user, (first, second), token = connected(client, books=2)
    other = _book(client, user)          # the user's own, not chosen for the app
    allow(client, user, other)
    _account(client, user, other, name="Secret")
    listed, _ = call(client, token, "list_books")
    assert {b["id"] for b in listed["books"]} == {first, second}
    someone, (theirs,), _ = connected(client)
    for wanted in (other, theirs, "nothing"):
        answer, failed = call(client, token, "accounts", book=wanted)
        assert failed and "Secret" not in json.dumps(answer)
    assert call(client, token, "accounts")[1]                       # two books: which one
    assert not call(client, token, "accounts", book=second)[1]
    allow(client, user, second, on=False)
    assert call(client, token, "accounts", book=second)[1]
    assert not call(client, token, "accounts")[1]                   # one left


def test_an_app_is_slowed_down(client):
    from app.api.routes.v1 import mcp
    from app.core import sign_in
    user, books, token = connected(client)
    saved, mcp.calls = mcp.calls, sign_in.RateLimit(1, 60)
    try:
        assert rpc(client, token, "tools/list").status_code == 200
        assert rpc(client, token, "tools/list").status_code == 429
    finally:
        mcp.calls = saved


def test_months_group_as_the_totals_do_and_list_the_empty_ones(client):
    user, (book,), token = connected(client)
    account = _account(client, user, book, opening_balance=10_000_000)
    _expense(client, user, book, account, 500)
    answer, failed = call(client, token, "monthly", months=3)
    assert not failed
    first, _, this = answer["months"]
    assert (first["spent"], first["income"]) == ("0 VND", "0 VND")
    assert this["spent"] == "500 VND"
    assert answer["month_with_the_most_spending"] == {"month": this["month"], "spent": "500 VND"}


def test_a_user_with_many_reads_waiting_is_told_to_try_again(client):
    from app.api.routes.v1 import mcp
    user, books, token = connected(client)
    saved, mcp.MAX_WAITING = mcp.MAX_WAITING, 0
    try:
        answer, failed = call(client, token, "list_books")
    finally:
        mcp.MAX_WAITING = saved
    assert failed and "try again" in answer["error"]
