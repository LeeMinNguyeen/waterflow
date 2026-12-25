"""/v1/mcp drafting: an app prepares, only the signed-in user saves."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from api_helpers import _account, _book, auth, signed_up
from test_api_mcp import allow, approve, exchange, on, registered  # noqa: F401  (on: the server's switch)
from test_api_mcp_read import NEW, OLD, call, rpc
from test_schema import share

LUNCH = {"type": "expense", "amount": "45000", "account": "Wallet", "payee": "Pho"}


def writing(client, role_owner=True):
    user = signed_up(client)
    book = _book(client, user)
    _account(client, user, book, name="Wallet", opening_balance=100000)
    allow(client, user, book)
    assert client.put(f"/v1/books/{book}/mcp-changes", headers=auth(user),
                      json={"on": True, "confirm": True}).status_code == 204
    app = registered(client)
    code = approve(client, user, app, [book], write=[book])["code"][0]
    return user, book, exchange(client, app, code).json()["access_token"]


def names(client, token, version=OLD):
    return {t["name"] for t in rpc(client, token, "tools/list", version=version).json()["result"]["tools"]}


def waiting(client, user):
    return client.get("/v1/me/mcp/changes", headers=auth(user)).json()


def payees(client, user, book):
    return [t["payee"] for t in client.get(f"/v1/books/{book}/transactions", headers=auth(user)).json()["items"]
            if t["type"] == "expense"]


@pytest.mark.parametrize("version", [OLD, NEW])
def test_an_app_prepares_and_only_the_user_saves(client, version):
    user, book, token = writing(client)
    assert {"draft_transaction", "draft_transaction_edit", "accounts"} <= names(client, token, version)
    answer, failed = call(client, token, "draft_transaction", **LUNCH)
    assert not failed and answer["saved"] is False, answer
    assert payees(client, user, book) == []
    [change] = waiting(client, user)
    assert answer["review_at"] == f"http://testserver/waiting/{change['id']}"
    assert (change["app"], change["book_id"], change["can_save"], change["saved_at"]) == ("Claude", book, True, None)
    assert change["steps"][0]["payee"] == "Pho"
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["waiting"] == 1

    again, _ = call(client, token, "draft_transaction", **LUNCH)
    assert again["review_at"] == answer["review_at"] and len(waiting(client, user)) == 1
    assert "nothing was added" in again["already_waiting"] and "already_waiting" not in answer

    # The app's token saves nothing.
    r = client.post(f"/v1/me/mcp/changes/{change['id']}/save", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    other = signed_up(client)
    path = f"/v1/me/mcp/changes/{change['id']}"
    assert client.post(path + "/save", headers=auth(other)).status_code == 404
    assert client.delete(path, headers=auth(other)).status_code == 404

    assert client.post(path + "/save", headers=auth(user)).status_code == 204
    assert client.post(path + "/save", headers=auth(user)).status_code == 204
    assert payees(client, user, book) == ["Pho"]
    [t] = [t for t in client.get(f"/v1/books/{book}/transactions", headers=auth(user)).json()["items"]
           if t["payee"] == "Pho"]
    assert t["ai_added_for"]
    assert client.delete(path, headers=auth(user)).status_code == 404
    assert client.get("/v1/me/mcp", headers=auth(user)).json()["waiting"] == 0


def test_an_edit_of_something_changed_meanwhile_is_refused_and_one_can_be_discarded(client):
    user, book, token = writing(client)
    call(client, token, "draft_account_edit", account="Wallet", new_name="Cash")
    [change] = waiting(client, user)
    [wallet] = [a for a in client.get(f"/v1/books/{book}/accounts", headers=auth(user)).json() if a["name"] == "Wallet"]
    assert client.patch(f"/v1/books/{book}/accounts/{wallet['id']}", headers=auth(user),
                        json={"version": wallet["version"], "note": "mine"}).status_code == 200
    r = client.post(f"/v1/me/mcp/changes/{change['id']}/save", headers=auth(user))
    assert (r.status_code, r.json()["detail"]) == (409, "conflict")
    assert client.delete(f"/v1/me/mcp/changes/{change['id']}", headers=auth(user)).status_code == 204
    assert waiting(client, user) == []


def test_a_read_only_connection_gets_no_drafting_tools(client):
    user = signed_up(client)
    book = _book(client, user)
    allow(client, user, book)
    app = registered(client)
    token = exchange(client, app, approve(client, user, app, [book])["code"][0]).json()["access_token"]
    assert not any(n.startswith("draft_") for n in names(client, token))
    answer, failed = call(client, token, "draft_person", name="Minh")
    assert failed and "takes changes" in answer["error"]
    assert waiting(client, user) == []


def test_switching_changes_off_stops_drafting_and_drops_what_waits(client):
    user, book, token = writing(client)
    call(client, token, "draft_person", name="Minh")
    client.put(f"/v1/books/{book}/mcp-changes", headers=auth(user), json={"on": False})
    assert waiting(client, user) == []
    answer, failed = call(client, token, "draft_person", name="Minh")
    assert failed and "takes changes" in answer["error"]


def test_no_more_than_fifty_wait_for_one_app(client, monkeypatch):
    from app.domain import mcp_changes
    monkeypatch.setattr(mcp_changes, "WAITING", 2)
    user, _, token = writing(client)
    for name in ("A", "B"):
        assert not call(client, token, "draft_person", name=name)[1]
    answer, failed = call(client, token, "draft_person", name="C")
    assert failed and "waiting" in answer["error"] and len(waiting(client, user)) == 2


def test_old_ones_are_gone_and_nothing_saves_while_the_server_has_it_off(client, database):
    user, _, token = writing(client)
    call(client, token, "draft_person", name="Minh")
    [change] = waiting(client, user)
    path = f"/v1/me/mcp/changes/{change['id']}/save"
    with database.connect() as c:
        c.execute(text("update instance_settings set mcp_on = false"))
    r = client.post(path, headers=auth(user))
    assert (r.status_code, r.json()["detail"]) == (409, "mcp_off")
    with database.connect() as c:
        c.execute(text("update mcp_drafts set created_at = now() - interval '8 days' where id = :i"), {"i": change["id"]})
    assert waiting(client, user) == []
    assert client.post(path, headers=auth(user)).status_code == 404


def test_an_edit_drafted_again_after_the_record_changed_is_a_new_one(client):
    user, book, token = writing(client)
    first, _ = call(client, token, "draft_account_edit", account="Wallet", new_name="Cash")
    [wallet] = [a for a in client.get(f"/v1/books/{book}/accounts", headers=auth(user)).json() if a["name"] == "Wallet"]
    assert client.patch(f"/v1/books/{book}/accounts/{wallet['id']}", headers=auth(user),
                        json={"version": wallet["version"], "note": "mine"}).status_code == 200
    second, _ = call(client, token, "draft_account_edit", account="Wallet", new_name="Cash")
    assert second["review_at"] != first["review_at"]
    newest = second["review_at"].rsplit("/", 1)[1]
    assert client.post(f"/v1/me/mcp/changes/{newest}/save", headers=auth(user)).status_code == 204


def test_saves_at_the_same_moment_write_once_and_all_succeed(client):
    user, book, token = writing(client)
    call(client, token, "draft_account_edit", account="Wallet", new_name="Cash")
    [change] = waiting(client, user)
    with ThreadPoolExecutor(3) as pool:
        codes = [r.status_code for r in pool.map(
            lambda _: client.post(f"/v1/me/mcp/changes/{change['id']}/save", headers=auth(user)), range(3))]
    assert codes == [204, 204, 204]


def test_a_new_person_and_their_loan_save_together_or_not_at_all(client, database):
    user, book, token = writing(client)
    _account(client, user, book, name="Spare")     # no transactions, so its currency can still change
    loan = {"what": "i_lent", "person": "Minh", "amount": "20000", "account": "Spare"}
    call(client, token, "draft_lending", **loan)
    [change] = waiting(client, user)
    path = f"/v1/me/mcp/changes/{change['id']}/save"
    assert len(change["steps"]) == 2
    with database.connect() as c:
        c.execute(text("update accounts set currency = 'USD' where book_id = :b and name = 'Spare'"), {"b": book})
    assert client.post(path, headers=auth(user)).status_code == 409
    assert client.get(f"/v1/books/{book}/contacts", headers=auth(user)).json() == []
    with database.connect() as c:
        c.execute(text("update accounts set currency = 'VND' where book_id = :b and name = 'Spare'"), {"b": book})
    assert client.post(path, headers=auth(user)).status_code == 204
    assert [p["name"] for p in client.get(f"/v1/books/{book}/contacts", headers=auth(user)).json()] == ["Minh"]
    assert waiting(client, user)[0]["saved_at"]


def test_a_member_made_a_viewer_saves_nothing(client, database):
    owner, book, _ = writing(client)
    member = signed_up(client)
    ids = [uuid.UUID(client.get("/v1/me", headers=auth(u)).json()["id"]) for u in (owner, member)]
    share(ids[0], book, ids[1], "editor")
    app = registered(client)
    code = approve(client, member, app, [book], write=[book])["code"][0]
    token = exchange(client, app, code).json()["access_token"]
    call(client, token, "draft_person", name="Minh")
    [change] = waiting(client, member)
    with database.connect() as c:
        c.execute(text("update book_members set role = 'viewer' where book_id = :b and role = 'editor'"), {"b": book})
    r = client.post(f"/v1/me/mcp/changes/{change['id']}/save", headers=auth(member))
    assert r.status_code == 404
    assert client.get(f"/v1/books/{book}/contacts", headers=auth(owner)).json() == []


def test_the_same_request_for_a_recreated_account_is_a_new_change(client):
    user, book, token = writing(client)
    first, _ = call(client, token, "draft_transaction", **LUNCH)
    [wallet] = [a for a in client.get(f"/v1/books/{book}/accounts", headers=auth(user)).json() if a["name"] == "Wallet"]
    assert client.patch(f"/v1/books/{book}/accounts/{wallet['id']}", headers=auth(user),
                        json={"version": wallet["version"], "name": "Old wallet"}).status_code == 200
    _account(client, user, book, name="Wallet")
    second, _ = call(client, token, "draft_transaction", **LUNCH)
    assert second["review_at"] != first["review_at"]


def test_a_repeated_request_for_a_new_person_and_loan_adds_nothing(client):
    user, _, token = writing(client)
    loan = {"what": "i_lent", "person": "Minh", "amount": "20000", "account": "Wallet"}
    first, _ = call(client, token, "draft_lending", **loan)
    again, _ = call(client, token, "draft_lending", **loan)
    assert again["review_at"] == first["review_at"] and len(waiting(client, user)) == 1


def test_an_app_prepares_a_new_category_with_its_record(client):
    user, book, token = writing(client)
    arguments = {k: v for k, v in LUNCH.items() if k != "category"} | {"new_category": "Pets"}
    answer, failed = call(client, token, "draft_transaction", **arguments)
    assert not failed, answer
    again, _ = call(client, token, "draft_transaction", **arguments)
    assert again["review_at"] == answer["review_at"]
    [change] = waiting(client, user)
    assert [r["type"] for r in change["records"]] == ["category", "transaction"]
    assert client.post(f"/v1/me/mcp/changes/{change['id']}/save", headers=auth(user)).status_code == 204
    categories = client.get(f"/v1/books/{book}/categories", headers=auth(user)).json()
    [made] = [c for c in categories if c["name"] == "Pets"]
    items = client.get(f"/v1/books/{book}/transactions", headers=auth(user)).json()["items"]
    assert [t["category_id"] for t in items if t["payee"] == "Pho"] == [made["id"]]


def test_a_retried_change_is_not_doubled_once_its_new_category_exists(client):
    user, book, token = writing(client)
    first = {k: v for k, v in LUNCH.items() if k != "category"} | {"new_category": "Pets"}
    second = first | {"payee": "Vet"}
    a, _ = call(client, token, "draft_transaction", **first)
    b, _ = call(client, token, "draft_transaction", **second)
    one = a["review_at"].rsplit("/", 1)[1]
    assert client.post(f"/v1/me/mcp/changes/{one}/save", headers=auth(user)).status_code == 204
    again, _ = call(client, token, "draft_transaction", **second)
    assert again["review_at"] == b["review_at"] and "already_waiting" in again
