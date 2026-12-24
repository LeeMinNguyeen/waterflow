import io
import json
import threading
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from api_helpers import auth, new_book_with_accounts, signed_up
from conftest import _url

KEY = "sk-server-secret"
SPEND = {"type": "expense", "amount": "45000", "account": "Cash", "payee": "Pho", "date": "2026-10-05"}


def say(*words):
    return [{"choices": [{"delta": {"content": w}}]} for w in words]


def call(tool, /, **arguments):
    """As OpenAI streams it: the arguments in pieces."""
    given = json.dumps(arguments)
    return [{"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": tool, "arguments": given[:5]}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": given[5:]}}]}}]}]


class Fake(BaseHTTPRequestHandler):
    script: list = []       # one answer a request: chunks, or a status to fail with
    seen: list = []
    hold: threading.Event | None = None
    titles: list = []       # the requests to name a chat, answered apart from the script
    title: list | int = 500

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if request["messages"][0]["content"].startswith("Write a title"):
            Fake.titles.append((self.headers.get("Authorization"), request))
            answer = Fake.title
        else:
            Fake.seen.append((self.headers.get("Authorization"), request))
            answer = Fake.script.pop(0) if Fake.script else say("ok")
        if Fake.hold:
            Fake.hold.wait(10)
        self.send_response(answer if isinstance(answer, int) else 200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if not isinstance(answer, int):
            for chunk in answer:
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def fake():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


@pytest.fixture(autouse=True)
def reset(database, monkeypatch):
    monkeypatch.setenv("AI_SECRET", "test secret")
    Fake.script, Fake.seen, Fake.hold = [], [], None
    Fake.titles, Fake.title = [], 500
    yield
    with database.connect() as c:
        c.execute(text("update ai_server set provider_id = null, key_ciphertext = null, confirmed_at = null,"
                       " confirmed_by = null, monthly_limit = 100,"
                       " own_keys = true, default_model = null"))
        c.execute(text("delete from ai_providers"))


class Book:
    def __init__(self, client, database, fake, server_key=True):
        self.client = client
        self.name = f"u{uuid.uuid4().hex[:10]}"
        self.user = signed_up(client, name=self.name)
        with database.connect() as c:
            c.execute(text("update users set is_admin = true where id = :u"), {"u": self.user})
        self.provider = client.post("/v1/admin/ai/providers", headers=auth(self.user),
                                    json={"name": uuid.uuid4().hex, "base_url": fake, "model": "m1"}).json()["id"]
        if server_key:
            r = client.put("/v1/admin/ai/server", headers=auth(self.user),
                           json={"provider_id": self.provider, "key": KEY, "confirmed": True})
            assert r.status_code == 204, r.text
        self.id, self.accounts = new_book_with_accounts(client, self.user)
        self.path = f"/v1/books/{self.id}"
        self.chat = str(uuid.uuid4())
        assert self.switch(True).status_code == 204

    def get(self, path, user=None):
        return self.client.get(self.path + path, headers=auth(user or self.user))

    def put(self, path, body, user=None):
        return self.client.put(self.path + path, headers=auth(user or self.user), json=body)

    def switch(self, on, user=None):
        return self.put("/assistant/switch", {"on": on, "confirmed": True}, user)

    def ask(self, content="How much?", user=None, chat=None):
        """The response, and its events."""
        r = self.client.post(f"{self.path}/assistant/chats/{chat or self.chat}/messages",
                             headers=auth(user or self.user), json={"content": content})
        lines = r.text.splitlines() if r.status_code == 200 else []
        return r, [json.loads(line[6:]) for line in lines if line.startswith("data: ")]

    def messages(self):
        return self.get(f"/assistant/chats/{self.chat}").json()["messages"]

    def save(self, draft, user=None, chat=None):
        return self.client.post(f"{self.path}/assistant/chats/{chat or self.chat}/drafts/{draft}/save",
                                headers=auth(user or self.user))

    def transactions(self):
        return self.get("/transactions").json()["items"]

    def member(self, role="editor"):
        name = f"u{uuid.uuid4().hex[:10]}"
        other = signed_up(self.client, name=name)
        assert self.client.post(f"{self.path}/members", headers=auth(self.user),
                                json={"username": name, "role": role}).status_code == 201
        self.client.post(f"/v1/me/book-invites/{self.id}/accept", headers=auth(other))
        return other


@pytest.fixture
def book(client, database, fake):
    return Book(client, database, fake)


def drafted(book, **arguments):
    """Asks for one expense to be drafted; the draft's event."""
    Fake.script = [call("draft_transaction", **(SPEND | arguments)), say("Here it is.")]
    _, events = book.ask("Add my lunch")
    assert events[-1]["type"] == "done", events
    return next(e for e in events if e["type"] == "draft")


def test_a_question_reads_the_book_and_the_answer_is_kept(book):
    Fake.script = [call("accounts"), say("You have ", "6,000,000 VND.")]
    r, events = book.ask("How much do I have?")
    assert r.headers["content-type"].startswith("text/event-stream") and "content-encoding" not in r.headers
    assert [e["type"] for e in events] == ["tool", "text", "text", "done"]
    (key, first), (_, second) = Fake.seen
    assert key == f"Bearer {KEY}" and first["messages"][-1] == {"role": "user", "content": "How much do I have?"}
    assert "draft_transaction" in {t["function"]["name"] for t in first["tools"]}
    result = second["messages"][-1]
    assert result["role"] == "tool" and result["tool_call_id"] == "c1" and "1,000,000 VND" in result["content"]
    question, answer = book.messages()
    assert (question["role"], question["content"]) == ("user", "How much do I have?")
    assert answer["content"] == "You have 6,000,000 VND." and answer["tools"] == [{"name": "accounts", "arguments": {}}]
    assert [c["title"] for c in book.get("/assistant/chats").json()] == ["How much do I have?"]
    assert KEY not in r.text + json.dumps(book.messages())

    book.ask("And now?")
    sent = Fake.seen[-1][1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "assistant", "user"]


def test_with_the_switch_off_no_request_leaves(book):
    book.switch(False)
    r, _ = book.ask()
    assert (r.status_code, r.json()) == (409, {"detail": "ai_off"}) and Fake.seen == []
    assert book.get("/assistant/chats").json() == []


def test_the_switch_is_the_owners_and_needs_the_box(book):
    editor = book.member()
    assert book.switch(False, editor).json() == {"detail": "owner_required"}
    book.switch(False)
    r = book.put("/assistant/switch", {"on": True})
    assert (r.status_code, r.json()) == (422, {"detail": "ai_confirm_required"})
    assert book.get("/assistant").json()["on"] is False


def test_turned_off_midway_the_next_request_is_not_made(book, database):
    Fake.hold = threading.Event()
    Fake.script = [call("accounts"), say("never")]

    def switch_off():
        while not Fake.seen:
            threading.Event().wait(0.02)
        with database.connect() as c:
            c.execute(text("update books set ai_confirmed_at = null where id = :b"), {"b": book.id})
        Fake.hold.set()

    threading.Thread(target=switch_off).start()
    _, events = book.ask()
    assert events[-1] == {"type": "error", "code": "ai_off"} and len(Fake.seen) == 1


@pytest.mark.parametrize("answer, code", [(500, "ai_model_failed"), (401, "ai_key_refused"),
                                          ([{"choices": "?"}], "ai_model_failed"), ([], "ai_model_failed")])
def test_a_failing_provider_keeps_the_question(book, answer, code):
    Fake.script = [answer]
    _, events = book.ask("Still there?")
    assert events == [{"type": "error", "code": code}]
    question, kept = book.messages()
    assert question["content"] == "Still there?" and (kept["content"], kept["error"]) == ("", code)


def test_the_model_can_calculate(book):
    Fake.script = [call("calculate", operation="multiply", numbers=["90,000 VND", "3"]), say("270,000 VND")]
    book.ask("What is 3 times 90k?")
    [result] = [json.loads(m["content"]) for m in Fake.seen[-1][1]["messages"] if m["role"] == "tool"]
    assert result["result"] == "270,000 VND"
    assert "calculate" in [t["function"]["name"] for t in Fake.seen[0][1]["tools"]]


def test_a_model_that_never_stops_calling_tools_is_stopped(book):
    Fake.script = [call("totals", **{"from": "2026-10-01", "to": "2026-10-31"})] * 20
    _, events = book.ask()
    assert len(Fake.seen) == 8 and "tools" not in Fake.seen[-1][1]
    assert events[-1]["type"] == "error"


def test_one_answer_at_a_time(book):
    Fake.hold = threading.Event()
    first = threading.Thread(target=book.ask)
    first.start()
    while not Fake.seen:
        threading.Event().wait(0.02)
    r, _ = book.ask(chat=str(uuid.uuid4()))
    Fake.hold.set()
    first.join()
    assert (r.status_code, r.json()) == (409, {"detail": "ai_answering"})
    assert book.ask()[1][-1]["type"] == "done"


def test_the_servers_key_has_a_monthly_limit_that_deleting_a_chat_does_not_reset(book):
    book.client.patch("/v1/admin/ai/server", headers=auth(book.user), json={"monthly_limit": 1})
    assert book.ask()[1][-1]["type"] == "done"
    assert book.client.delete(f"{book.path}/assistant/chats/{book.chat}", headers=auth(book.user)).status_code == 204
    r, _ = book.ask(chat=str(uuid.uuid4()))
    assert (r.status_code, r.json()) == (429, {"detail": "ai_limit"}) and len(Fake.seen) == 1
    assert book.get("/assistant/chats").json() == []
    got = book.get("/assistant").json()
    assert [(m["model"], m["own_key"]) for m in got.pop("models")] == [("m1", False)]
    assert got.pop("default")["model"] == "m1"
    assert got == {"on": True, "key": "server", "questions_used": 1, "monthly_limit": 1, "auto_save": False}


def test_without_a_server_key_each_user_uses_their_own_without_a_limit(client, database, fake):
    book = Book(client, database, fake, server_key=False)
    assert book.ask()[0].json() == {"detail": "ai_no_key"}
    client.put("/v1/ai/key", headers=auth(book.user),
               json={"provider_id": book.provider, "key": "sk-own", "confirmed": True})
    assert book.ask()[1][-1]["type"] == "done" and Fake.seen[0][0] == "Bearer sk-own"
    assert book.get("/assistant").json()["questions_used"] == 0


def test_a_chat_keeps_its_model_and_says_when_it_has_to_use_another(book):
    admin = auth(book.user)
    book.client.put(f"/v1/admin/ai/providers/{book.provider}/models", headers=admin, json={"models": ["m1", "m2"]})
    assert book.client.put("/v1/ai/key", headers=admin, json={
        "provider_id": book.provider, "key": "sk-own", "confirmed": True}).status_code == 204
    ask = book.client.post(f"{book.path}/assistant/chats/{book.chat}/messages", headers=admin,
                           json={"content": "Hi", "provider_id": book.provider, "model": "m2", "own_key": True})
    assert ask.status_code == 200 and Fake.seen[-1][0] == "Bearer sk-own" and Fake.seen[-1][1]["model"] == "m2"
    assert book.get("/assistant").json()["questions_used"] == 0
    _, events = book.ask()                                               # nothing asked for: the chat's own
    assert Fake.seen[-1][1]["model"] == "m2" and not [e for e in events if e["type"] == "model"]
    book.client.put(f"/v1/admin/ai/providers/{book.provider}/models", headers=admin, json={"models": ["m1"]})
    _, events = book.ask()
    assert events[0] == {"type": "model", "provider_id": book.provider, "model": "m1", "own_key": False,
                         "fell_back": True}
    assert Fake.seen[-1][1]["model"] == "m1" and Fake.seen[-1][0] == f"Bearer {KEY}"
    kept = book.get(f"/assistant/chats/{book.chat}").json()
    assert (kept["model"], kept["own_key"]) == ("m1", False)
    _, events = book.ask()
    assert not [e for e in events if e["type"] == "model"]


def test_a_chat_is_its_authors_alone(book, database):
    book.ask("mine")
    editor = book.member()
    stranger = signed_up(book.client)
    assert book.get("/assistant/chats", editor).json() == []
    assert book.get(f"/assistant/chats/{book.chat}", editor).status_code == 404
    assert book.client.patch(f"{book.path}/assistant/chats/{book.chat}", headers=auth(editor),
                             json={"title": "x"}).status_code == 404
    assert book.client.delete(f"{book.path}/assistant/chats/{book.chat}", headers=auth(editor)).status_code == 404
    assert book.ask(user=editor)[0].status_code in (403, 404)
    for path in ("/assistant", "/assistant/chats", f"/assistant/chats/{book.chat}"):
        assert book.get(path, stranger).status_code == 404
    assert book.ask(user=stranger, chat=str(uuid.uuid4()))[0].status_code == 404
    assert book.switch(True, stranger).status_code in (403, 404)
    assert book.put("/assistant/auto-save", {"on": True}, stranger).status_code == 404
    assert len(book.messages()) == 2

    api = create_engine(_url("t_api"))
    with api.begin() as c:
        c.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(editor)})
        for table in ("ai_chats", "ai_messages", "ai_drafts", "ai_auto_save"):
            assert c.execute(text(f"select count(*) from {table}")).scalar() == 0
    api.dispose()


def test_a_shared_chat_is_read_by_members_and_asked_in_by_its_author_only(book):
    draft = drafted(book)
    viewer, editor = book.member("viewer"), book.member()
    stranger = signed_up(book.client)
    path = f"/assistant/chats/{book.chat}"
    assert book.put(f"{path}/shared", {"on": True}, editor).status_code == 404
    assert book.put(f"{path}/shared", {"on": True}, stranger).status_code == 404
    assert book.put(f"{path}/shared", {"on": True}).status_code == 204

    for member in (viewer, editor):
        seen = book.get(path, member).json()
        assert (seen["shared"], seen["mine"], seen["author"], len(seen["messages"])) == (True, False, book.name, 2)
        assert [c["author"] for c in book.get("/assistant/chats", member).json()] == [book.name]
    assert book.get(path, stranger).status_code == 404
    assert book.ask(user=editor)[0].status_code == 403
    assert book.put(f"{path}/shared", {"on": False}, editor).status_code == 403
    assert book.client.patch(f"{book.path}{path}", headers=auth(editor), json={"title": "x"}).status_code == 403
    assert book.client.delete(f"{book.path}{path}", headers=auth(editor)).status_code == 403
    assert book.save(draft["id"], editor).status_code == 404

    assert book.put(f"{path}/shared", {"on": False}).status_code == 204
    assert book.get(path, editor).status_code == 404


def test_a_removed_members_chats_go_with_them(book, database):
    editor = book.member()
    assert book.ask(user=editor, chat=str(uuid.uuid4()))[1][-1]["type"] == "done"
    assert book.client.delete(f"{book.path}/members/{editor}", headers=auth(book.user)).status_code == 204
    with database.connect() as c:
        assert c.execute(text("select count(*) from ai_chats where user_id = :u"), {"u": editor}).scalar() == 0


def test_someone_elses_draft_cannot_be_saved(book):
    draft = drafted(book)
    editor = book.member()
    assert book.save(draft["id"], editor).status_code == 404
    assert book.save(draft["id"], signed_up(book.client)).status_code == 404
    assert book.save(draft["id"], chat=str(uuid.uuid4())).status_code == 404
    assert book.transactions()[0]["type"] == "opening_balance" and len(book.transactions()) == 2


def test_a_viewer_can_ask_but_gets_no_draft(book):
    viewer = book.member("viewer")
    Fake.script = [call("draft_transaction", **SPEND), say("I can't.")]
    _, events = book.ask(user=viewer, chat=str(uuid.uuid4()))
    assert "draft" not in [e["type"] for e in events] and "only read" in Fake.seen[-1][1]["messages"][-1]["content"]
    assert book.put("/assistant/auto-save", {"on": True}, viewer).status_code == 403


def test_saving_a_draft_marks_the_record_for_good(book, database):
    draft = drafted(book)
    assert draft["saved"] is False and len(book.transactions()) == 2
    assert book.messages()[-1]["drafts"][0]["steps"][0]["payee"] == "Pho"
    assert book.save(draft["id"]).status_code == 204
    assert book.save(draft["id"]).status_code == 204
    saved, = [t for t in book.transactions() if t["payee"] == "Pho"]
    assert (saved["ai_added_for"], saved["ai_edited_for"], saved["note"]) == (book.name, None, None)
    assert book.messages()[-1]["drafts"][0]["saved_at"]

    body = {k: saved[k] for k in ("type", "occurred_on", "category_id", "payee", "version")} | {
        "note": "by hand", "entries": saved["entries"], "ai_added_for": None}
    r = book.put(f"/transactions/{saved['id']}", body)
    assert r.status_code == 200 and r.json()["ai_added_for"] == book.name and r.json()["ai_edited_for"] is None

    api = create_engine(_url("t_api"))
    for sql in ("update transactions set ai_added_for = null", "update accounts set ai_edited_for = null",
                "update contacts set ai_added_for = null",
                "insert into contacts (id, book_id, name, ai_added_for) values (gen_random_uuid(), :b, 'x', :u)"):
        with pytest.raises(ProgrammingError, match="permission denied"), api.begin() as c:
            c.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(book.user)})
            c.execute(text(sql), {"b": book.id, "u": book.user})
    api.dispose()

    version = r.json()["version"]
    assert book.client.delete(f"{book.path}/transactions/{saved['id']}?version={version}",
                              headers=auth(book.user)).status_code == 204
    assert book.client.post(f"{book.path}/transactions/{saved['id']}/restore",
                            headers=auth(book.user)).status_code in (200, 204)
    assert next(t for t in book.transactions() if t["payee"] == "Pho")["ai_added_for"] == book.name

    archive = zipfile.ZipFile(io.BytesIO(book.client.get("/v1/me/export", headers=auth(book.user)).content))
    rows = archive.read("transactions.csv").decode("utf-8-sig")
    assert "Added by AI for" in rows and any("Pho" in line and line.count(book.name) >= 2 for line in rows.splitlines())
    assert "Add my lunch" in archive.read("assistant_chats.csv").decode("utf-8-sig")
    assert all(KEY.encode() not in archive.read(n) for n in archive.namelist())


def test_accounts_people_and_edits_are_marked(book):
    Fake.script = [call("draft_lending", what="i_lent", person="Tom", amount="500", account="Cash"), say("ok")]
    _, events = book.ask()
    assert book.save(next(e for e in events if e["type"] == "draft")["id"]).status_code == 204
    person, = book.get("/contacts").json()
    assert person["ai_added_for"] == book.name

    Fake.script = [call("draft_account_edit", account="Cash", new_name="Wallet"), say("ok")]
    _, events = book.ask()
    assert book.save(next(e for e in events if e["type"] == "draft")["id"]).status_code == 204
    wallet = next(a for a in book.get("/accounts").json() if a["name"] == "Wallet")
    assert (wallet["ai_added_for"], wallet["ai_edited_for"]) == (None, book.name)


def test_a_draft_whose_account_changed_currency_is_not_saved(book):
    Fake.script = [call("draft_account", name="Visa", kind="credit_card", balance="300"), say("ok")]
    book.ask()
    empty = str(uuid.uuid4())
    book.client.post(f"{book.path}/accounts", headers=auth(book.user), json={"id": empty, "name": "Empty", "kind": "cash"})
    Fake.script = [call("draft_transaction", type="expense", amount="5", account="Empty"), say("ok")]
    _, events = book.ask()
    r = book.client.patch(f"{book.path}/accounts/{empty}", headers=auth(book.user), json={"version": 1, "currency": "USD"})
    assert r.status_code == 200, r.text
    r = book.save(next(e for e in events if e["type"] == "draft")["id"])
    assert (r.status_code, r.json()) == (409, {"detail": "conflict"})


def test_the_mark_keeps_its_name_after_the_user_leaves(book):
    editor = book.member()
    chat = str(uuid.uuid4())
    Fake.script = [call("draft_lending", what="i_lent", person="Tom", amount="500", account="Cash"), say("ok")]
    _, events = book.ask(user=editor, chat=chat)
    assert book.save(next(e for e in events if e["type"] == "draft")["id"], editor, chat).status_code == 204
    person, = book.get("/contacts").json()
    name = person["ai_added_for"]
    assert name and person["ai_edited_for"] is None
    Fake.script = [call("draft_transaction_edit", date="2026-10-05", amount="45000", new_payee="Pho"), say("ok")]
    assert book.client.post(f"{book.path}/transactions", headers=auth(book.user), json={
        "id": str(uuid.uuid4()), "type": "expense", "occurred_on": "2026-10-05",
        "entries": [{"account_id": book.accounts["Cash"], "amount": -45000}]}).status_code == 201
    _, events = book.ask(user=editor, chat=chat)
    assert book.save(next(e for e in events if e["type"] == "draft")["id"], editor, chat).status_code == 204
    edited, = [t for t in book.transactions() if t["payee"] == "Pho"]
    assert edited["ai_edited_for"] == name
    body = {k: edited[k] for k in ("type", "occurred_on", "category_id", "payee", "version")} | {
        "note": "by hand", "entries": edited["entries"]}
    assert book.put(f"/transactions/{edited['id']}", body).status_code == 200
    assert book.client.delete(f"{book.path}/members/{editor}", headers=auth(book.user)).status_code == 204
    assert book.get("/contacts").json()[0]["ai_added_for"] == name
    assert next(t for t in book.transactions() if t["payee"] == "Pho")["ai_edited_for"] == name
    assert any(a["ai_added_for"] == name for a in book.get("/accounts").json())
    archive = zipfile.ZipFile(io.BytesIO(book.client.get("/v1/me/export", headers=auth(book.user)).content))
    assert name in archive.read("people.csv").decode("utf-8-sig")

    book.put("/assistant/auto-save", {"on": True})
    Fake.script = [call("accounts"), call("draft_transaction", **SPEND), say("ok")]
    _, events = book.ask()
    assert next(e for e in events if e["type"] == "draft")["saved"] is False    # the former member's text is still there


def test_a_value_json_cannot_hold_does_not_lose_the_answer(book):
    Fake.script = [call("accounts", limit=float("nan")), say("ok")]
    _, events = book.ask()
    assert events[-1]["type"] == "done" and book.messages()[-1]["tools"] == [{"name": "accounts", "arguments": {}}]


def test_auto_save_is_off_until_allowed_and_never_covers_edits(book):
    assert drafted(book)["saved"] is False
    assert book.put("/assistant/auto-save", {"on": True}).status_code == 204
    assert book.get("/assistant").json()["auto_save"] is True
    Fake.script = [call("accounts"), call("draft_transaction", **(SPEND | {"payee": "Kem"})), say("Saved.")]
    _, events = book.ask()
    assert next(e for e in events if e["type"] == "draft")["saved"] is True
    assert json.loads(Fake.seen[-1][1]["messages"][-1]["content"])["saved"] is True
    saved, = [t for t in book.transactions() if t["payee"] == "Kem"]
    assert saved["ai_added_for"] == book.name
    assert book.messages()[-1]["drafts"][0]["auto"] is True

    Fake.script = [call("draft_transaction_edit", date="2026-10-05", amount="45000", new_payee="Banh"), say("ok")]
    _, events = book.ask()
    assert next(e for e in events if e["type"] == "draft")["saved"] is False

    Fake.script = [call("draft_transaction", **(SPEND | {"category": None, "new_category": "Pets", "payee": "Vet"})), say("ok")]
    _, events = book.ask()
    assert next(e for e in events if e["type"] == "draft")["saved"] is False

    book.put("/assistant/auto-save", {"on": False})
    assert drafted(book, payee="Tra")["saved"] is False


def test_in_a_shared_book_auto_save_stops_once_the_chat_has_read_others_text(book):
    book.member()
    book.put("/assistant/auto-save", {"on": True})
    assert drafted(book, payee="First")["saved"] is True       # nothing read yet
    book.chat = str(uuid.uuid4())
    Fake.script = [call("transactions"), say("ok")]
    book.ask()
    assert drafted(book, payee="Second")["saved"] is False     # read in an earlier answer of this chat
    book.chat = str(uuid.uuid4())
    Fake.script = [call("totals", **{"from": "2026-10-01", "to": "2026-10-31"}),
                   call("draft_transaction", **(SPEND | {"payee": "Third"})), say("ok")]
    _, events = book.ask()
    assert next(e for e in events if e["type"] == "draft")["saved"] is True
    assert {t["payee"] for t in book.transactions()} >= {"First", "Third"}
    assert "Second" not in {t["payee"] for t in book.transactions()}


def test_a_draft_names_its_records_and_says_when_an_auto_saved_one_is_gone(book):
    book.put("/assistant/auto-save", {"on": True})
    drafted(book, payee="Che")
    saved, = [t for t in book.transactions() if t["payee"] == "Che"]
    record = {"type": "transaction", "id": saved["id"], "gone": False}
    assert book.messages()[-1]["drafts"][0]["records"] == [record]
    r = book.client.delete(f"{book.path}/transactions/{saved['id']}?version=1", headers=auth(book.user))
    assert r.status_code == 204, r.text
    assert book.messages()[-1]["drafts"][0]["records"] == [record | {"gone": True}]


def test_a_deleted_or_archived_person_counts_as_gone(book):
    book.put("/assistant/auto-save", {"on": True})
    Fake.script = [call("draft_person", name="Lan"), say("ok")]
    book.ask("Add Lan")
    record, = book.messages()[-1]["drafts"][0]["records"]
    assert (record["type"], record["gone"]) == ("contact", False)
    r = book.client.patch(f"{book.path}/contacts/{record['id']}", headers=auth(book.user),
                          json={"version": 1, "archived": True})
    assert r.status_code == 200, r.text
    assert book.messages()[-1]["drafts"][0]["records"] == [record | {"gone": True}]


def test_a_new_account_always_waits_for_save(book):
    book.put("/assistant/auto-save", {"on": True})
    Fake.script = [call("draft_account", name="MoMo", kind="cash"), say("ok")]
    _, events = book.ask("Add MoMo")
    assert next(e for e in events if e["type"] == "draft")["saved"] is False
    assert "MoMo" not in {a["name"] for a in book.client.get(f"{book.path}/accounts", headers=auth(book.user)).json()}


def named(book, expected, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        title = book.get(f"/assistant/chats/{book.chat}").json()["title"]
        if title == expected:
            break
        time.sleep(0.05)
    return title


def test_the_first_answer_names_the_chat_without_counting_a_question(book):
    Fake.title = say('"Chi tiêu ', 'tháng này"\nextra')
    book.ask("Tháng này tôi chi bao nhiêu?")
    assert named(book, "Chi tiêu tháng này") == "Chi tiêu tháng này"
    [(_, request)] = Fake.titles
    assert request["model"] == Fake.seen[0][1]["model"] and "tools" not in request
    assert "Tháng này tôi chi bao nhiêu?" in request["messages"][1]["content"]
    assert book.get("/assistant").json()["questions_used"] == 1
    book.ask("And last month?")
    time.sleep(0.3)
    assert len(Fake.titles) == 1


def test_a_renamed_chat_keeps_its_title(book, fake):
    Fake.title, Fake.hold = say("Model title"), None
    from app.domain import assistant_chat
    book.ask("How much?")
    assert named(book, "Model title") == "Model title"
    r = book.client.patch(f"{book.path}/assistant/chats/{book.chat}", headers=auth(book.user), json={"title": "Mine"})
    assert r.status_code == 200
    turn = assistant_chat.Turn(uuid.UUID(str(book.user)), uuid.UUID(book.id), uuid.UUID(book.chat),
                               fake, "m", None)
    assistant_chat.name_chat(turn, "How much?", "How much?", "ok")
    assert len(Fake.titles) == 2
    assert book.get(f"/assistant/chats/{book.chat}").json()["title"] == "Mine"


@pytest.mark.parametrize("reply, title", [
    ("**Food spending in November**.", "Food spending in November"),
    ("Spending in 2026", "Spending in 2026"), ("Chi tiêu tháng 11 đến nay", "Chi tiêu tháng 11 đến nay"),
    ("Ăn trưa 50đ", None), ("Thuê nhà 2 tỷ", None),
    ("Spent 1,250,000 VND on food", None), ("Coffee for 50k", None), ("Rent 5 triệu", None),
    ("See http://example.invalid now", None), ("<b>Food</b>", None), ("", None),
    ("one two three four five six seven eight nine ten eleven twelve thirteen", None),
    ("x" * 80, "x" * 60),
])
def test_a_models_title_is_cleaned_or_dropped(reply, title):
    from app.domain.assistant_chat import _title
    assert _title(reply) == title


def test_a_question_the_provider_fails_before_answering_is_not_counted_ten_times_a_day(book, database):
    book.client.patch("/v1/admin/ai/server", headers=auth(book.user), json={"monthly_limit": 100})
    used = lambda: book.get("/assistant").json()["questions_used"]
    Fake.script = [503] * 11
    for n in range(10):
        assert book.ask()[1][-1]["type"] == "error" and used() == 0, n
    assert book.ask()[1][-1]["type"] == "error" and used() == 1          # the eleventh counts
    with database.connect() as c:
        c.execute(text("update ai_usage set failed_on = failed_on - 1 where user_id = :u"), {"u": book.user})
    Fake.script = [503]
    assert book.ask()[1][-1]["type"] == "error" and used() == 1          # a new day
    book.client.put("/v1/ai/key", headers=auth(book.user),
                    json={"provider_id": book.provider, "key": "sk-own", "confirmed": True})
    book.client.put("/v1/ai/choice", headers=auth(book.user),
                    json={"provider_id": book.provider, "model": "m1", "own_key": True})
    Fake.script = [503]
    assert book.ask(chat=str(uuid.uuid4()))[1][-1]["type"] == "error" and Fake.seen[-1][0] == "Bearer sk-own"
    assert used() == 1                                                   # an own key gives nothing back


def test_a_question_that_fails_part_way_is_still_counted(book):
    Fake.script = [say("Some of it") + [{"error": {"message": "broke"}}]]
    assert book.ask()[1][-1]["type"] == "error"
    assert book.get("/assistant").json()["questions_used"] == 1


def test_a_later_question_sends_the_earlier_calls_so_the_model_asks_for_a_draft_again(book):
    Fake.script = [call("accounts"), call("draft_transaction", **SPEND), say("Drafted.")]
    book.ask("Add a coffee")
    Fake.script = [call("draft_transaction", **(SPEND | {"payee": "Tra"})), say("Drafted again.")]
    _, events = book.ask("Add a tea")
    assert "draft" in [e["type"] for e in events]
    sent = Fake.seen[-2][1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "tool", "assistant", "user"]
    calls = sent[2]["tool_calls"]
    assert [c["function"]["name"] for c in calls] == ["accounts", "draft_transaction"]
    assert json.loads(calls[1]["function"]["arguments"])["payee"] == SPEND["payee"]
    assert [m["tool_call_id"] for m in sent[3:5]] == [c["id"] for c in calls]
    assert "Call the tool again" in sent[3]["content"] and json.loads(sent[4]["content"]) == {"drafted": True}
    assert sent[5] == {"role": "assistant", "content": "Drafted."}


def test_an_earlier_draft_call_that_made_no_draft_is_not_reported_as_one(book):
    Fake.script = [call("draft_transaction", type="nonsense"), call("draft_transaction", **SPEND), say("Drafted.")]
    book.ask("Add something")
    Fake.script = [say("ok")]
    book.ask("And now?")
    sent = Fake.seen[-1][1]["messages"]
    assert [json.loads(m["content"]) for m in sent if m["role"] == "tool"] == [{"drafted": False}, {"drafted": True}]


def test_text_before_and_after_a_tool_call_does_not_run_together(book):
    Fake.script = [say("Checking.") + call("accounts"), say("You have ", "6,000,000 VND.")]
    _, events = book.ask()
    whole = "Checking.\n\nYou have 6,000,000 VND."
    assert "".join(e["text"] for e in events if e["type"] == "text") == whole == book.messages()[-1]["content"]


def test_deeply_nested_arguments_are_dropped_and_a_chat_that_holds_them_still_opens(book, database):
    deep = json.loads('{"a":' * 300 + "1" + "}" * 300)
    Fake.script = [call("totals", **deep), say("Nothing.")]
    book.ask()
    assert book.messages()[-1]["tools"][0]["arguments"] == {}
    with database.connect() as c:
        c.execute(text("update ai_messages set tools = cast(:t as jsonb) where role = 'assistant'"),
                  {"t": json.dumps([{"name": "totals", "arguments": deep}])})
    assert book.messages()[-1]["tools"] == [{"name": "totals", "arguments": {}}]
    Fake.script = [say("ok")]
    book.ask("And now?")
    assert Fake.seen[-1][1]["messages"][2]["tool_calls"][0]["function"]["arguments"] == "{}"
