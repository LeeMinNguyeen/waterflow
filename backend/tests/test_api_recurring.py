"""Users sign up through the API: the test database has open sign-up."""
import csv
import io
import uuid
import zipfile
from datetime import date, timedelta

from api_helpers import auth, new_book_with_accounts, signed_up
from sqlalchemy import text


def db_today(database) -> date:
    with database.connect() as c:
        return c.execute(text("select (now() at time zone 'UTC')::date")).scalar()


def member(client, owner, bid, role):
    name = f"m_{uuid.uuid4().hex[:8]}"
    uid = signed_up(client, name)
    client.post(f"/v1/books/{bid}/members", headers=auth(owner), json={"username": name, "role": role})
    client.post(f"/v1/me/book-invites/{bid}/accept", headers=auth(uid))
    return uid


def item_body(accts, today, **extra):
    return {"id": str(uuid.uuid4()), "type": "expense", "account_id": accts["Cash"], "amount": 50_000, "mode": "remind",
            "every": 1, "unit": "day", "starts_on": today.isoformat()} | extra


def make(client, u, bid, accts, today, **extra):
    r = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=item_body(accts, today, **extra))
    assert r.status_code == 201, r.text
    return r.json()


def txns(client, u, bid):
    return client.get(f"/v1/books/{bid}/transactions?limit=200", headers=auth(u)).json()["items"]


def test_an_automatic_item_starting_in_the_past_fills_those_days_and_a_reminder_adds_nothing(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    start = (today - timedelta(days=10)).isoformat()
    item = make(client, u, bid, accts, today, mode="auto", starts_on=start, payee="Rent")
    ts = [t for t in txns(client, u, bid) if t["type"] == "expense"]
    username = client.get("/v1/me", headers=auth(u)).json()["profile"]["username"]
    assert len(ts) == 11
    assert {t["payee"] for t in ts} == {"Rent"} and {t["created_by"] for t in ts} == {username}
    assert (item["version"], item["created_by"]) == (1, str(u))
    make(client, u, bid, accts, today, starts_on=start)
    assert len([t for t in txns(client, u, bid) if t["type"] == "expense"]) == 11


def test_a_retry_with_the_same_id_returns_the_same_item(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    body = item_body(accts, today)
    first = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=body)
    again = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=body)
    assert (first.status_code, again.status_code) == (201, 201) and again.json()["id"] == first.json()["id"]
    assert len(client.get(f"/v1/books/{bid}/recurring", headers=auth(u)).json()) == 1


def test_next_due_skips_paid_and_skipped_days(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    item = make(client, u, bid, accts, today - timedelta(days=3))
    base = f"/v1/books/{bid}/recurring/{item['id']}"
    assert client.get(base, headers=auth(u)).json()["next_due_on"] == today.isoformat()
    assert client.post(f"{base}/skip", headers=auth(u), json={"due_on": today.isoformat()}).status_code == 204
    tomorrow = (today + timedelta(days=1)).isoformat()
    assert client.get(base, headers=auth(u)).json()["next_due_on"] == tomorrow
    paid = client.post(f"{base}/pay", headers=auth(u), json={"id": str(uuid.uuid4()), "due_on": tomorrow, "amount": 1000})
    assert paid.status_code == 201, paid.text
    after = (today + timedelta(days=2)).isoformat()
    assert client.get(base, headers=auth(u)).json()["next_due_on"] == after
    assert client.get(f"/v1/books/{bid}/recurring", headers=auth(u)).json()[0]["next_due_on"] == after
    ended = make(client, u, bid, accts, today - timedelta(days=5), ends_on=(today - timedelta(days=1)).isoformat())
    assert client.get(f"/v1/books/{bid}/recurring/{ended['id']}", headers=auth(u)).json()["next_due_on"] is None


def test_a_viewer_reads_and_everyone_else_is_refused(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    item = make(client, u, bid, accts, today)
    base = f"/v1/books/{bid}/recurring"
    viewer = member(client, u, bid, "viewer")
    stranger = signed_up(client)
    due = {"due_on": today.isoformat()}
    pay = {"id": str(uuid.uuid4()), "due_on": today.isoformat(), "amount": 5}
    writes = [("post", base, item_body(accts, today)), ("patch", f"{base}/{item['id']}", {"version": 1, "amount": 9}),
              ("delete", f"{base}/{item['id']}?version=1", None), ("post", f"{base}/{item['id']}/pay", pay),
              ("post", f"{base}/{item['id']}/skip", due), ("delete", f"{base}/{item['id']}/skip/{today}", None)]
    assert client.get(base, headers=auth(viewer)).json()[0]["id"] == item["id"]
    assert client.get(f"{base}/{item['id']}", headers=auth(viewer)).status_code == 200
    for method, url, body in writes:
        kw = {"json": body} if body else {}
        assert (method, url, getattr(client, method)(url, headers=auth(viewer), **kw).status_code) == (method, url, 403)
        assert (method, url, getattr(client, method)(url, headers=auth(stranger), **kw).status_code) == (method, url, 404)
    assert client.get(base, headers=auth(stranger)).status_code == 404
    assert client.get(f"{base}/{item['id']}", headers=auth(stranger)).status_code == 404
    other_book, _ = new_book_with_accounts(client, u)
    assert client.get(f"/v1/books/{other_book}/recurring/{item['id']}", headers=auth(u)).status_code == 404


def test_update_and_delete_check_the_version(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    item = make(client, u, bid, accts, db_today(database))
    base = f"/v1/books/{bid}/recurring/{item['id']}"
    r = client.patch(base, headers=auth(u), json={"version": 1, "amount": 70_000, "payee": "Gym"})
    assert (r.status_code, r.json()["amount"], r.json()["payee"], r.json()["version"]) == (200, 70_000, "Gym", 2)
    assert client.patch(base, headers=auth(u), json={"version": 1, "amount": 1}).json() == {"detail": "conflict"}
    assert client.delete(f"{base}?version=1", headers=auth(u)).status_code == 409
    assert client.delete(f"{base}?version=2", headers=auth(u)).status_code == 204
    assert client.get(base, headers=auth(u)).status_code == 404


def test_a_start_more_than_366_days_back_is_refused(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    old = (today - timedelta(days=400)).isoformat()
    r = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=item_body(accts, today, mode="auto", starts_on=old))
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})
    item = make(client, u, bid, accts, today)
    r = client.patch(f"/v1/books/{bid}/recurring/{item['id']}", headers=auth(u), json={"version": 1, "starts_on": old})
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})


def test_the_number_of_items_is_limited(client, database, monkeypatch):
    from app.api.routes.v1 import recurring
    monkeypatch.setattr(recurring, "MAX_ITEMS", 2)
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    body = item_body(accts, today)
    assert client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=body).status_code == 201
    make(client, u, bid, accts, today)
    r = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=item_body(accts, today))
    assert (r.status_code, r.json()) == (409, {"detail": "recurring_limit"})
    assert client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=body).status_code == 201


def test_pause_and_resume(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    item = make(client, u, bid, accts, today - timedelta(days=5), mode="auto")
    base = f"/v1/books/{bid}/recurring/{item['id']}"
    paused = client.patch(base, headers=auth(u), json={"version": 1, "paused": True}).json()
    assert paused["paused_at"] and paused["paused_reason"] is None
    resumed = client.patch(base, headers=auth(u), json={"version": paused["version"], "paused": False}).json()
    assert resumed["paused_at"] is None and resumed["paused_reason"] is None


def test_an_item_whose_creator_can_no_longer_write_stays_paused(client, database):
    owner = signed_up(client)
    bid, accts = new_book_with_accounts(client, owner)
    editor = member(client, owner, bid, "editor")
    item = make(client, editor, bid, accts, db_today(database), mode="auto")
    base = f"/v1/books/{bid}/recurring/{item['id']}"
    paused = client.patch(base, headers=auth(owner), json={"version": 1, "paused": True}).json()
    client.patch(f"/v1/books/{bid}/members/{editor}", headers=auth(owner), json={"role": "viewer"})
    r = client.patch(base, headers=auth(owner), json={"version": paused["version"], "paused": False})
    assert (r.status_code, r.json()) == (409, {"detail": "creator_left"})
    client.patch(f"/v1/books/{bid}/members/{editor}", headers=auth(owner), json={"role": "editor"})
    with database.connect() as c:
        c.execute(text("update recurring set paused_reason = 'creator_left' where id = :i"), {"i": item["id"]})
        c.commit()
    current = client.get(base, headers=auth(owner)).json()
    r = client.patch(base, headers=auth(owner), json={"version": current["version"], "paused": False})
    assert (r.status_code, r.json()) == (409, {"detail": "creator_left"})


def test_paying_a_reminder_records_the_day_with_the_amount_paid(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    due = today - timedelta(days=2)
    item = make(client, u, bid, accts, due, payee="Rent", note="flat", count_next_month=True)
    base = f"/v1/books/{bid}/recurring/{item['id']}/pay"
    tid = str(uuid.uuid4())
    body = {"id": tid, "due_on": due.isoformat(), "amount": 62_000, "account_id": accts["Bank"]}
    r = client.post(base, headers=auth(u), json=body)
    assert r.status_code == 201, r.text
    t = r.json()
    assert (t["id"], t["type"], t["occurred_on"], t["payee"], t["note"]) == (tid, "expense", today.isoformat(), "Rent", "flat")
    assert [(e["account_id"], e["amount"]) for e in t["entries"]] == [(accts["Bank"], -62_000)]
    assert t["counted_on"] == (today.replace(day=1) + timedelta(days=32)).replace(day=1).isoformat()
    again = client.post(base, headers=auth(u), json=body)
    assert again.status_code == 201 and again.json()["id"] == tid
    r = client.post(base, headers=auth(u), json=body | {"id": str(uuid.uuid4())})
    assert (r.status_code, r.json()) == (409, {"detail": "recurring_paid"})
    r = client.post(base, headers=auth(u), json=body | {"id": str(uuid.uuid4()), "due_on": (due - timedelta(days=1)).isoformat()})
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})
    assert len([x for x in txns(client, u, bid) if x["payee"] == "Rent"]) == 1


def test_paying_an_income_and_a_transfer(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)

    def pay(item, **x):
        return client.post(f"/v1/books/{bid}/recurring/{item['id']}/pay", headers=auth(u), json={
            "id": str(uuid.uuid4()), "due_on": today.isoformat(), "amount": 9_000} | x)

    income = make(client, u, bid, accts, today, type="income")
    assert [e["amount"] for e in pay(income).json()["entries"]] == [9_000]
    move = make(client, u, bid, accts, today, type="transfer", to_account_id=accts["Bank"])
    yesterday = (today - timedelta(days=1)).isoformat()
    t = pay(move, account_id=accts["Bank"], occurred_on=yesterday, occurred_time="08:30:00").json()
    assert sorted((e["account_id"], e["amount"]) for e in t["entries"]) == sorted([(accts["Cash"], -9_000), (accts["Bank"], 9_000)])
    assert (t["occurred_on"], t["occurred_time"]) == (yesterday, "08:30:00")


def test_skip_and_unskip(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    item = make(client, u, bid, accts, today)
    base = f"/v1/books/{bid}/recurring/{item['id']}"
    day = {"due_on": today.isoformat()}
    assert client.post(f"{base}/skip", headers=auth(u), json=day).status_code == 204
    assert client.post(f"{base}/skip", headers=auth(u), json=day).status_code == 204
    r = client.post(f"{base}/skip", headers=auth(u), json={"due_on": (today - timedelta(days=1)).isoformat()})
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})
    assert client.delete(f"{base}/skip/{today}", headers=auth(u)).status_code == 204
    assert client.get(base, headers=auth(u)).json()["next_due_on"] == today.isoformat()
    client.post(f"{base}/pay", headers=auth(u), json={"id": str(uuid.uuid4()), "due_on": today.isoformat(), "amount": 5})
    r = client.post(f"{base}/skip", headers=auth(u), json=day)
    assert (r.status_code, r.json()) == (409, {"detail": "recurring_paid"})


def test_a_transfer_between_two_currencies_is_refused(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    usd = str(uuid.uuid4())
    client.post(f"/v1/books/{bid}/accounts", headers=auth(u), json={"id": usd, "name": "Dollars", "kind": "cash", "currency": "USD"})
    r = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json=item_body(
        accts, db_today(database), type="transfer", to_account_id=usd))
    assert (r.status_code, r.json()) == (422, {"detail": "transfer_currency"})


def test_the_export_lists_recurring_items(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    make(client, u, bid, accts, db_today(database), payee="Rent", every=2, unit="week", count_next_month=True)
    z = zipfile.ZipFile(io.BytesIO(client.get("/v1/me/export", headers=auth(u)).content))
    rows = list(csv.DictReader(io.StringIO(z.read("recurring.csv").decode("utf-8-sig"))))
    assert len(rows) == 1
    assert (rows[0]["Type"], rows[0]["Account"], rows[0]["Amount"], rows[0]["Currency"], rows[0]["Payee"], rows[0]["Mode"],
            rows[0]["Every"], rows[0]["Unit"], rows[0]["Count in next month"]) == \
        ("expense", "Cash", "50000", "VND", "Rent", "remind", "2", "week", "Yes")


def test_a_reminder_resumes_whoever_made_it_and_pausing_again_keeps_why(client, database):
    owner = signed_up(client)
    bid, accts = new_book_with_accounts(client, owner)
    editor = member(client, owner, bid, "editor")
    today = db_today(database)
    remind = make(client, editor, bid, accts, today, mode="remind")
    base = f"/v1/books/{bid}/recurring/{remind['id']}"
    paused = client.patch(base, headers=auth(owner), json={"version": 1, "paused": True}).json()
    client.patch(f"/v1/books/{bid}/members/{editor}", headers=auth(owner), json={"role": "viewer"})
    r = client.patch(base, headers=auth(owner), json={"version": paused["version"], "paused": False})
    assert r.status_code == 200 and r.json()["paused_at"] is None, r.text

    auto = make(client, owner, bid, accts, today, mode="auto")
    with database.connect() as c:
        c.execute(text("update recurring set paused_at = now(), paused_reason = 'archived' where id = :i"), {"i": auto["id"]})
        c.commit()
    current = client.get(f"/v1/books/{bid}/recurring/{auto['id']}", headers=auth(owner)).json()
    again = client.patch(f"/v1/books/{bid}/recurring/{auto['id']}", headers=auth(owner),
                         json={"version": current["version"], "paused": True}).json()
    assert (again["paused_at"], again["paused_reason"]) == (current["paused_at"], "archived")


def test_pay_on_the_last_day_a_date_can_have(client, database):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    item = make(client, u, bid, accts, today, count_next_month=True)
    r = client.post(f"/v1/books/{bid}/recurring/{item['id']}/pay", headers=auth(u), json={
        "id": str(uuid.uuid4()), "due_on": today.isoformat(), "amount": 1, "occurred_on": "9999-12-31"})
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})


def first_of_month_back(today, months):
    y, m = divmod(today.year * 12 + today.month - 1 - months, 12)
    return date(y, m + 1, 1)


def post_repeating(client, u, bid, accts, on, repeat, tid=None, **extra):
    body = {"id": tid or str(uuid.uuid4()), "type": "expense", "occurred_on": on.isoformat(), "occurred_time": "08:30:00",
            "entries": [{"account_id": accts["Cash"], "amount": -77_000}], "payee": "Rent", "repeat": repeat} | extra
    return client.post(f"/v1/books/{bid}/transactions", headers=auth(u), json=body)


def monthly(**extra):
    return {"id": str(uuid.uuid4()), "mode": "auto", "every": 1, "unit": "month"} | extra


def items(database, bid):
    with database.connect() as c:
        return c.execute(text("select id::text, type::text, account_id::text, to_account_id::text, amount, payee, mode, every,"
                              " unit, starts_on, count_next_month from recurring where book_id = :b"), {"b": bid}).all()


def test_a_transaction_saved_with_repeat_is_the_first_day_of_its_new_item(client, database):
    """R-REC-14: a new expense, income or transfer saved with Repeat makes the item in the same step, from the
    transaction (its type, accounts, amount, category, payee, note, Count in next month, and its date as the start),
    linked to it as the first day; an automatic one gets its later days at once, a reminder none."""
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    start = first_of_month_back(today, 3)
    rep = monthly()
    r = post_repeating(client, u, bid, accts, start, rep)
    assert r.status_code == 201, r.text
    assert (r.json()["recurring_id"], r.json()["due_on"]) == (rep["id"], start.isoformat())
    assert items(database, bid) == [(rep["id"], "expense", accts["Cash"], None, 77_000, "Rent", "auto", 1, "month", start, False)]
    ts = [t for t in txns(client, u, bid) if t["type"] == "expense"]
    assert sorted(t["occurred_on"] for t in ts) == [first_of_month_back(today, k).isoformat() for k in (3, 2, 1, 0)]
    first = next(t for t in ts if t["id"] == r.json()["id"])
    assert first["occurred_time"].startswith("08:30") and [e["amount"] for e in first["entries"]] == [-77_000]

    other, other_accts = new_book_with_accounts(client, u)
    rep = monthly(mode="remind")
    r = post_repeating(client, u, other, other_accts, today, rep, type="transfer", payee=None,
                       entries=[{"account_id": other_accts["Cash"], "amount": -5_000}, {"account_id": other_accts["Bank"], "amount": 5_000}])
    assert r.status_code == 201, r.text
    assert items(database, other) == [(rep["id"], "transfer", other_accts["Cash"], other_accts["Bank"], 5_000, None, "remind", 1,
                                       "month", today, False)]
    assert len([t for t in txns(client, u, other) if t["type"] == "transfer"]) == 1


def test_repeat_is_all_or_nothing_and_a_retry_adds_nothing(client, database):
    """R-REC-14: if the item can't be made, the transaction isn't saved either; a retry of the same transaction makes
    nothing more, and Repeat on a retry of a transaction first saved without it makes no item."""
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    usd = str(uuid.uuid4())
    client.post(f"/v1/books/{bid}/accounts", headers=auth(u), json={
        "id": usd, "name": "Dollars", "kind": "cash", "currency": "USD", "opening_balance": 0, "opened_on": "2026-10-01"})
    r = post_repeating(client, u, bid, accts, today, monthly(), type="transfer", payee=None,
                       entries=[{"account_id": accts["Cash"], "amount": -5_000}, {"account_id": usd, "amount": 2}])
    assert r.status_code in (409, 422), r.text
    for bad in ({"type": "refund", "entries": [{"account_id": accts["Cash"], "amount": 77_000}]},
                {"type": "adjustment", "entries": [{"account_id": accts["Cash"], "amount": -1}]}):
        r = post_repeating(client, u, bid, accts, today, monthly(), **bad)
        assert (r.status_code, r.json()) == (422, {"detail": "invalid"})
    r = post_repeating(client, u, bid, accts, today - timedelta(days=400), monthly())
    assert (r.status_code, r.json()) == (422, {"detail": "invalid"})
    assert items(database, bid) == [] and not [t for t in txns(client, u, bid) if t["type"] in ("expense", "transfer")]

    tid, rep = str(uuid.uuid4()), monthly()
    assert post_repeating(client, u, bid, accts, today, rep, tid=tid).status_code == 201
    again = post_repeating(client, u, bid, accts, today - timedelta(days=5), rep, tid=tid)
    assert again.status_code == 201 and (again.json()["occurred_on"], again.json()["recurring_id"]) == (today.isoformat(), rep["id"])
    assert len(items(database, bid)) == 1 and len([t for t in txns(client, u, bid) if t["type"] == "expense"]) == 1

    plain = str(uuid.uuid4())
    assert post_repeating(client, u, bid, accts, today, None, tid=plain).status_code == 201
    late = post_repeating(client, u, bid, accts, today, monthly(), tid=plain)
    assert late.status_code == 201 and late.json()["recurring_id"] is None
    assert len(items(database, bid)) == 1


def test_repeat_needs_an_editor_and_an_edit_ignores_it(client, database):
    """R-REC-14: a viewer can't save with Repeat; an edit takes no Repeat and changes no link."""
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    viewer = member(client, u, bid, "viewer")
    r = post_repeating(client, viewer, bid, accts, today, monthly())
    assert r.status_code == 403
    t = post_repeating(client, u, bid, accts, today, None).json()
    body = {"version": t["version"], "type": "expense", "occurred_on": today.isoformat(), "entries": [{"account_id": accts["Cash"], "amount": -1_000}],
            "repeat": monthly(), "recurring_id": str(uuid.uuid4()), "due_on": today.isoformat()}
    r = client.put(f"/v1/books/{bid}/transactions/{t['id']}", headers=auth(u), json=body)
    assert r.status_code == 200, r.text
    assert r.json()["recurring_id"] is None and items(database, bid) == []


def test_repeat_on_a_request_racing_one_that_saved_the_transaction_makes_no_item(client, database):
    """R-REC-14: a second request with the same transaction id, sent while the first is still saving it, makes no item
    of its own: only a request that saved the transaction makes its item."""
    import threading
    import time

    from app.core.db import user_session
    from app.domain.transactions import Entry, TxnIn, create_transaction
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    today = db_today(database)
    tid, first, second = uuid.uuid4(), uuid.uuid4(), monthly()
    answer = {}
    with user_session(u) as s:
        assert create_transaction(s, TxnIn(id=tid, book_id=bid, type="expense", occurred_on=today, occurred_time=None,
                                           entries=[Entry(uuid.UUID(accts["Cash"]), -77_000)], recurring_id=first, due_on=today))
        racing = threading.Thread(target=lambda: answer.update(r=post_repeating(client, u, bid, accts, today, second, tid=str(tid))))
        racing.start()
        deadline = time.monotonic() + 10
        with database.connect() as c:
            while not c.execute(text("select count(*) from pg_stat_activity where datname = current_database()"
                                     " and wait_event_type = 'Lock'")).scalar():
                assert time.monotonic() < deadline, "the second request never waited for the first"
                time.sleep(0.05)
    racing.join(30)
    assert not racing.is_alive() and answer["r"].status_code == 201, answer.get("r") and answer["r"].text
    assert answer["r"].json()["recurring_id"] == str(first)
    assert items(database, bid) == [] and len([t for t in txns(client, u, bid) if t["type"] == "expense"]) == 1
    with user_session(u) as s:
        assert create_transaction(s, TxnIn(id=tid, book_id=bid, type="expense", occurred_on=today, occurred_time=None,
                                           entries=[Entry(uuid.UUID(accts["Cash"]), -77_000)])) is False
