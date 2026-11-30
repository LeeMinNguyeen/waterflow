"""Recurring items in the database: the schedule, the job's function and the rules around them. The API is tested in
test_api_recurring.py."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from test_schema import balance, new_account, new_book, new_category, new_user, q, run, session, share

from conftest import _url

pytestmark = pytest.mark.usefixtures("database")


def dates(start, every, unit, end, frm, to):
    return [r[0] for r in q(uuid.uuid4(), "select * from recurring_dates(:s, :e, :u, :end, :f, :t)",
                            s=start, e=every, u=unit, end=end, f=frm, t=to)]


def test_recurring_dates():
    """R-REC-1: each date counts from the start, so a day that a month lacks falls on its last day without drifting;
    29 February falls on 28 February; every n days, weeks, months or years; the end date and the window cut it."""
    d = date
    assert dates(d(2026, 1, 31), 1, "month", None, d(2026, 1, 1), d(2026, 6, 30)) == [
        d(2026, 1, 31), d(2026, 2, 28), d(2026, 3, 31), d(2026, 4, 30), d(2026, 5, 31), d(2026, 6, 30)]
    assert dates(d(2024, 2, 29), 1, "year", None, d(2024, 1, 1), d(2028, 12, 31)) == [
        d(2024, 2, 29), d(2025, 2, 28), d(2026, 2, 28), d(2027, 2, 28), d(2028, 2, 29)]
    assert dates(d(2026, 11, 2), 2, "week", None, d(2026, 11, 10), d(2026, 12, 31)) == [
        d(2026, 11, 16), d(2026, 11, 30), d(2026, 12, 14), d(2026, 12, 28)]
    assert dates(d(2026, 1, 15), 3, "month", d(2026, 10, 1), d(2026, 1, 1), d(2027, 12, 31)) == [
        d(2026, 1, 15), d(2026, 4, 15), d(2026, 7, 15)]
    assert dates(d(2026, 11, 28), 1, "day", None, d(2026, 11, 30), d(2026, 12, 2)) == [
        d(2026, 11, 30), d(2026, 12, 1), d(2026, 12, 2)]
    assert dates(d(2026, 12, 1), 1, "month", None, d(2026, 1, 1), d(2026, 11, 30)) == []
    assert dates(d(2026, 1, 5), 1, "month", d(2026, 3, 1), d(2026, 4, 1), d(2026, 12, 31)) == []


def utc_today():
    return q(uuid.uuid4(), "select (now() at time zone 'UTC')::date")[0][0]


def new_item(user, book, account, amount, mode="auto", unit="day", every=1, starts_on=None, **more):
    rid = uuid.uuid4()
    cols = {"id": rid, "book_id": book, "type": more.pop("type", "expense"), "account_id": account, "amount": amount,
            "mode": mode, "every": every, "unit": unit, "starts_on": starts_on or utc_today(), **more}
    run(user, f"insert into recurring ({', '.join(cols)}) values ({', '.join(':' + c for c in cols)})", **cols)
    return rid


def job():
    runner = create_engine(_url("t_recur"))
    with runner.begin() as c:
        n = c.execute(text("select add_due_recurring()")).scalar()
    runner.dispose()
    return n


def occurrences(user, item):
    return q(user, "select t.occurred_on, t.type::text, t.category_id, t.payee, t.counted_on, t.created_by,"
                   " array_agg(e.amount order by e.amount) from transactions t join entries e on e.transaction_id = t.id"
                   " where t.recurring_id = :r and t.due_on = t.occurred_on group by t.id order by t.occurred_on", r=item)


def test_recurring_items_belong_to_their_book():
    """R-REC-2: members read a book's recurring items, owners and editors change them, others see nothing; the
    category's kind and a transfer's two accounts in one currency are checked, and an item's accounts keep their
    currency and its category its kind."""
    u, viewer, stranger = new_user("rec_owner"), new_user("rec_viewer"), new_user("rec_stranger")
    b = new_book(u)
    share(u, b, viewer, "viewer")
    cash, bank, euro = new_account(u, b, "Cash"), new_account(u, b, "Bank"), new_account(u, b, "Euro", currency="EUR")
    rent = new_category(u, b, "Rent")
    move = new_category(u, b, "Move", kind="transfer")
    rid = new_item(u, b, cash, 500_000, unit="month", category_id=rent, payee="Landlord")
    assert q(viewer, "select payee, created_by from recurring where id = :r", r=rid) == [("Landlord", u)]
    assert q(stranger, "select count(*) from recurring")[0][0] == 0
    run(viewer, "update recurring set amount = 1 where id = :r", r=rid)
    assert q(u, "select amount from recurring where id = :r", r=rid)[0][0] == 500_000
    with pytest.raises(DBAPIError, match="row-level security"):
        new_item(viewer, b, cash, 1)
    with pytest.raises(DBAPIError, match="category_kind"):
        new_item(u, b, cash, 1, category_id=move)
    with pytest.raises(DBAPIError, match="transfer_currency"):
        new_item(u, b, cash, 1, type="transfer", to_account_id=euro)
    with pytest.raises(DBAPIError, match="check"):
        new_item(u, b, cash, 1, type="transfer")
    with pytest.raises(DBAPIError, match="check"):
        new_item(u, b, cash, 1, count_next_month=True, type="transfer", to_account_id=bank, category_id=move)
    with pytest.raises(DBAPIError):
        run(u, "update recurring set created_by = :v where id = :r", v=viewer, r=rid)
    other = new_book(stranger)
    theirs = new_account(stranger, other, "Theirs")
    with pytest.raises(DBAPIError):
        new_item(u, b, theirs, 1)
    run(u, "update recurring set amount = 600000 where id = :r", r=rid)
    assert q(u, "select amount, version from recurring where id = :r", r=rid)[0] == (600_000, 2)
    with pytest.raises(DBAPIError, match="currency_locked"):
        run(u, "update accounts set currency = 'EUR' where id = :a", a=cash)
    with pytest.raises(DBAPIError, match="category_kind"):
        run(u, "update categories set kind = 'transfer' where id = :c", c=rent)


def test_the_job_adds_what_is_due(database):
    """R-REC-3: the job adds every due occurrence of each automatic item up to today in the book's timezone, once,
    catching up after days off; it never adds a reminder's, a skipped day or a deleted occurrence again; an archived
    account or a creator who left pauses the item; one item that fails doesn't stop the others; the end date holds,
    and nothing is marked added before the start; its login can do nothing else."""
    u, editor = new_user("rec_job"), new_user("rec_job_editor")
    b = new_book(u)
    share(u, b, editor, "editor")
    today = utc_today()
    cash, bank = new_account(u, b, "Cash"), new_account(u, b, "Bank")
    food, salary = new_category(u, b, "Food"), new_category(u, b, "Salary", kind="income")
    move = new_category(u, b, "Move", kind="transfer")
    daily = new_item(u, b, cash, 50_000, starts_on=today - timedelta(days=40), category_id=food, payee="Lunch")
    pay = new_item(editor, b, bank, 9_000_000, type="income", unit="month", starts_on=today - timedelta(days=1),
                   category_id=salary, count_next_month=True)
    save = new_item(u, b, cash, 100_000, type="transfer", to_account_id=bank, unit="week",
                    starts_on=today - timedelta(days=14), category_id=move)
    remind = new_item(u, b, cash, 700_000, mode="remind", unit="month", starts_on=today - timedelta(days=3))
    later = new_item(u, b, cash, 1, starts_on=today + timedelta(days=5))
    ended = new_item(u, b, cash, 1, starts_on=today - timedelta(days=10), ends_on=today - timedelta(days=5))
    run(u, "insert into recurring_skips (recurring_id, book_id, due_on) values (:r, :b, :d)",
        r=daily, b=b, d=today - timedelta(days=40))

    job()
    lunches = occurrences(u, daily)
    assert len(lunches) == 40 and lunches[0][0] == today - timedelta(days=39) and lunches[-1][0] == today
    assert lunches[0][1:4] == ("expense", food, "Lunch") and lunches[0][5] == u and lunches[0][6] == [-50_000]
    first = today - timedelta(days=1)
    next_month = (first.replace(day=1) + timedelta(days=32)).replace(day=1)
    assert occurrences(u, pay) == [(first, "income", salary, None, next_month, editor, [9_000_000])]
    assert [o[6] for o in occurrences(u, save)] == [[-100_000, 100_000]] * 3
    assert occurrences(u, remind) == [] and occurrences(u, later) == []
    assert len(occurrences(u, ended)) == 6
    with database.connect() as c:
        assert c.execute(text("select count(*) from recurring_added where recurring_id = :r"), {"r": later}).scalar() == 0
    assert balance(u, bank) == 9_000_000 + 300_000

    job()
    assert len(occurrences(u, daily)) == 40
    gone = q(u, "select id, version from transactions where recurring_id = :r and occurred_on = :d", r=daily, d=today)[0]
    run(u, "delete from transactions where id = :t", t=gone[0])
    job()
    assert len(occurrences(u, daily)) == 39

    run(u, "update accounts set archived_at = now() where id = :a", a=bank)
    share_left = new_item(editor, b, cash, 1, starts_on=today)
    run(u, "update book_members set role = 'viewer' where book_id = :b and user_id = :e", b=b, e=editor)
    broken_category = new_category(u, b, "Soon a transfer")
    broken = new_item(u, b, cash, 1, starts_on=today, category_id=broken_category)
    fine = new_item(u, b, cash, 2, starts_on=today)
    with database.connect() as c:        # what the triggers refuse, to see an item fail
        c.execute(text("set session_replication_role = replica"))
        c.execute(text("update categories set kind = 'transfer' where id = :c"), {"c": broken_category})
        c.execute(text("reset session_replication_role"))
    job()
    reasons = dict(q(u, "select id, paused_reason from recurring where paused_at is not null"))
    assert reasons == {pay: "archived", save: "archived", share_left: "creator_left", broken: "failed"}
    assert len(occurrences(u, fine)) == 1 and occurrences(u, broken) == []

    runner = create_engine(_url("t_recur"))
    with runner.connect() as c:
        for sql in ("select * from transactions", "select * from recurring", "select add_due_recurring_for(:r)",
                    "select purge_deleted_accounts()"):
            with pytest.raises(DBAPIError, match="permission denied"):
                c.execute(text(sql), {"r": fine})
            c.rollback()
    runner.dispose()


def test_an_item_made_in_the_past_is_filled_at_once():
    """R-REC-3: an owner or editor can add an automatic item's due occurrences at once (the API does it when an item
    starts in the past), as themselves, at most a year back; a viewer or another user can't, and a reminder gets
    none."""
    u, viewer, editor = new_user("rec_now"), new_user("rec_now_viewer"), new_user("rec_now_editor")
    b = new_book(u, tz="Asia/Ho_Chi_Minh")
    share(u, b, viewer, "viewer")
    share(u, b, editor, "editor")
    cash = new_account(u, b, "Cash")
    today = q(u, "select (now() at time zone 'Asia/Ho_Chi_Minh')::date")[0][0]
    rid = new_item(u, b, cash, 1_000, unit="week", starts_on=today - timedelta(days=21))
    remind = new_item(u, b, cash, 1_000, mode="remind", starts_on=today - timedelta(days=3))
    with pytest.raises(DBAPIError, match="not_found"):
        run(viewer, "select add_due_recurring_for(:r)", r=rid)
    assert q(u, "select add_due_recurring_for(:r)", r=rid)[0][0] == 4
    assert q(u, "select add_due_recurring_for(:r)", r=rid)[0][0] == 0
    assert q(u, "select add_due_recurring_for(:r)", r=remind)[0][0] == 0
    assert [o[0] for o in occurrences(u, rid)] == [today - timedelta(days=21 - 7 * i) for i in range(4)]
    long_ago = new_item(u, b, cash, 1, starts_on=today - timedelta(days=400))
    assert q(editor, "select add_due_recurring_for(:r)", r=long_ago)[0][0] == 367
    assert {o[5] for o in occurrences(u, long_ago)} == {editor}


def test_resumed_items_start_from_today():
    """R-REC-3: an item resumed, or switched from a reminder to automatic, adds today on, not the days it missed."""
    u = new_user("rec_resume")
    b = new_book(u)
    cash = new_account(u, b, "Cash")
    today = utc_today()
    paused = new_item(u, b, cash, 1, starts_on=today - timedelta(days=10))
    run(u, "update recurring set paused_at = now() where id = :r", r=paused)
    switched = new_item(u, b, cash, 1, mode="remind", starts_on=today - timedelta(days=10))
    job()
    assert occurrences(u, paused) == [] and occurrences(u, switched) == []
    run(u, "update recurring set paused_at = null where id = :r", r=paused)
    run(u, "update recurring set mode = 'auto' where id = :r", r=switched)
    job()
    assert [o[0] for o in occurrences(u, paused)] == [today] == [o[0] for o in occurrences(u, switched)]


def test_occurrences_and_restore():
    """R-REC-4: each occurrence is recorded once per day; a deleted one comes back with its item and day, unless that
    day was recorded again meanwhile; deleting the item leaves its transactions as they were."""
    u = new_user("rec_restore")
    b = new_book(u)
    cash = new_account(u, b, "Cash")
    today = utc_today()
    rid = new_item(u, b, cash, 1_000, unit="month", starts_on=today)
    job()
    tid, version = q(u, "select id, version from transactions where recurring_id = :r", r=rid)[0]

    def record_again():
        again = uuid.uuid4()
        with session(u) as s:
            s.execute(text("insert into transactions (id, book_id, type, occurred_on, recurring_id, due_on)"
                           " values (:i, :b, 'expense', :d, :r, :d)"), {"i": again, "b": b, "d": today, "r": rid})
            s.execute(text("insert into entries (book_id, transaction_id, account_id, amount) values (:b, :i, :a, -1000)"),
                      {"b": b, "i": again, "a": cash})
        return again

    with pytest.raises(DBAPIError, match="unique"):
        record_again()
    run(u, "delete from transactions where id = :t", t=tid)
    run(u, "select restore_transaction(:b, :t)", b=b, t=tid)
    assert q(u, "select recurring_id, due_on from transactions where id = :t", t=tid) == [(rid, today)]
    run(u, "delete from transactions where id = :t", t=tid)
    again = record_again()
    with pytest.raises(DBAPIError, match="recurring_paid"):
        run(u, "select restore_transaction(:b, :t)", b=b, t=tid)
    run(u, "delete from recurring where id = :r", r=rid)
    assert q(u, "select recurring_id, due_on, version from transactions where id = :t", t=again) == [(rid, today, 1)]
