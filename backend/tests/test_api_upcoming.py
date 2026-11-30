"""What's due soon in a book (GET /v1/books/{id}/upcoming and the dashboard's upcoming)."""
import uuid
from datetime import date, timedelta

from api_helpers import add_category, auth, new_book_with_accounts, signed_up
from sqlalchemy import text


def db_today(database) -> date:
    with database.connect() as c:
        return c.execute(text("select (now() at time zone 'UTC')::date")).scalar()


def item(database, user_id, book, account, amount, mode, starts_on, unit="month", **more):
    """Straight into the table as the book's owner would: the API for items is tested in test_api_recurring.py."""
    rid = uuid.uuid4()
    cols = {"id": rid, "book_id": book, "type": more.pop("type", "expense"), "account_id": account, "amount": amount,
            "mode": mode, "every": 1, "unit": unit, "starts_on": starts_on, "created_by": user_id, **more}
    with database.begin() as c:
        c.execute(text(f"insert into recurring ({', '.join(cols)}) values ({', '.join(':' + k for k in cols)})"), cols)
    return str(rid)


def user_id(client, u):
    return client.get("/v1/me", headers=auth(u)).json()["id"]


def test_upcoming(client, database):
    """R-REC-13: the next days' recurring items not yet recorded or skipped, a reminder's earlier unpaid days on top as
    overdue, paused items left out, and credit card statements and loan installments with something left to pay;
    only for the book's members; the dashboard has the next 14 days."""
    today = db_today(database)
    u, stranger = signed_up(client), signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    base = f"/v1/books/{bid}"
    me = user_id(client, u)
    rent = add_category(client, u, bid, "Rent")
    power = item(database, me, bid, accts["Bank"], 800_000, "remind", today - timedelta(days=40), payee="EVN")
    salary = item(database, me, bid, accts["Bank"], 9_000_000, "auto", today + timedelta(days=3), type="income")
    lease = item(database, me, bid, accts["Bank"], 5_000_000, "auto", today, category_id=rent["id"])
    paused = item(database, me, bid, accts["Cash"], 1, "remind", today, unit="day", paused_at=today)
    skipped = item(database, me, bid, accts["Cash"], 2, "remind", today - timedelta(days=1), unit="week")
    with database.begin() as c:
        c.execute(text("insert into recurring_skips (recurring_id, book_id, due_on) values (:r, :b, :d)"),
                  {"r": skipped, "b": bid, "d": today - timedelta(days=1)})

    def listed(days=14):
        r = client.get(f"{base}/upcoming?days={days}", headers=auth(u))
        assert r.status_code == 200, r.text
        return [(x["kind"], x["recurring_id"], x["due_on"], x["overdue"]) for x in r.json()]

    with database.connect() as c:
        overdue = [d.isoformat() for (d,) in c.execute(text("select * from recurring_dates(:s, 1, 'month', null, :s, :y)"),
                                                       {"s": today - timedelta(days=40), "y": today - timedelta(days=1)})]
    got = listed()
    assert [g[2] for g in got if g[1] == power and g[3]] == overdue and len(overdue) == 2
    assert got[:2] == [("recurring", power, d, True) for d in overdue]
    assert ("recurring", salary, (today + timedelta(days=3)).isoformat(), False) in got
    assert ("recurring", lease, today.isoformat(), False) in got
    assert ("recurring", skipped, (today + timedelta(days=6)).isoformat(), False) in got
    assert not [g for g in got if g[1] == paused] and not [g for g in got if g[1] == skipped and g[2] < today.isoformat()]
    first = next(x for x in client.get(f"{base}/upcoming", headers=auth(u)).json() if x["recurring_id"] == lease)
    assert (first["name"], first["amount"], first["currency"], first["mode"], first["type"]) == ("Rent", 5_000_000, "VND", "auto", "expense")

    client.post(f"{base}/transactions", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "occurred_on": today.isoformat(),
        "entries": [{"account_id": accts["Bank"], "amount": -5_000_000}]})
    with database.begin() as c:
        c.execute(text("update transactions set recurring_id = :r, due_on = :d where book_id = :b and occurred_on = :d"
                       " and recurring_id is null"), {"r": lease, "d": today, "b": bid})
    assert not [g for g in listed() if g[1] == lease and g[2] == today.isoformat()]
    assert not [g for g in listed(1) if g[1] == salary]

    r = client.post(f"{base}/accounts", headers=auth(u), json={
        "id": str(uuid.uuid4()), "name": "Loan", "kind": "loan", "opening_balance": -12_000_000,
        "opened_on": (today - timedelta(days=60)).isoformat(), "installment": 1_000_000,
        "payment_due_day": (today + timedelta(days=5)).day})
    assert r.status_code == 201, r.text
    loan = [x for x in client.get(f"{base}/upcoming?days=40", headers=auth(u)).json() if x["kind"] == "loan"]
    assert len(loan) == 1 and loan[0]["account_id"] == r.json()["id"] and loan[0]["amount"] == 1_000_000

    r = client.post(f"{base}/accounts", headers=auth(u), json={
        "id": str(uuid.uuid4()), "name": "Card", "kind": "credit_card", "opening_balance": 0,
        "opened_on": (today - timedelta(days=60)).isoformat(), "statement_day": (today - timedelta(days=3)).day,
        "payment_due_day": (today + timedelta(days=10)).day})
    assert r.status_code == 201, r.text
    card = r.json()["id"]
    for day, amount in ((today - timedelta(days=10), -100_000), (today - timedelta(days=1), -40_000)):
        client.post(f"{base}/transactions", headers=auth(u), json={
            "id": str(uuid.uuid4()), "type": "expense", "occurred_on": day.isoformat(),
            "entries": [{"account_id": card, "amount": amount}]})
    cards = [x for x in client.get(f"{base}/upcoming?days=40", headers=auth(u)).json() if x["kind"] == "card"]
    assert [(x["account_id"], x["amount"], x["due_on"]) for x in cards] == [(card, 100_000, (today + timedelta(days=10)).isoformat())]

    dash = client.get(f"{base}/dashboard", headers=auth(u)).json()
    assert [x["recurring_id"] for x in dash["upcoming"]][:1] == [power]
    assert client.get(f"{base}/upcoming", headers=auth(stranger)).status_code == 404
    assert client.get(f"{base}/upcoming?days=401", headers=auth(u)).status_code == 422


def test_upcoming_leaves_out_what_wont_be_due(client, database):
    """R-REC-13: an item on an archived account, a day the job added and that was deleted since, an automatic item's
    past days, and a reminder's days while it was paused aren't listed; a reminder shows at most its last three
    unpaid days, so it can't push out the rest; viewers read it too."""
    today = db_today(database)
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    base = f"/v1/books/{bid}"
    me = user_id(client, u)
    viewer_name = f"v_{uuid.uuid4().hex[:8]}"
    viewer = signed_up(client, viewer_name)
    client.post(f"{base}/members", headers=auth(u), json={"username": viewer_name, "role": "viewer"})
    client.post(f"/v1/me/book-invites/{bid}/accept", headers=auth(viewer))
    r = client.post(f"{base}/accounts", headers=auth(u), json={
        "id": str(uuid.uuid4()), "name": "Old bank", "kind": "checking", "opening_balance": 0,
        "opened_on": (today - timedelta(days=30)).isoformat()})
    old = r.json()["id"]
    on_old = item(database, me, bid, old, 1, "remind", today - timedelta(days=5), unit="day")
    client.patch(f"{base}/accounts/{old}", headers=auth(u), json={"version": r.json()["version"], "archived": True})
    daily = item(database, me, bid, accts["Cash"], 1, "remind", today - timedelta(days=366), unit="day")
    auto = client.post(f"{base}/recurring", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "account_id": accts["Cash"], "amount": 3, "mode": "auto",
        "every": 1, "unit": "day", "starts_on": (today - timedelta(days=4)).isoformat()}).json()
    with database.connect() as c:
        gone = c.execute(text("select id, version from transactions where recurring_id = :r and due_on = :d"),
                         {"r": auto["id"], "d": today}).one()
    assert client.delete(f"{base}/transactions/{gone.id}?version={gone.version}", headers=auth(u)).status_code == 204
    paused = client.post(f"{base}/recurring", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "account_id": accts["Cash"], "amount": 4, "mode": "remind",
        "every": 1, "unit": "day", "starts_on": today.isoformat()}).json()
    p = client.patch(f"{base}/recurring/{paused['id']}", headers=auth(u), json={"version": 1, "paused": True}).json()
    with database.begin() as c:
        c.execute(text("update recurring set starts_on = starts_on - 10, paused_at = now() - interval '10 days'"
                       " where id = :i"), {"i": paused["id"]})
    client.patch(f"{base}/recurring/{paused['id']}", headers=auth(u), json={"version": p["version"] + 1, "paused": False})
    card = client.post(f"{base}/accounts", headers=auth(u), json={
        "id": str(uuid.uuid4()), "name": "Card", "kind": "credit_card", "opening_balance": 0,
        "opened_on": (today - timedelta(days=60)).isoformat(), "statement_day": (today - timedelta(days=3)).day,
        "payment_due_day": (today + timedelta(days=5)).day}).json()["id"]
    client.post(f"{base}/transactions", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "occurred_on": (today - timedelta(days=10)).isoformat(),
        "entries": [{"account_id": card, "amount": -100_000}]})

    got = client.get(f"{base}/upcoming", headers=auth(viewer))
    assert got.status_code == 200, got.text
    rows = [(x["recurring_id"] or x["account_id"], x["due_on"], x["overdue"]) for x in got.json()]
    assert not [r for r in rows if r[0] == on_old]
    assert [r[1] for r in rows if r[0] == daily and r[2]] == [(today - timedelta(days=n)).isoformat() for n in (3, 2, 1)]
    assert [r[1] for r in rows if r[0] == auto["id"]] == [(today + timedelta(days=n)).isoformat() for n in range(1, 15)]
    assert [r[1] for r in rows if r[0] == paused["id"]][0] == today.isoformat()
    assert (card, (today + timedelta(days=5)).isoformat(), False) in rows
    with database.begin() as c:
        c.execute(text("update books set archived_at = now() where id = :b"), {"b": bid})
    assert client.get(f"{base}/upcoming", headers=auth(u)).json() == []
