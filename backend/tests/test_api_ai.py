import errno
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import text

from api_helpers import auth, signed_up


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setenv("AI_SECRET", "test secret")


SIZED = b'data: {"choices": []}\n\n'


class Fake(BaseHTTPRequestHandler):
    mode = "tools"
    seen: list = []
    listed = None        # the body of GET /models

    def do_GET(self):
        Fake.seen.append((self.path, self.headers.get("Authorization"), None))
        self.send_response(200 if Fake.listed is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write((Fake.listed or "").encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append((self.path, self.headers.get("Authorization"), body))
        if Fake.mode == "silent":
            time.sleep(1)
            return
        if Fake.mode == "continue":
            try:
                for _ in range(20):
                    self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                    time.sleep(0.1)
            except OSError:
                pass
            return
        if Fake.mode == "continues":
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n" * 50)
        status = {"refused": 401, "broken": 500, "moved": 302, "no_model": 404, "busy": 429, "no_credit": 402,
                  "no_quota": 429}.get(Fake.mode, 200)
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
        if Fake.mode == "cut_sized":
            self.send_header("Content-Length", str(len(SIZED)))
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(SIZED)
            return
        self.send_header("Content-Type", "application/json" if Fake.mode == "plain" else "text/event-stream")
        self.end_headers()
        if status in (402, 404, 429):
            code = "insufficient_quota" if Fake.mode == "no_quota" else "other"
            body = json.dumps({"error": {"message": "sk-try", "code": code}}).encode()
            self.wfile.write(body[:20])
            self.wfile.flush()
            time.sleep(0.1)
            self.wfile.write(body[20:])
            return
        delta = {"content": "pong"} if Fake.mode == "words" else {"tool_calls": [{"function": {"name": "ping"}}]}
        if Fake.mode == "deep":
            self.wfile.write(b"data: " + b"[" * 100_000 + b"\n\n")
        if Fake.mode == "drip":
            for _ in range(20):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)
        self.wfile.write(f"data: {json.dumps({'error': None, 'choices': [{'delta': delta}]})}\n\n".encode())
        if Fake.mode == "no_newline":
            self.wfile.write(b"data: [DONE]")
        elif Fake.mode not in ("cut", "cut_sized"):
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
def reset(database):
    Fake.mode, Fake.seen, Fake.listed = "tools", [], None
    yield
    with database.connect() as c:
        c.execute(text("update ai_server set provider_id = null, key_ciphertext = null, confirmed_at = null,"
                       " confirmed_by = null, monthly_limit = 100,"
                       " own_keys = true, default_model = null"))
        c.execute(text("delete from ai_providers"))


@pytest.fixture
def admin(client, database):
    u = signed_up(client)
    with database.connect() as c:
        c.execute(text("update users set is_admin = true where id = :u"), {"u": u})
    return u


def add(client, admin, url="https://api.example.com/v1", name=None):
    r = client.post("/v1/admin/ai/providers", headers=auth(admin),
                    json={"name": name or uuid.uuid4().hex, "base_url": url, "model": "m1"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def save(client, user, provider, key="sk-mine", confirmed=True, keep_others=False):
    return client.put("/v1/ai/key", headers=auth(user), json={
        "provider_id": provider, "key": key, "confirmed": confirmed, "keep_others": keep_others})


def ai(client, user):
    r = client.get("/v1/ai", headers=auth(user))
    assert r.status_code == 200, r.text
    return r


def stored(database, table="ai_user_keys", user=None):
    with database.connect() as c:
        where = " where user_id = :u" if user else ""
        return c.execute(text(f"select key_ciphertext from {table}{where}"), {"u": user}).scalar()


def test_only_the_admin_touches_providers_and_the_server_setting(client, admin, fake):
    p, other = add(client, admin, fake), signed_up(client)
    calls = [("post", "/v1/admin/ai/providers", {"name": "x", "base_url": fake, "model": "m"}),
             ("patch", f"/v1/admin/ai/providers/{p}", {"model": "m2"}),
             ("delete", f"/v1/admin/ai/providers/{p}", None),
             ("post", f"/v1/admin/ai/providers/{p}/test", {}),
             ("put", "/v1/admin/ai/server", {"provider_id": p, "confirmed": True}),
             ("patch", "/v1/admin/ai/server", {"monthly_limit": 1}),
             ("delete", "/v1/admin/ai/server", None)]
    for method, path, body in calls:
        r = client.request(method, path, headers=auth(other), json=body)
        assert (r.status_code, r.json()) == (403, {"detail": "admin_only"}), path
    assert Fake.seen == []
    assert [x["model"] for x in ai(client, other).json()["providers"]] == ["m1"]


def test_a_key_needs_the_confirmation_and_is_never_read_back(client, admin, database):
    p, u = add(client, admin), signed_up(client)
    for confirmed in (False, None):
        body = {"provider_id": p, "key": "sk-mine"} | ({} if confirmed is None else {"confirmed": confirmed})
        r = client.put("/v1/ai/key", headers=auth(u), json=body)
        assert (r.status_code, r.json()) == (422, {"detail": "ai_confirm_required"})
    assert stored(database, user=u) is None
    assert save(client, u, p).status_code == 204
    got = ai(client, u)
    assert got.json()["own_key"].items() >= {"provider_id": p, "usable": True}.items()
    assert "sk-mine" not in got.text and b"sk-mine" not in bytes(stored(database, user=u))
    assert "sk-mine" not in client.get("/v1/me/export", headers=auth(u)).text
    assert client.delete("/v1/ai/key", headers=auth(u)).status_code == 204
    assert ai(client, u).json()["own_key"] is None


@pytest.mark.parametrize("key", ["", "two words", "line\nbreak", "x" * 501, "khóa"])
def test_a_key_that_cannot_be_sent_is_refused_without_echoing_it(client, admin, key):
    r = save(client, signed_up(client), add(client, admin), key=key)
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})


def test_a_users_key_is_theirs_alone(client, admin, database):
    p, mine, theirs = add(client, admin), signed_up(client), signed_up(client)
    save(client, mine, p)
    assert ai(client, theirs).json()["own_key"] is None
    client.delete("/v1/ai/key", headers=auth(theirs))
    assert stored(database, user=mine) is not None
    from app.core.db import user_session
    with user_session(theirs) as db:
        assert db.execute(text("select count(*) from ai_user_keys")).scalar() == 0
    for sql in ("select * from ai_server", "update ai_providers set base_url = 'https://evil.example'",
                "insert into ai_user_keys (user_id, provider_id, key_ciphertext) select id, id, '' from ai_providers"):
        with pytest.raises(Exception, match="permission denied"), user_session(theirs) as db:
            db.execute(text(sql))


def test_the_servers_key(client, admin, database):
    p, u = add(client, admin), signed_up(client)
    body = {"provider_id": p, "key": "sk-server"}
    r = client.put("/v1/admin/ai/server", headers=auth(admin), json=body)
    assert r.json() == {"detail": "ai_confirm_required"}
    assert client.put("/v1/admin/ai/server", headers=auth(admin), json=body | {"confirmed": True}).status_code == 204
    assert client.patch("/v1/admin/ai/server", headers=auth(admin), json={"monthly_limit": 7}).status_code == 204
    got = ai(client, u)
    assert got.json()["server"] == {"provider_id": p, "has_key": True, "usable": True, "monthly_limit": 7}
    assert "sk-server" not in got.text and b"sk-server" not in bytes(stored(database, "ai_server_keys"))
    assert client.delete("/v1/admin/ai/server", headers=auth(admin)).status_code == 204
    assert ai(client, u).json()["server"] is None and stored(database, "ai_server_keys") is None


def test_a_saved_key_opens_only_for_its_address_owner_and_secret(client, admin, database, monkeypatch):
    p, u = add(client, admin), signed_up(client)
    save(client, u, p)
    with database.connect() as c:
        c.execute(text("update ai_providers set base_url = 'https://evil.example/v1'"))
    assert ai(client, u).json()["own_key"]["usable"] is False
    with database.connect() as c:
        c.execute(text("update ai_providers set base_url = 'https://api.example.com/v1'"))
    assert ai(client, u).json()["own_key"]["usable"] is True
    monkeypatch.setenv("AI_SECRET", "another server's")
    assert ai(client, u).json()["own_key"]["usable"] is False
    monkeypatch.delenv("AI_SECRET")
    r = save(client, u, p)
    assert (r.status_code, r.json()) == (409, {"detail": "ai_unavailable"})


def test_keys_go_with_their_provider_and_with_a_purged_account(client, admin, database):
    p, u = add(client, admin), signed_up(client)
    save(client, u, p)
    client.put("/v1/admin/ai/server", headers=auth(admin), json={"provider_id": p, "confirmed": True})
    assert client.delete(f"/v1/admin/ai/providers/{p}", headers=auth(admin)).status_code == 204
    assert stored(database, user=u) is None and ai(client, u).json()["server"] is None
    save(client, u, add(client, admin))
    with database.connect() as c:
        c.execute(text("select purge_account(:u)"), {"u": u})
    assert stored(database, user=u) is None


def test_a_missing_provider_and_a_taken_name(client, admin):
    add(client, admin, name="Same")
    r = client.post("/v1/admin/ai/providers", headers=auth(admin),
                    json={"name": "Same", "base_url": "https://a.example", "model": "m"})
    assert r.json() == {"detail": "name_taken"}
    assert save(client, admin, str(uuid.uuid4())).status_code == 404
    r = client.patch(f"/v1/admin/ai/providers/{uuid.uuid4()}", headers=auth(admin), json={"model": "m2"})
    assert r.status_code == 404


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1", "http://127.0.0.1:11434/v1", "http://[::1]:8000/v1", "http://192.168.1.5/v1",
    "http://100.64.0.7/v1", "http://ollama:11434/v1", "https://8.8.8.8/v1/"])
def test_addresses_that_may_be_saved(url):
    from app.core.ai_provider import clean_address
    assert clean_address(url) == url.rstrip("/")


@pytest.mark.parametrize("url", [
    "ftp://example.com", "example.com/v1", "https://", "https://u:p@example.com", "https://example.com/v1?a=1",
    "https://example.com/v1#x", "https://example.com:99999", "https://exa mple.com", "http://8.8.8.8/v1",
    "http://169.254.169.254/latest", "https://169.254.169.254", "https://[fd00:ec2::254]", "http://100.100.100.200",
    "http://[::ffff:169.254.169.254]", "http://0.0.0.0:80", "https://[ff02::1]"])
def test_addresses_that_are_refused(client, admin, url):
    r = client.post("/v1/admin/ai/providers", headers=auth(admin), json={"name": "x", "base_url": url, "model": "m"})
    assert (r.status_code, r.json()) == (422, {"detail": "ai_address_invalid"})


def test_a_name_is_checked_by_what_it_resolves_to(monkeypatch):
    from app.core import ai_provider
    assert ai_provider._allowed("8.8.8.8", encrypted=False) is False
    assert ai_provider._allowed("fe80::1%eth0", encrypted=True) is False
    monkeypatch.setattr(ai_provider, "_allowed", lambda *a: False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.handle_request, daemon=True).start()
    assert ai_provider.check(f"http://localhost:{server.server_port}", "m", "sk") == "ai_address_invalid"
    server.server_close()
    assert Fake.seen == []


@pytest.mark.parametrize("mode,problem", [
    ("tools", None), ("words", "ai_no_tools"), ("plain", "ai_no_stream"), ("refused", "ai_key_refused"),
    ("no_model", "ai_model_missing"), ("busy", "ai_busy"), ("no_credit", "ai_no_credit"),
    ("no_quota", "ai_no_credit"), ("broken", "ai_model_failed"), ("moved", "ai_model_failed"), ("cut", "ai_model_failed"),
    ("deep", "ai_model_failed"), ("cut_sized", "ai_model_failed"), ("no_newline", None), ("continues", "ai_model_failed")])
def test_the_test_button(client, admin, fake, mode, problem):
    Fake.mode = mode
    p = add(client, admin, fake)
    r = client.post(f"/v1/admin/ai/providers/{p}/test", headers=auth(admin), json={"key": "sk-try"})
    assert r.json() == {"ok": problem is None, "problem": problem}
    path, key, body = Fake.seen[0]
    assert (path, key, body["stream"], body["model"]) == ("/v1/chat/completions", "Bearer sk-try", True, "m1")


def test_the_test_uses_the_servers_key_only_at_its_own_provider(client, admin, fake):
    own, other = add(client, admin, fake), add(client, admin, fake)
    client.put("/v1/admin/ai/server", headers=auth(admin),
               json={"provider_id": own, "key": "sk-server", "confirmed": True})
    for p in (own, other):
        client.post(f"/v1/admin/ai/providers/{p}/test", headers=auth(admin), json={})
    assert [seen[1] for seen in Fake.seen] == ["Bearer sk-server", None]


@pytest.mark.parametrize("mode", ["silent", "drip", "continue"])
def test_the_whole_answer_has_a_deadline(fake, mode):
    from app.core.ai_provider import ProviderError, stream_chat
    Fake.mode = mode
    started = time.monotonic()
    with pytest.raises(ProviderError, match="ai_too_slow"):
        list(stream_chat(fake, None, {}, seconds=0.5))
    assert time.monotonic() - started < 1.5


def test_a_long_line_in_small_pieces_is_not_copied_on_each_read():
    from app.core.ai_provider import _lines

    class Pieces:
        left = 400_000

        def isclosed(self):
            return False

        def read1(self, size):
            self.left -= 1
            return b"x" if self.left >= 0 else b""

    started = time.process_time()
    assert [len(line) for line in _lines(Pieces())] == [400_000]
    assert time.process_time() - started < 1


def test_nothing_listening_is_unreachable():
    from app.core.ai_provider import check
    assert check("http://127.0.0.1:1/v1", "m", None) == "ai_unreachable"


def test_the_launchers_secret(tmp_path, monkeypatch):
    from app import launch
    monkeypatch.setattr(launch, "AI_SECRET", tmp_path / "ai_secret")
    first = launch.ai_secret("postgresql://postgres:pw@db/postgres")
    assert len(first) == 64 and launch.ai_secret("postgresql://postgres:other@db/postgres") == first
    assert (tmp_path / "ai_secret").stat().st_mode & 0o777 == 0o600

    def failing(code):
        def write(*a):
            raise OSError(code, "no")
        return write
    monkeypatch.setattr(launch, "AI_SECRET", tmp_path / "none" / "ai_secret")
    monkeypatch.setattr(launch, "_write_secret", failing(errno.EROFS))
    derived = launch.ai_secret("postgresql://postgres:pw@db/postgres")
    assert len(derived) == 64 and derived == launch.ai_secret("postgresql://postgres:pw@elsewhere/postgres")
    assert launch.ai_secret("postgresql://postgres@db/postgres") == ""
    monkeypatch.setattr(launch, "_write_secret", failing(errno.ENOSPC))
    assert launch.ai_secret("postgresql://postgres:pw@db/postgres") == ""


def test_an_empty_secret_file_is_made_again(tmp_path, monkeypatch):
    from app import launch
    monkeypatch.setattr(launch, "AI_SECRET", tmp_path / "ai_secret")
    (tmp_path / "ai_secret").touch()
    (tmp_path / "ai_secret.partial").write_text("left by a start that was killed")
    assert len(launch.ai_secret("postgresql://postgres:pw@db/postgres")) == 64
    assert (tmp_path / "ai_secret").read_text() and not (tmp_path / "ai_secret.partial").exists()


def test_each_provider_has_its_own_server_key_allowed_models_and_one_default(client, admin, database):
    a, b, u = add(client, admin), add(client, admin), signed_up(client)
    path = f"/v1/admin/ai/providers/{a}"
    for p, key in ((a, "sk-a"), (b, None)):
        r = client.put(f"/v1/admin/ai/providers/{p}/key", headers=auth(admin), json={"key": key, "confirmed": True})
        assert r.status_code == 204, r.text
    got = client.put(f"{path}/models", headers=auth(admin), json={"models": ["m2", "m3"]})
    assert (got.json()["models"], got.json()["model"]) == (["m2", "m3"], "m2")
    info = ai(client, u).json()
    assert info["default"] == {"provider_id": a, "model": "m2"}         # the first keyed one, then its first model
    assert {x["id"]: x["server_key"]["has_key"] for x in info["providers"]} == {a: True, b: False}
    assert client.put("/v1/admin/ai/default", headers=auth(admin), json={"provider_id": b, "model": "m1"}).status_code == 204
    assert ai(client, u).json()["server"]["provider_id"] == b
    r = client.put("/v1/admin/ai/default", headers=auth(admin), json={"provider_id": b, "model": "m9"})
    assert r.status_code == 404
    assert client.delete(f"{path}/key", headers=auth(admin)).status_code == 204
    assert {x["id"]: bool(x["server_key"]) for x in ai(client, u).json()["providers"]} == {a: False, b: True}
    for method, url, body in (("put", f"{path}/key", {"confirmed": True}), ("delete", f"{path}/key", None),
                              ("put", f"{path}/models", {"models": ["x"]}),
                              ("put", "/v1/admin/ai/default", {"provider_id": b, "model": "m1"}),
                              ("patch", "/v1/admin/ai/server", {"own_keys": False})):
        r = client.request(method, url, headers=auth(u), json=body)
        assert (r.status_code, r.json()) == (403, {"detail": "admin_only"}), url


def test_own_keys_can_be_kept_per_provider_and_switched_off(client, admin, database):
    a, b, u = add(client, admin), add(client, admin), signed_up(client)
    assert save(client, u, a, "sk-a").status_code == save(client, u, b, "sk-b").status_code == 204
    assert [k["provider_id"] for k in ai(client, u).json()["own_keys"]] == [b]      # replaced, as with one key
    assert save(client, u, a, "sk-a", keep_others=True).status_code == 204
    assert {k["provider_id"] for k in ai(client, u).json()["own_keys"]} == {a, b}
    choice = {"provider_id": b, "model": "m1", "own_key": True}
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice).status_code == 204
    assert ai(client, u).json()["choice"] == choice
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice | {"own_key": False}).status_code == 404
    assert client.delete(f"/v1/ai/key?provider_id={b}", headers=auth(u)).status_code == 204
    assert [k["provider_id"] for k in ai(client, u).json()["own_keys"]] == [a]
    assert client.patch("/v1/admin/ai/server", headers=auth(admin), json={"own_keys": False}).status_code == 204
    info = ai(client, u).json()
    assert info["own_keys_allowed"] is False and [k["provider_id"] for k in info["own_keys"]] == [a]
    r = save(client, u, b, "sk-b")
    assert (r.status_code, r.json()) == (409, {"detail": "ai_own_keys_off"})
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice | {"provider_id": a}).status_code == 404


def test_a_provider_the_server_uses_without_a_key_takes_no_own_key(client, admin):
    p, u = add(client, admin), signed_up(client)
    save(client, u, p)
    client.put(f"/v1/admin/ai/providers/{p}/key", headers=auth(admin), json={"confirmed": True})
    r = save(client, u, p)
    assert (r.status_code, r.json()) == (409, {"detail": "ai_own_keys_off"})
    choice = {"provider_id": p, "model": "m1", "own_key": True}       # the key saved before is not used either
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice).status_code == 404


def test_the_model_list_comes_from_the_provider_before_and_after_it_is_saved(client, admin, fake):
    Fake.listed = json.dumps({"data": [{"id": "b"}, {"id": "a"}, {"id": "a"}, {"id": "x\ny"}, {"id": 5}]})

    def listed(body, user=admin):
        return client.post("/v1/admin/ai/models", headers=auth(user), json=body)

    assert listed({"base_url": fake, "key": "sk-try"}).json() == {"models": ["a", "b"], "problem": None}
    assert Fake.seen[-1] == ("/v1/models", "Bearer sk-try", None)
    p = add(client, admin, fake)
    client.put(f"/v1/admin/ai/providers/{p}/key", headers=auth(admin), json={"key": "sk-saved", "confirmed": True})
    assert listed({"provider_id": p, "base_url": "http://127.0.0.1:1/v1"}).json()["models"] == ["a", "b"]
    assert Fake.seen[-1][1] == "Bearer sk-saved"               # the saved address, never the one sent along
    for bad in (None, "not json", '{"data": []}', "{}"):
        Fake.listed = bad
        assert listed({"provider_id": p}).json() == {"models": [], "problem": "ai_no_list"}, bad
    assert listed({"base_url": "http://169.254.169.254/v1"}).json() == {"detail": "ai_address_invalid"}
    assert listed({}).status_code == 422
    other, seen = signed_up(client), len(Fake.seen)
    for url in ("/v1/admin/ai/models", "/v1/admin/ai/models/test"):
        r = client.post(url, headers=auth(other), json={"provider_id": p, "model": "a"})
        assert (r.status_code, r.json()) == (403, {"detail": "admin_only"}), url
    assert len(Fake.seen) == seen


def test_a_model_is_tested_before_its_provider_is_saved_and_several_are_added_at_once(client, admin, fake):
    r = client.post("/v1/admin/ai/models/test", headers=auth(admin), json={"base_url": fake, "model": "a"})
    assert r.json() == {"ok": True, "problem": None} and Fake.seen[-1][2]["model"] == "a"
    Fake.mode = "words"
    r = client.post("/v1/admin/ai/models/test", headers=auth(admin), json={"base_url": fake, "model": "a"})
    assert r.json() == {"ok": False, "problem": "ai_no_tools"}
    r = client.post("/v1/admin/ai/providers", headers=auth(admin),
                    json={"name": "two", "base_url": fake, "models": ["b", "a"]})
    assert (r.status_code, r.json()["models"], r.json()["model"]) == (201, ["a", "b"], "b")
    r = client.post("/v1/admin/ai/providers", headers=auth(admin), json={"name": "none", "base_url": fake})
    assert r.status_code == 422


def test_a_user_tests_their_own_saved_key(client, admin, fake):
    p, u = add(client, admin, fake), signed_up(client)

    def test(user=u):
        return client.post("/v1/ai/key/test", headers=auth(user), json={"provider_id": p})

    assert test().json() == {"detail": "ai_no_key"} and Fake.seen == []
    save(client, u, p)
    assert ai(client, u).json()["own_keys"][0]["saved_at"]
    assert test().json() == {"ok": True, "problem": None} and Fake.seen[-1][1] == "Bearer sk-mine"
    assert test(signed_up(client)).status_code == 409
    client.put(f"/v1/admin/ai/providers/{p}/key", headers=auth(admin), json={"confirmed": True})
    assert test().status_code == 409                              # used without a key: no own one
    client.delete(f"/v1/admin/ai/providers/{p}/key", headers=auth(admin))
    client.patch("/v1/admin/ai/server", headers=auth(admin), json={"own_keys": False})
    assert test().status_code == 409


def test_with_no_model_ticked_an_own_key_offers_what_its_provider_lists(client, admin, fake):
    Fake.listed = json.dumps({"data": [{"id": "chat-1"}, {"id": "whisper-large"}, {"id": "chat-2"}]})
    r = client.post("/v1/admin/ai/providers", headers=auth(admin), json={"name": "Open", "base_url": fake, "models": []})
    assert r.status_code == 201, r.text
    p, path, u = r.json()["id"], f"/v1/admin/ai/providers/{r.json()['id']}", signed_up(client)
    assert (r.json()["model"], r.json()["models"], ai(client, u).json()["default"]) == ("", [], None)
    assert save(client, u, p).status_code == 204
    assert client.post("/v1/ai/key/test", headers=auth(u), json={"provider_id": p}).json() == {"ok": True, "problem": None}
    assert Fake.seen[-1] == ("/v1/models", "Bearer sk-mine", None)
    assert ai(client, u).json()["own_keys"][0]["models"] == ["chat-1", "chat-2"]
    choice = {"provider_id": p, "model": "chat-2", "own_key": True}
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice).status_code == 204

    # A server key is used only with ticked models; until then own keys keep their list.
    assert client.put(f"{path}/key", headers=auth(admin), json={"key": "sk-server", "confirmed": True}).status_code == 204
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice | {"own_key": False}).status_code == 404
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice).status_code == 204
    assert ai(client, u).json()["default"] is None
    assert client.put(f"{path}/models", headers=auth(admin), json={"models": ["chat-1"]}).status_code == 200
    assert ai(client, u).json()["default"] == {"provider_id": p, "model": "chat-1"}
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice).status_code == 404          # not ticked
    r = client.put(f"{path}/models", headers=auth(admin), json={"models": []})
    assert (r.status_code, r.json()) == (409, {"detail": "ai_models_required"})
    assert client.delete(f"{path}/key", headers=auth(admin)).status_code == 204
    assert client.put(f"{path}/models", headers=auth(admin), json={"models": []}).json()["models"] == []
    assert ai(client, u).json()["default"] is None
    assert client.put("/v1/ai/choice", headers=auth(u), json=choice).status_code == 204

    assert save(client, u, p, "sk-other").status_code == 204                                     # another key, another list
    assert ai(client, u).json()["own_keys"][0]["models"] == []
