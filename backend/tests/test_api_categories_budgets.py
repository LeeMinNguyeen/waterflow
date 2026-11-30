"""Users sign up through the API: the test database has open sign-up. Invite-only and setup are in test_sign_in.py."""
import threading
import time
import uuid

from api_helpers import add_category, auth, new_book_with_accounts, signed_up
from sqlalchemy import text


def test_a_category_with_a_siblings_name_is_name_taken(client):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    food = add_category(client, u, bid, "Food")
    add_category(client, u, bid, "Lunch", parent=food["id"])
    for parent in (None, food["id"]):
        r = client.post(f"/v1/books/{bid}/categories", headers=auth(u), json={
            "id": str(uuid.uuid4()), "name": "Food" if parent is None else "Lunch", "kind": "expense", "parent_id": parent})
        assert (r.status_code, r.json()) == (409, {"detail": "name_taken"})


def test_categories(client):
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    base = f"/v1/books/{bid}/categories"
    food = add_category(client, u, bid, "Ăn uống")
    out = add_category(client, u, bid, "Ăn ngoài", parent=food["id"])
    unused = add_category(client, u, bid, "Unused")
    savings = add_category(client, u, bid, "Tiết kiệm", kind="transfer")
    assert food["color"] == "#2563eb"
    assert {c["name"] for c in client.get(base, headers=auth(u)).json()} == {"Ăn uống", "Ăn ngoài", "Unused", "Tiết kiệm"}

    loop = client.patch(f"{base}/{food['id']}", headers=auth(u), json={"version": 1, "parent_id": out["id"]})
    assert (loop.status_code, loop.json()) == (422, {"detail": "invalid"})
    moved = client.patch(f"{base}/{out['id']}", headers=auth(u), json={"version": 1, "top_level": True, "color": ""}).json()
    assert (moved["parent_id"], moved["color"], moved["version"]) == (None, None, 2)
    client.patch(f"{base}/{out['id']}", headers=auth(u), json={"version": 2, "parent_id": food["id"]})

    client.post(f"/v1/books/{bid}/transactions", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "occurred_on": "2026-10-02", "category_id": out["id"],
        "entries": [{"account_id": accts["Cash"], "amount": -50_000}]})
    assert client.delete(f"{base}/{unused['id']}?version=1", headers=auth(u)).json() == {"deleted": True, "archived": False}
    assert client.delete(f"{base}/{food['id']}?version=1", headers=auth(u)).json() == {"detail": "has_subcategories"}
    assert client.delete(f"{base}/{out['id']}?version=3", headers=auth(u)).json() == {"deleted": False, "archived": True}
    assert "Ăn ngoài" not in {c["name"] for c in client.get(base, headers=auth(u)).json()}
    assert "Ăn ngoài" in {c["name"] for c in client.get(f"{base}?include_archived=true", headers=auth(u)).json()}
    kind = client.patch(f"{base}/{out['id']}", headers=auth(u), json={"version": 4, "kind": "transfer"})
    assert (kind.status_code, kind.json()) == (422, {"detail": "category_kind"})
    assert client.patch(f"{base}/{savings['id']}", headers=auth(u), json={"version": 9, "name": "x"}).json() == {"detail": "conflict"}


def test_two_moves_at_the_same_moment_make_no_cycle(client, database):
    """A under B while B goes under A: the second move waits for the first, then sees it and is refused."""
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    a, b = add_category(client, u, bid, "A"), add_category(client, u, bid, "B")
    result = {}

    def move_a_under_b():
        result["r"] = client.patch(f"/v1/books/{bid}/categories/{a['id']}", headers=auth(u),
                                   json={"version": 1, "parent_id": b["id"]})

    with database.connect() as other:                 # the other move, between its check and its commit
        other.exec_driver_sql("begin")
        other.execute(text("select pg_advisory_xact_lock(hashtextextended('categories ' || cast(:b as text), 0))"),
                      {"b": bid})
        other.execute(text("update categories set parent_id = :a where id = :b"), {"a": a["id"], "b": b["id"]})
        mover = threading.Thread(target=move_a_under_b)
        mover.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "r" not in result and not other.execute(text(
                "select count(*) from pg_locks where locktype = 'advisory' and not granted")).scalar():
            time.sleep(0.05)
        other.exec_driver_sql("commit")
        mover.join(10)
    assert (result["r"].status_code, result["r"].json()) == (422, {"detail": "invalid"})
    with database.connect() as owner:
        assert owner.execute(text("select parent_id from categories where id = :a"), {"a": a["id"]}).scalar() is None


def test_budgets(client):
    from datetime import date as d
    today = d.today()
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    base = f"/v1/books/{bid}/budgets"
    food = add_category(client, u, bid, "Food")
    lunch = add_category(client, u, bid, "Lunch", parent=food["id"])
    salary = add_category(client, u, bid, "Salary", kind="income")
    monthly = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": food["id"], "period": "monthly",
                                                       "amount": 3_000_000, "starts_on": today.replace(day=1).isoformat()})
    assert monthly.status_code == 201, monthly.text
    b = monthly.json()
    assert (b["amount"], b["progress"]["spent"], b["progress"]["period_start"]) == (3_000_000, 0, today.replace(day=1).isoformat())
    daily = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": food["id"], "period": "daily",
                                                     "amount": 200_000})
    assert daily.status_code == 201
    dup = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": food["id"], "period": "monthly", "amount": 1})
    assert (dup.status_code, dup.json()) == (409, {"detail": "budget_exists"})
    income = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": salary["id"], "period": "monthly", "amount": 1})
    assert income.json() == {"detail": "budget_expense_only"}
    assert client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": food["id"], "period": "yearly",
                                                    "amount": 0}).json() == {"detail": "invalid"}

    for amount in (120_000, 30_000):                      # spent on Lunch counts toward Food
        client.post(f"/v1/books/{bid}/transactions", headers=auth(u), json={
            "id": str(uuid.uuid4()), "type": "expense", "occurred_on": today.isoformat(), "category_id": lunch["id"],
            "entries": [{"account_id": accts["Cash"], "amount": -amount}]})
    got = {x["period"]: x for x in client.get(base, headers=auth(u)).json()}
    assert (got["monthly"]["progress"]["spent"], got["monthly"]["progress"]["remaining"], got["monthly"]["progress"]["percent_used"]) == \
        (150_000, 2_850_000, 5.0)
    assert got["daily"]["progress"]["percent_used"] == 75.0

    raised = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 1, "amount": 5_000_000}).json()
    assert (raised["amount"], raised["version"]) == (5_000_000, 2)
    assert client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 1, "amount": 1}).json() == {"detail": "conflict"}
    ended = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 2, "ends_on": "2000-01-01"})
    assert ended.json() == {"detail": "invalid"}          # ends before it starts

    dash = client.get(f"/v1/books/{bid}/dashboard", headers=auth(u)).json()
    assert [(x["category"], x["period"], x["spent"]) for x in dash["budgets"]] == [("Food", "daily", 150_000), ("Food", "monthly", 150_000)]
    assert client.delete(f"{base}/{daily.json()['id']}?version=1", headers=auth(u)).status_code == 204
    assert len(client.get(base, headers=auth(u)).json()) == 1


def test_a_budget_for_all_spending(client):
    """R-BUD-3: a budget with no category counts every expense and refund in the book, with or without a category,
    except the categories left out (with their sub-categories); one per period; archiving a category doesn't hide it."""
    import io
    import zipfile
    from datetime import date as d
    today = d.today()
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    base = f"/v1/books/{bid}/budgets"
    food = add_category(client, u, bid, "Food")
    lunch = add_category(client, u, bid, "Lunch", parent=food["id"])
    rent = add_category(client, u, bid, "Rent")
    salary = add_category(client, u, bid, "Salary", kind="income")
    r = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": None, "period": "monthly",
                                                 "amount": 15_000_000, "starts_on": today.replace(day=1).isoformat()})
    assert r.status_code == 201, r.text
    b = r.json()
    assert (b["category_id"], b["excluded_category_ids"], b["progress"]["spent"]) == (None, [], 0)
    dup = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "period": "monthly", "amount": 1})
    assert (dup.status_code, dup.json()) == (409, {"detail": "budget_exists"})
    assert client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "period": "weekly", "amount": 1}).status_code == 201

    def spend(type_, amount, category=None):
        client.post(f"/v1/books/{bid}/transactions", headers=auth(u), json={
            "id": str(uuid.uuid4()), "type": type_, "occurred_on": today.isoformat(), "category_id": category,
            "entries": [{"account_id": accts["Cash"], "amount": amount}]})

    spend("expense", -120_000, lunch["id"])
    spend("expense", -5_000_000, rent["id"])
    spend("expense", -30_000)
    spend("refund", 20_000, lunch["id"])
    spend("income", 9_000_000, salary["id"])
    client.post(f"/v1/books/{bid}/transactions", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "transfer", "occurred_on": today.isoformat(),
        "entries": [{"account_id": accts["Bank"], "amount": -500_000}, {"account_id": accts["Cash"], "amount": 500_000}]})

    def progress():
        return next(x for x in client.get(base, headers=auth(u)).json() if x["id"] == b["id"])

    dash = client.get(f"/v1/books/{bid}/dashboard", headers=auth(u)).json()
    assert progress()["progress"]["spent"] == 5_130_000 == dash["spent_this_month"]
    assert (dash["budgets"][0]["category_id"], dash["budgets"][0]["category"], dash["budgets"][0]["excluded_category_ids"]) == (None, None, [])

    left_out = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 1, "excluded_category_ids": [rent["id"]]}).json()
    assert (left_out["excluded_category_ids"], left_out["progress"]["spent"], left_out["version"]) == ([rent["id"]], 130_000, 2)
    parent = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 2, "excluded_category_ids": [food["id"]]}).json()
    assert parent["progress"]["spent"] == 5_030_000               # Lunch goes with Food

    for wrong in ([salary["id"]], [str(uuid.uuid4())]):          # an income category; one that isn't in this book
        r = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 3, "excluded_category_ids": wrong})
        assert (r.status_code, r.json()) == (422, {"detail": "invalid"}), wrong
    on_food = client.post(base, headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": food["id"], "period": "monthly",
                                                       "amount": 1, "excluded_category_ids": [rent["id"]]})
    assert (on_food.status_code, on_food.json()) == (422, {"detail": "invalid"})

    spare = add_category(client, u, bid, "Spare")
    twice = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 3, "excluded_category_ids": [food["id"], spare["id"], spare["id"]]}).json()
    assert twice["excluded_category_ids"] == [food["id"], spare["id"]]
    client.delete(f"/v1/books/{bid}/categories/{spare['id']}?version=1", headers=auth(u))   # unused: deleted, not archived
    after = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 5, "amount": 16_000_000})
    assert after.status_code == 200, after.text
    assert after.json()["excluded_category_ids"] == [food["id"]]
    too_many = client.patch(f"{base}/{b['id']}", headers=auth(u), json={"version": 6, "excluded_category_ids": [str(uuid.uuid4())] * 201})
    assert too_many.status_code == 422

    cat = next(c for c in client.get(f"/v1/books/{bid}/categories", headers=auth(u)).json() if c["id"] == food["id"])
    client.patch(f"/v1/books/{bid}/categories/{food['id']}", headers=auth(u), json={"version": cat["version"], "archived": True})
    assert progress()["progress"]["spent"] == 5_030_000

    rows = zipfile.ZipFile(io.BytesIO(client.get("/v1/me/export", headers=auth(u)).content)).read("budgets.csv")
    rows = rows.decode("utf-8-sig").splitlines()
    assert rows[0] == "Book,Category,Left out,Period,Amount,Currency,Starts,Ends"
    assert any(row.startswith("B,All spending,Food,monthly,16000000,VND,") for row in rows), rows

    viewer_name = f"v_{uuid.uuid4().hex[:8]}"
    viewer = signed_up(client, viewer_name)
    client.post(f"/v1/books/{bid}/members", headers=auth(u), json={"username": viewer_name, "role": "viewer"})
    client.post(f"/v1/me/book-invites/{bid}/accept", headers=auth(viewer))
    assert client.post(base, headers=auth(viewer), json={"id": str(uuid.uuid4()), "period": "daily", "amount": 1}).status_code == 403
    assert client.get(base, headers=auth(signed_up(client))).json() == {"detail": "not_found"}


def test_a_transaction_counted_in_the_next_month(client, database):
    """R-TXN-12: an expense, refund or income can count in the month after its date: the Overview's months and
    monthly, quarterly and yearly budgets count it there, daily and weekly budgets by its date; it keeps its date,
    its balance and its rate; only the first day of the next month is taken; history, restore and export keep it."""
    import csv
    import io
    import zipfile
    from datetime import UTC, datetime, timedelta
    today = datetime.now(UTC).date()
    first = today.replace(day=1)
    next_first = (first + timedelta(days=32)).replace(day=1)
    last_of_before = first - timedelta(days=1)
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    base = f"/v1/books/{bid}"
    budgets = {}
    for period in ("daily", "weekly", "monthly", "quarterly", "yearly"):
        r = client.post(f"{base}/budgets", headers=auth(u), json={"id": str(uuid.uuid4()), "category_id": None, "period": period,
                                                                  "amount": 100_000_000, "starts_on": "2020-01-01"})
        assert r.status_code == 201, r.text
        budgets[period] = r.json()["id"]
    cash_before = next(a for a in client.get(f"{base}/accounts", headers=auth(u)).json() if a["id"] == accts["Cash"])["balance"]

    def txn(type_, day, amount, **more):
        return client.post(f"{base}/transactions", headers=auth(u), json={
            "id": str(uuid.uuid4()), "type": type_, "occurred_on": day.isoformat(),
            "entries": [{"account_id": accts["Cash"], "amount": amount}], **more})

    late = txn("expense", last_of_before, -300_000, counted_on=first.isoformat())
    assert late.status_code == 201 and late.json()["counted_on"] == first.isoformat(), late.text
    late = late.json()
    early = txn("expense", today, -50_000, counted_on=next_first.isoformat())
    assert early.status_code == 201, early.text
    assert txn("income", last_of_before, 9_000_000, counted_on=first.isoformat()).status_code == 201
    assert txn("refund", today, 10_000, counted_on=next_first.isoformat()).status_code == 201

    dash = client.get(f"{base}/dashboard", headers=auth(u)).json()
    assert (dash["spent_this_month"], dash["spent_last_month"], dash["income_this_month"]) == (300_000, 0, 9_000_000)
    spent = {p: next(b for b in client.get(f"{base}/budgets", headers=auth(u)).json() if b["id"] == i)["progress"]["spent"]
             for p, i in budgets.items()}
    week_start = today - timedelta(days=today.weekday())
    assert spent["daily"] == 40_000
    assert spent["weekly"] == 40_000 + (300_000 if last_of_before >= week_start else 0)
    assert spent["monthly"] == 300_000
    same_quarter = (next_first.year, (next_first.month - 1) // 3) == (today.year, (today.month - 1) // 3)
    assert spent["quarterly"] == 300_000 + (40_000 if same_quarter else 0)
    assert spent["yearly"] == 300_000 + (40_000 if next_first.year == today.year else 0)
    cash = next(a for a in client.get(f"{base}/accounts", headers=auth(u)).json() if a["id"] == accts["Cash"])["balance"]
    assert cash == cash_before - 300_000 - 50_000 + 9_000_000 + 10_000

    def put(**change):
        body = {"type": "expense", "occurred_on": last_of_before.isoformat(),
                "entries": [{"account_id": accts["Cash"], "amount": -300_000}],
                "version": client.get(f"{base}/transactions/{late['id']}", headers=auth(u)).json()["version"], **change}
        return client.put(f"{base}/transactions/{late['id']}", headers=auth(u), json=body)

    assert put().json()["counted_on"] is None
    assert client.get(f"{base}/dashboard", headers=auth(u)).json()["spent_this_month"] == 0
    assert put(counted_on=first.isoformat()).json()["counted_on"] == first.isoformat()
    history = client.get(f"{base}/transactions/{late['id']}/history", headers=auth(u)).json()
    assert [h.get("counted_on") for h in history] == [first.isoformat(), None, first.isoformat()]

    for bad in (put(counted_on=(first + timedelta(days=1)).isoformat()), put(counted_on=next_first.isoformat()),
                put(counted_on=last_of_before.replace(day=1).isoformat()),
                client.post(f"{base}/transactions", headers=auth(u), json={
                    "id": str(uuid.uuid4()), "type": "transfer", "occurred_on": last_of_before.isoformat(),
                    "counted_on": first.isoformat(), "entries": [{"account_id": accts["Bank"], "amount": -1},
                                                                 {"account_id": accts["Cash"], "amount": 1}]})):
        assert (bad.status_code, bad.json()) == (422, {"detail": "invalid"}), bad.text

    version = client.get(f"{base}/transactions/{late['id']}", headers=auth(u)).json()["version"]
    assert client.delete(f"{base}/transactions/{late['id']}?version={version}", headers=auth(u)).status_code == 204
    assert client.post(f"{base}/transactions/{late['id']}/restore", headers=auth(u)).status_code == 200
    assert client.get(f"{base}/transactions/{late['id']}", headers=auth(u)).json()["counted_on"] == first.isoformat()

    z = zipfile.ZipFile(io.BytesIO(client.get("/v1/me/export", headers=auth(u)).content))
    rows = list(csv.DictReader(io.StringIO(z.read("transactions.csv").decode("utf-8-sig"))))
    assert sorted((r["Date"], r["Counts in month"]) for r in rows if r["Account"] == "Cash" and r["Counts in month"]) == sorted([
        (last_of_before.isoformat(), first.isoformat()[:7]), (last_of_before.isoformat(), first.isoformat()[:7]),
        (today.isoformat(), next_first.isoformat()[:7]), (today.isoformat(), next_first.isoformat()[:7])])
    edits = list(csv.DictReader(io.StringIO(z.read("edit_history.csv").decode("utf-8-sig"))))
    assert first.isoformat()[:7] in [r["Counts in month"] for r in edits]

    sgd = str(uuid.uuid4())
    client.post("/v1/books", headers=auth(u), json={"id": sgd, "name": "S", "base_currency": "SGD", "timezone": "UTC",
                                                    "starter_categories": False})
    usd = client.post(f"/v1/books/{sgd}/accounts", headers=auth(u), json={
        "id": str(uuid.uuid4()), "name": "US", "kind": "checking", "currency": "USD", "opening_balance": 0,
        "opened_on": "2020-01-01"}).json()["id"]
    with database.begin() as c:
        c.execute(text("insert into fx_rates (quote, as_of, rate, source) values ('SGD', :a, 1.30, 't'), ('SGD', :b, 1.40, 't')"
                       " on conflict (quote, as_of) do update set rate = excluded.rate"), {"a": last_of_before, "b": first})
    t = client.post(f"/v1/books/{sgd}/transactions", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "occurred_on": last_of_before.isoformat(), "counted_on": first.isoformat(),
        "entries": [{"account_id": usd, "amount": -10_000}]}).json()
    with database.connect() as c:
        row = c.execute(text("select month, base_amount from book_txn_amounts where transaction_id = :t"), {"t": t["id"]}).one()
    assert (row.month, row.base_amount) == (first, -13_000)
