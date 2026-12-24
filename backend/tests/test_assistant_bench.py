import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from api_helpers import new_book_with_accounts, signed_up
from conftest import _url

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "cloud"))
import assistant_eval as bench  # noqa: E402


@pytest.fixture(scope="module")
def login(database):
    with database.connect() as c:
        c.exec_driver_sql(bench.LOGIN_SQL.read_text())
    engine = create_engine(_url(bench.LOGIN))
    yield engine
    engine.dispose()


def test_the_login_reads_and_nothing_else(login):
    with login.connect() as c:
        assert bench.refusal(c) is None
        assert not c.execute(text(
            "select p.proname from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
            " where n.nspname = 'public' and p.provolatile = 'v' and has_function_privilege(p.oid, 'execute')")).all()
        assert c.execute(text("select count(*) from books")).scalar() == 0      # no user set
    for sql in ("delete from transactions", "update accounts set name = 'x'", "select * from sessions",
                "select * from local_credentials", "select * from password_resets", "create table t (i int)"):
        with login.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.exec_driver_sql("set default_transaction_read_only = off")
            c.commit()
            c.exec_driver_sql(sql)


def test_other_logins_are_refused(database):
    from app.core import db as core_db
    for engine in (database, core_db.engine):
        with engine.connect() as c:
            assert bench.refusal(c) == f"the login isn't {bench.LOGIN}"


def test_every_tool_works_with_the_login(client, login, monkeypatch):
    from app.core import db as core_db
    from app.domain import assistant_drafts, assistant_tools
    user = signed_up(client)
    book, _ = new_book_with_accounts(client, user)
    monkeypatch.setattr(core_db, "SessionLocal", sessionmaker(login))
    month = {"from": "2026-10-01", "to": "2026-10-31"}
    calls = [(name, {}) for name in assistant_tools.TOOLS if name not in ("totals", "spending")]
    calls += [("totals", month), ("spending", month | {"by": "category"}), ("spending", month | {"by": "payee"}),
              ("transactions", month | {"account": "Cash", "search": "a", "type": "expense"})]
    for name, arguments in calls:
        assert "error" not in json.loads(assistant_tools.run(user, book, name, json.dumps(arguments))), (name, arguments)
    result, steps = assistant_drafts.run(user, book, "draft_transaction",
                                         json.dumps({"type": "expense", "amount": "5", "account": "Cash"}))
    assert steps, result


def test_the_bench_sends_the_model_what_the_app_sends(client, monkeypatch):
    """converse() copies the app's loop: this fails when that loop changes."""
    from app.core import db as core_db
    from app.domain import assistant_chat
    user = signed_up(client)
    book, _ = new_book_with_accounts(client, user)
    sent = []

    def model(base_url, key, payload, seconds):
        sent.append(json.loads(json.dumps(payload)))
        call = {"id": "c1", "function": {"name": "accounts", "arguments": "{}"}}
        delta = {"tool_calls": [call]} if len(sent) % 2 else {"content": "Done."}
        yield {"choices": [{"delta": delta}]}

    monkeypatch.setattr(assistant_chat, "stream_chat", model)
    turn = assistant_chat.Turn(user, book, uuid4(), "http://127.0.0.1:1/v1", "m", None)
    got = bench.converse(turn, assistant_chat.SYSTEM, [], "Hi", lambda e: None)
    assert got["text"] == "Done." and got["tools"][0]["name"] == "accounts"
    bench_sent, sent[:] = list(sent), []

    class Chat:
        def __init__(self, user_id):
            self.real = core_db.SessionLocal()

        def __enter__(self):
            self.real.begin()
            self.real.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(user)})
            return self

        def __exit__(self, *_):
            self.real.close()

        def execute(self, sql, params=None):
            if "from ai_messages where id" in str(sql):
                return self.real.execute(text("select 'Hi'"))
            if "from ai_chats" in str(sql):
                return self.real.execute(text("select 1"))
            return self.real.execute(sql, params)

    monkeypatch.setattr(assistant_chat, "user_session", Chat)
    monkeypatch.setattr(assistant_chat, "_history", lambda db, chat_id, before: ([], False))
    assistant_chat._converse(turn, uuid4(), uuid4(), [], [], {"in": None, "out": None}, lambda e: None)
    assert sent == bench_sent
