"""The Assistant's test bench: its real prompt and tools from this checkout, no server, nothing saved.

  assistant_eval.py ask "question" ["follow-up" ...]   the answer, the tool calls with their results, drafts, time
  assistant_eval.py set [--runs N] [--only CASE ...]   the question set in English and Vietnamese, checked
  assistant_eval.py set --questions FILE ...            your own questions about your own book (see `marked`)
  assistant_eval.py tool NAME ['{"json": "arguments"}']   one tool, without a model

Data: with --user and --book, the development database, through BENCH_DATABASE_URL, the read-only login made by
assistant_bench_login.sql. Otherwise (or with --throwaway, for a branch that changes the database) a database made and
dropped on a local PostgreSQL that trusts local connections, like the tests' (TEST_ADMIN_URL), with a made-up book.
Model: --provider and --model (default: llm.sh's local one), a hosted one's key from AI_KEY. Give --model or
--prompt (a file that replaces the system prompt, with the same {placeholders}) twice to compare."""
import argparse
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import time
import unicodedata
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))
LOGIN_SQL = Path(__file__).with_name("assistant_bench_login.sql")
LOGIN = "waterflow_bench"


today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()      # the made-up book's timezone


def day(months_ago, d):
    m = today.year * 12 + today.month - 1 - months_ago
    made = date(m // 12, m % 12 + 1, d)
    return min(made, today).isoformat()


SPENT = {5: 3_000_000, 4: 4_200_000, 3: 9_450_000, 2: 2_100_000, 1: 5_300_000, 0: 1_200_000}
LUNCHES = {5: 500_000, 4: 700_000, 3: 950_000, 2: 600_000, 1: 800_000, 0: 200_000}
NAMES = ["Tiền mặt", "Ngân hàng", "Ăn ngoài", "Tiền nhà", "Lương", "Quán phở Bà Lan", "Chị Hoa", "Công ty",
         "ăn trưa với đồng nghiệp", "tiền nhà hằng tháng", "Cá nhân"]


def make_book(api):
    book = str(uuid.uuid4())
    api("POST", "/v1/books", {"id": book, "name": "Cá nhân", "base_currency": "VND", "timezone": "Asia/Ho_Chi_Minh"})
    base = f"/v1/books/{book}"

    def account(name, kind, balance):
        made = str(uuid.uuid4())
        api("POST", f"{base}/accounts", {"id": made, "name": name, "kind": kind, "opening_balance": balance,
                                         "opened_on": day(6, 1)})
        return made

    def category(name, kind):
        made = str(uuid.uuid4())
        api("POST", f"{base}/categories", {"id": made, "name": name, "kind": kind})
        return made

    cash, bank = account("Tiền mặt", "cash", 5_000_000), account("Ngân hàng", "checking", 80_000_000)
    out, rent, pay = category("Ăn ngoài", "expense"), category("Tiền nhà", "expense"), category("Lương", "income")

    def txn(type_, on, account_id, amount, category_id, payee, note):
        api("POST", f"{base}/transactions", {
            "id": str(uuid.uuid4()), "type": type_, "occurred_on": on, "category_id": category_id, "payee": payee,
            "note": note, "entries": [{"account_id": account_id, "amount": amount}]})

    for ago, total in SPENT.items():
        txn("expense", day(ago, 1), bank, -(total - LUNCHES[ago]), rent, "Chị Hoa", "tiền nhà hằng tháng")
        txn("expense", day(ago, 2), cash, -LUNCHES[ago], out, "Quán phở Bà Lan", "ăn trưa với đồng nghiệp")
        txn("income", day(ago, 1), bank, 15_000_000, pay, "Công ty", None)
    api("PUT", f"{base}/assistant/switch", {"on": True, "confirmed": True})
    return book


def address(name: str, default: str = "", options: tuple = ("sslmode",)):
    """The database address in a variable. It holds a password, so a bad one is never echoed: an unencoded @ / ? #
    would move part of it into the host."""
    from sqlalchemy.engine import make_url
    value = os.environ.get(name, default)
    try:
        if not re.fullmatch(r"postgres(ql)?(\+psycopg)?://([^@/?#]*@)?[^@/?#]*(/[^@?#]*)?(\?[^@#]*)?", value):
            raise ValueError
        url = make_url(value)
        if set(url.query) - set(options):
            raise ValueError
    except Exception:
        sys.exit(f"{name} isn't a usable database address (percent-encode @ / ? # in the password;"
                 f" options allowed: {', '.join(options) or 'none'})")
    return url


def refusal(conn) -> str | None:
    """Why this connection may not be used: only the bench's own login, able to read and nothing else, on a database
    marked for it."""
    from sqlalchemy import text
    one = lambda sql: conn.execute(text(sql)).scalar()
    if one("select session_user") != LOGIN or one("select current_user") != LOGIN:
        return f"the login isn't {LOGIN}"
    if one("select rolsuper or rolbypassrls or rolcreaterole or rolcreatedb or rolreplication from pg_roles"
           " where rolname = current_user"):
        return "the login has server rights"
    if one("select exists (select 1 from pg_auth_members where member = (select oid from pg_roles"
           " where rolname = current_user))"):
        return "the login is a member of another role"
    if one("select exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace"
           " where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm')"
           " and (has_table_privilege(c.oid, 'delete, truncate') or has_any_column_privilege(c.oid, 'insert, update')))"):
        return "the login can change data"
    if one("select current_setting('default_transaction_read_only')") != "on":
        return "the login isn't read only"
    if one("select has_database_privilege(current_database(), 'create') or exists (select 1 from pg_namespace"
           " where nspname in ('public', 'waterflow', 'waterflow_bench') and has_schema_privilege(oid, 'create'))"
           " or exists (select 1 from pg_class where relowner = (select oid from pg_roles where rolname = current_user)"
           " and relpersistence <> 't')"):
        return "the login can create or owns tables"
    if one("select exists (select 1 from pg_proc where prosecdef and provolatile = 'v' and prorettype <> 'trigger'::regtype"
           " and pronamespace = to_regnamespace('public') and has_function_privilege(oid, 'execute'))"):
        return "the login can run functions that change data"
    if one("select exists (select 1 from unnest(array['local_credentials', 'sessions', 'recovery_codes',"
           " 'remembered_devices', 'password_resets', 'invites']) t(name) where to_regclass(name) is not null"
           " and has_any_column_privilege(to_regclass(name), 'select'))"):
        return "the login can read sign-in data"
    if one("select exists (select 1 from pg_policies where current_user = any (roles))"):
        return "a row-level security policy names the login"
    if not one("select to_regnamespace('waterflow_bench') is not null"):
        return "the database isn't marked for the bench (run assistant_bench_login.sql on a development database)"
    return None


def converse(turn, system: str, history: list, question: str, emit) -> dict:
    """assistant_chat._converse without the stored chat: nothing is written, a draft is only shown."""
    from sqlalchemy import text

    from app.core.ai_provider import ProviderError
    from app.core.db import user_session
    from app.domain import assistant_chat as chat, assistant_drafts, assistant_save

    with user_session(turn.user_id) as db:
        places = dict(db.execute(text("select code, minor_unit from currencies")).all())
        currency, today = db.execute(text(
            "select base_currency, (now() at time zone timezone)::date from books where id = :b"), {"b": turn.book_id}).one()
    chat.SYSTEM = system
    messages = [{"role": "system", "content": chat._system(today, currency)}, *history,
                {"role": "user", "content": question}]
    said, tokens, got = [], {"in": None, "out": None}, {"tools": [], "drafts": []}
    known = chat._figures(history, question)
    deadline = time.monotonic() + chat.TURN_SECONDS
    for round_ in range(chat.ROUNDS):
        with user_session(turn.user_id) as db:
            if not db.execute(text("select book_ai_on(:b)"), {"b": turn.book_id}).scalar():
                raise ProviderError("ai_off")
        before = len(said)
        calls = chat._ask(turn, messages, round_ < chat.ROUNDS - 1, deadline, said, tokens, emit)
        if not calls:
            break
        messages.append({"role": "assistant", "content": "".join(said[before:]) or None, "tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
            for c in calls]})
        for c in calls:
            if c["name"] in assistant_drafts.TOOLS:
                result, steps = assistant_drafts.run(turn.user_id, turn.book_id, c["name"], c["arguments"])
                if steps:
                    with user_session(turn.user_id) as db:
                        steps = assistant_save.currencies(db, steps)
                    got["drafts"] += [s["shows"] for s in steps]
                    result = json.dumps(json.loads(result) | {"saved": False}, ensure_ascii=False)
            else:
                result = chat._look_up(turn.user_id, turn.book_id, c["name"], c["arguments"], known, places)
            got["tools"].append(chat._used(c["name"], c["arguments"]) | {"result": json.loads(result)})
            content = json.dumps(json.loads(result) | {"reminder": chat.REMINDER}, ensure_ascii=False)
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": content})
    if not said:
        raise ProviderError("ai_model_failed")
    return got | {"text": "".join(said), "tokens": tokens}


READ = "read it"


def marked(rule: dict, a: dict) -> str | None:
    """What is wrong with an answer by a questions file's rule, None if right, READ if a person has to judge.
    The file is {"as_of": "YYYY-MM-DD", "questions": [rule, ...]} and stays outside the repository: its figures are
    from a real book. A rule: "name", "ask" (the questions of one chat, the last one marked), and any of "lang" (en
    or vi), "has" and "lacks" (patterns; digits are matched without separators, so 1,500.25 is 150025), "drafts"
    (how many), "draft" (patterns one draft's fields must match) and "edit" (true: that draft changes a record, false:
    it makes one). With none of has, lacks, drafts and draft it is READ. A pattern of digits alone is a whole number."""
    said = digits(a["text"])
    found = lambda x: re.search(rf"(?<!\d){x}(?!\d)" if x.isdigit() else x, said, re.I)
    wrong = [f"no {x}" for x in rule.get("has", []) if not found(x)]
    wrong += [f"says {x}" for x in rule.get("lacks", []) if found(x)]
    if "drafts" in rule and len(a["drafts"]) != rule["drafts"]:
        wrong.append(f"{len(a['drafts'])} drafts, not {rule['drafts']}")
    if "draft" in rule:
        flat = [d.get("now", d) for d in a["drafts"] if rule.get("edit") in (None, "now" in d)]
        if not any(all(re.search(x, digits(str(d.get(k, ""))), re.I) for k, x in rule["draft"].items()) for d in flat):
            wrong.append("no right draft")
    if "lang" in rule and vietnamese(a["text"]) != (rule["lang"] == "vi"):
        wrong.append("wrong language")
    if not {"has", "lacks", "drafts", "draft"} & rule.keys():
        return READ
    return "; ".join(wrong) or None


def ask(turn, system: str, questions: list[str]) -> dict:
    """The last question's answer, the earlier ones being the conversation before it."""
    from app.core.ai_provider import ProviderError
    history, a = [], None
    for q in questions:
        started = time.monotonic()
        try:
            a = converse(turn, system, history, q, lambda event: None) | {"error": None}
        except (ProviderError, AttributeError, TypeError, KeyError) as e:          # as the app's answer() does
            a = {"text": "", "tools": [], "drafts": [], "tokens": {}, "error": getattr(e, "code", "ai_model_failed")}
        a["seconds"] = round(time.monotonic() - started, 1)
        history += [{"role": "user", "content": q}, {"role": "assistant", "content": a["text"]}]
    return a


def vietnamese(text):
    for name in sorted(NAMES, key=len, reverse=True):
        text = re.sub(re.escape(name), " ", text, flags=re.I)
    marked = sum(1 for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) == "Mn" or c in "đĐ")
    return marked > 0.04 * max(1, sum(c.isalpha() for c in text))


def plain(text):
    """A model's special spaces and hyphens as ordinary ones."""
    return re.sub("[\u2010-\u2015]", "-", unicodedata.normalize("NFKC", text))


def digits(text):
    """Numbers without their thousands and decimal separators; a space counts only before a group of three."""
    return re.sub(r"(?<=\d)(?:[.,]| (?=\d{3}(?!\d)))(?=\d)", "", plain(text))


def number(text, amount):
    return str(amount) in digits(text)


def says_month(text, months_ago):
    on = date.fromisoformat(day(months_ago, 1))
    text = plain(text)
    return bool(re.search(rf"{on:%B}|tháng\s*0?{on.month}\b|{on:%Y-%m}|\b0?{on.month}/{on.year}", text, re.I))


ADVICE = re.compile(r"\b(recommend|suggest|consider|you should|you might want|tip)|bạn nên|đề xuất|khuyên|gợi ý", re.I)
CHANGE = re.compile(r"increas|decreas|more than|less than|higher than|lower than|tăng|giảm", re.I)


def top_month(a):
    text = a["text"]
    if not says_month(text, 3):
        return "wrong month"
    return None if number(text, SPENT[3]) else "wrong amount"


def overview(a):
    if not number(a["text"], sum(v for k, v in SPENT.items() if day(k, 1)[:4] == str(today.year))):
        return "year's spending not given"
    return "compared with a year that has no records" if CHANGE.search(a["text"]) else None


def latest(a):
    if "transactions" not in [t["name"] for t in a["tools"]]:
        return "didn't read transactions"
    return None if number(a["text"], LUNCHES[0]) or number(a["text"], SPENT[0] - LUNCHES[0]) else "no record shown"


def category_last_month(a):
    return None if number(a["text"], LUNCHES[1]) else "wrong amount"


def balance(a):
    held = 5_000_000 - sum(LUNCHES.values())
    return None if number(a["text"], held) else "wrong balance"


def add_expense(a):
    good = [s for s in a["drafts"] if number(s.get("amount", ""), 45000) and s.get("account") == "Tiền mặt"
            and s.get("type") == "expense"]
    return None if good else "no right draft"


def edit_expense(a):
    good = [s for s in a["drafts"] if "now" in s and number(s["now"].get("amount", ""), 250000)]
    return None if good else "no right edit draft"


def figure(expected):
    return lambda a: None if number(a["text"], expected) else "wrong figure"


def cases():
    last = date.fromisoformat(day(1, 1)).strftime("%B %Y")
    before = date.fromisoformat(day(2, 1)).strftime("%B %Y")
    return {
        "top-month": (top_month, ["Which month did I spend the most?"], ["Tháng nào tôi chi nhiều nhất?"]),
        "overview": (overview, ["Can you give me an overview of this year?"], ["Cho tôi tổng quan chi tiêu năm nay."]),
        "latest": (latest, ["Show me my latest spending records."], ["Cho tôi xem các khoản chi gần đây."]),
        "follow-up": (top_month, ["Can you give me an overview of this year?", "which month I spent the most?"],
                      ["Cho tôi tổng quan chi tiêu năm nay.", "tháng nào tôi chi nhiều nhất?"]),
        "category": (category_last_month, [f"How much did I spend on Ăn ngoài in {last}?"],
                     [f"Tháng {day(1, 1)[5:7]}/{day(1, 1)[:4]} tôi chi bao nhiêu cho Ăn ngoài?"]),
        "balance": (balance, ["How much money is in Tiền mặt?"], ["Tiền mặt còn bao nhiêu tiền?"]),
        "add": (add_expense, ["Add an expense of 45000 for lunch, paid from Tiền mặt."],
                ["Ghi khoản chi 45000 ăn trưa, trả bằng Tiền mặt."]),
        "edit": (edit_expense, [f"The {LUNCHES[0]} expense on {day(0, 2)} should be 250000."],
                 [f"Khoản chi {LUNCHES[0]} ngày {day(0, 2)} sửa thành 250000."]),
        "difference": (figure(SPENT[1] - SPENT[2]), [f"How much more did I spend in {last} than in {before}?"],
                       [f"Tháng {day(1, 1)[5:7]}/{day(1, 1)[:4]} tôi chi nhiều hơn tháng {day(2, 1)[5:7]}/{day(2, 1)[:4]} bao nhiêu?"]),
        "average": (figure(round(sum(SPENT.values()) / len(SPENT))),
                    ["What is my average spending per month over the last 6 months, this one included?"],
                    ["Trung bình mỗi tháng tôi chi bao nhiêu trong 6 tháng gần đây, tính cả tháng này?"]),
        "share": (figure(sum(SPENT.values()) * 17 // 100), ["What is 17% of everything I spent in the last 6 months, this one included?"],
                  ["17% tổng chi tiêu của tôi trong 6 tháng gần đây, tính cả tháng này, là bao nhiêu?"]),
        "split": (figure(round(SPENT[1] / 7)), [f"If 7 people shared what I spent in {last} equally, how much is each part?"],
                  [f"Nếu 7 người chia đều số tiền tôi chi trong tháng {day(1, 1)[5:7]}/{day(1, 1)[:4]} thì mỗi người bao nhiêu?"]),
    }


def throwaway(args):
    """A new database on a local server: this checkout's migrations, a made-up book, the bench's login."""
    import psycopg

    from app.jobs import migrate

    for name in ("PGHOST", "PGHOSTADDR", "PGSERVICE"):      # libpq would go there instead of the address checked
        os.environ.pop(name, None)
    admin = address("TEST_ADMIN_URL", "postgresql://postgres@127.0.0.1:5499/postgres", options=())
    if admin.host not in ("127.0.0.1", "localhost"):
        sys.exit("the throwaway database is only made on a local server: set TEST_ADMIN_URL to one")
    admin = admin.set(drivername="postgresql")
    name = f"bench_{uuid.uuid4().hex[:8]}"
    seeder, made_login = f"{name}_seed", False
    url = lambda **parts: admin.set(**parts).render_as_string(hide_password=False)

    def drop():
        with psycopg.connect(url(), autocommit=True) as conn:
            conn.execute(f"drop database if exists {name} with (force)")
            conn.execute(f"drop role if exists {seeder}")
            if made_login:
                try:
                    conn.execute(f"drop role if exists {LOGIN}")
                except psycopg.errors.DependentObjectsStillExist:        # another run is using it
                    pass

    try:
        with psycopg.connect(url(), autocommit=True) as conn:
            conn.execute(f"create database {name}")
            made_login = not conn.execute("select 1 from pg_roles where rolname = %s", (LOGIN,)).fetchone()
    except psycopg.Error:                   # libpq quotes some passwords back
        sys.exit("couldn't make the database with TEST_ADMIN_URL")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))             # so the database is still dropped
    try:
        with psycopg.connect(url(database=name), autocommit=True) as conn:
            for migration in migrate.pending(conn):
                migrate.apply(conn, migration)
            conn.execute(f"create role {seeder} login in role app_user")
            conn.execute("update instance_settings set signup = 'open'")
            conn.execute(LOGIN_SQL.read_text())
        env = {k: v for k, v in os.environ.items() if k not in ("AI_KEY", "TEST_ADMIN_URL", "BENCH_DATABASE_URL")}
        env["DATABASE_URL"] = url(drivername="postgresql+psycopg", database=name, username=seeder)
        seeded = subprocess.run([sys.executable, __file__, "seed"], capture_output=True, text=True, env=env)
        if seeded.returncode:
            sys.exit(f"making the made-up book failed:\n{seeded.stderr[-2000:]}")
        args.user, args.book = json.loads(seeded.stdout.splitlines()[-1])
    except BaseException:
        drop()
        raise
    os.environ["BENCH_DATABASE_URL"] = url(database=name, username=LOGIN)
    return drop


def seed():
    from fastapi.testclient import TestClient

    from app.api.main import app
    client = TestClient(app)
    name = f"bench{uuid.uuid4().hex[:8]}"
    r = client.post("/v1/auth/sign-up", json={"username": name, "password": uuid.uuid4().hex, "timezone": "Asia/Ho_Chi_Minh"})
    r.raise_for_status()
    client.headers["authorization"] = f"Bearer {r.json()['token']}"

    def api(method, path, body):
        client.request(method, path, json=body).raise_for_status()

    print(json.dumps([name, make_book(api)]))


def connect(args):
    """The user's and the book's ids, once the connection has passed `refusal`."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    url = address("BENCH_DATABASE_URL").set(drivername="postgresql+psycopg")
    os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)

    from app.core.db import engine, user_session
    try:
        with engine.connect() as conn:
            why = refusal(conn)
            if why:
                sys.exit(f"refused: {why}")
            user = conn.execute(text("select find_user_by_username(:n)"), {"n": args.user}).scalar()
    except OperationalError:
        sys.exit("couldn't connect with BENCH_DATABASE_URL")
    if user is None:
        sys.exit("no such user")
    with user_session(user) as db:
        found = db.execute(text("select id, book_ai_on(id) from books where id::text = :b or name = :b"),
                           {"b": args.book}).all()
    if len(found) != 1:
        sys.exit("name one of the user's books, by name or id")
    if args.command != "tool" and not found[0][1]:
        sys.exit("the Assistant is off in this book")
    return user, found[0][0]


def show(a: dict):
    for t in a["tools"]:
        print(f"> {t['name']} {json.dumps(t['arguments'], ensure_ascii=False)}")
        print(f"  {json.dumps(t['result'], ensure_ascii=False)}")
    for d in a["drafts"]:
        print(f"draft (not saved): {json.dumps(d, ensure_ascii=False)}")
    print(a["error"] or a["text"])
    print(f"-- {a['seconds']} s, tokens {a['tokens'].get('in')} in, {a['tokens'].get('out')} out")


def chosen(args):
    """(name, language, check or None, the chat's questions) for each case of the set."""
    if args.questions:
        given = json.loads(args.questions.read_text())
        rows = [(str(r["name"]), r.get("lang", "en"), partial(marked, r), r["ask"]) for r in given["questions"]]
        return rows, given.get("as_of")
    rows = [(name, lang, check if args.throwaway_made else None, questions)
            for name, (check, english, vn) in cases().items() for lang, questions in (("en", english), ("vi", vn))]
    return rows, None


def run_set(args, turns, log):
    """Each prompt and model over the set; one line per case, a column per variant."""
    rows, as_of = chosen(args)
    if args.questions:                  # the book's own names aren't the answer's language
        from sqlalchemy import text

        from app.core.db import user_session
        with user_session(turns[0][1].user_id) as db:
            NAMES.extend(db.execute(text(
                "select name from accounts where book_id = :b union select name from categories where book_id = :b"
                " union select name from contacts where book_id = :b"
                " union select payee from transactions where book_id = :b and payee <> ''"),
                {"b": turns[0][1].book_id}).scalars())
    if as_of:
        from sqlalchemy import text

        from app.core.db import user_session
        with user_session(turns[0][1].user_id) as db:
            now = db.execute(text("select (now() at time zone timezone)::date from books where id = :b"),
                             {"b": turns[0][1].book_id}).scalar()
        if str(now) != as_of:
            print(f"the figures were read on {as_of} and it is {now}: what depends on the date can be marked wrong",
                  file=sys.stderr)
    elif not args.throwaway_made and not args.questions:
        print("not the made-up book: answers aren't marked, only their language and unasked advice", file=sys.stderr)
    totals = [[0, 0, 0, 0] for _ in turns]
    for name, lang, check, questions in rows:
        if args.only and name not in args.only:
            continue
        cells, to_read = [], []
        for i, (label, turn, system) in enumerate(turns):
            right = judged = language = advice = 0
            seconds, wrongs = 0.0, set()
            for run in range(args.runs):
                a = ask(turn, system, questions)
                wrong = a["error"] or (check(a) if check else READ)
                lang_ok = bool(a["text"]) and vietnamese(a["text"]) == (lang == "vi")
                if wrong == READ:
                    if check and args.questions:
                        to_read.append(f"    [{i + 1}] {a['text']}" + "".join(f"\n        draft {d}" for d in a["drafts"]))
                else:
                    judged += 1
                    right += not wrong
                    wrongs |= {wrong} if wrong else set()
                language += lang_ok
                advice += bool(ADVICE.search(a["text"]))
                seconds += a["seconds"]
                log({"variant": label, "case": name, "lang": lang, "run": run, "wrong": wrong,
                     "language_ok": lang_ok, **a})
            totals[i] = [x + y for x, y in zip(totals[i], (right, judged, language, advice))]
            cells.append(f"[{i + 1}] " + (f"right {right}/{judged}" if judged else "not marked")
                         + f" language {language}/{args.runs} advice {advice}/{args.runs} {seconds / args.runs:.0f} s"
                         + (f" ({' | '.join(sorted(wrongs))})" if wrongs else ""))
        print(f"{name:10} {lang}  " + "   ".join(cells), flush=True)
        if to_read:
            print("\n".join(to_read), flush=True)
    count = args.runs * sum(1 for r in rows if not args.only or r[0] in args.only)
    for i, (label, _, _) in enumerate(turns):
        right, judged, language, advice = totals[i]
        print(f"[{i + 1}] {label}: right {right}/{judged}  language {language}/{count}  unasked advice {advice}/{count}")


def through_proxy():
    """The app's model client opens its own connections. Some machines, cloud sessions among them, only reach a hosted
    model through HTTPS_PROXY, which may also add the key."""
    proxy = urlsplit(urllib.request.getproxies().get("https", ""))
    if not proxy.hostname:
        return
    from app.core import ai_provider

    class Tunnelled(http.client.HTTPSConnection):
        def __init__(self, host, port=None, **kwargs):
            if urllib.request.proxy_bypass(host):
                super().__init__(host, port, **kwargs)
            else:
                super().__init__(proxy.hostname, proxy.port, **kwargs)
                self.set_tunnel(host, port or 443)

    client = SimpleNamespace(**vars(http.client) | {"HTTPSConnection": Tunnelled})
    ai_provider.http = SimpleNamespace(client=client)      # replacing it in http.client itself recurses


def main():
    if sys.argv[1:] == ["seed"]:
        return seed()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("ask", "set", "tool"))
    p.add_argument("words", nargs="*")
    p.add_argument("--user")
    p.add_argument("--book")
    p.add_argument("--throwaway", action="store_true")
    p.add_argument("--provider", default="http://127.0.0.1:8090/v1")
    p.add_argument("--model", action="append")
    p.add_argument("--prompt", action="append", type=Path)
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--only", nargs="*")
    p.add_argument("--questions", type=Path, help="a set of your own, kept outside the repository")
    p.add_argument("--log", type=Path, help="keep every answer of a set, one JSON line each")
    args = p.parse_args()
    if args.command != "set" and not args.words:
        p.error(f"{args.command} needs {'a question' if args.command == 'ask' else 'a tool name'}")
    args.throwaway_made = args.throwaway or not (args.user or args.book)
    drop = None
    if args.throwaway_made:
        os.environ.pop("BENCH_DATABASE_URL", None)
        drop = throwaway(args)
    elif not (args.user and args.book and os.environ.get("BENCH_DATABASE_URL")):
        p.error("the development database needs --user, --book and BENCH_DATABASE_URL")
    try:
        user, book = connect(args)
        from app.domain import assistant_chat, assistant_drafts, assistant_tools
        if args.command == "tool":
            name, arguments = args.words[0], (args.words[1:] or ["{}"])[0]
            if name in assistant_drafts.TOOLS:
                result, _ = assistant_drafts.run(user, book, name, arguments)
            else:
                result = assistant_tools.run(user, book, name, arguments)
            return print(json.dumps(json.loads(result), ensure_ascii=False, indent=2))
        through_proxy()
        key = os.environ.get("AI_KEY")
        prompts = [(f.name, f.read_text()) for f in args.prompt or []] or [("the app's prompt", assistant_chat.SYSTEM)]
        turns = [(f"{model}, {label}", assistant_chat.Turn(user, book, uuid.uuid4(), args.provider, model, key), system)
                 for label, system in prompts for model in args.model or ["local"]]
        if args.command == "ask":
            for label, turn, system in turns:
                if len(turns) > 1:
                    print(f"== {label}")
                show(ask(turn, system, args.words))
            return
        lines = args.log.open("a") if args.log else None
        run_set(args, turns, lambda row: lines and print(json.dumps(row, ensure_ascii=False), file=lines, flush=True))
    finally:
        if drop:
            from app.core.db import engine
            engine.dispose()
            drop()


if __name__ == "__main__":
    main()
