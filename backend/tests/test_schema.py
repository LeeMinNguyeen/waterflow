"""Run:  TEST_ADMIN_URL=postgresql+psycopg://postgres@localhost/postgres pytest -q tests/"""
import os
import sys
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from conftest import _url

pytestmark = pytest.mark.usefixtures("database")


def session(user_id):
    from app.core import db
    return db.user_session(user_id)


def q(user_id, sql, **params):
    with session(user_id) as s:
        return s.execute(text(sql), params).all()


def run(user_id, sql, **params):
    with session(user_id) as s:
        s.execute(text(sql), params)


def refused(user_id, sql, **params) -> str:
    with pytest.raises(DBAPIError) as e:
        run(user_id, sql, **params)
    return type(e.value.orig).__name__


def new_user(name):
    uid = uuid.uuid4()
    run(uid, "insert into users (id, username) values (:i, :n)", i=uid, n=name)
    return uid


def new_book(owner, currency="USD", **kw):
    bid = uuid.uuid4()
    run(owner, "insert into books (id, created_by, name, base_currency, timezone) values (:i, :o, :n, :c, :tz)",
        i=bid, o=owner, n=kw.get("name", f"book-{bid.hex[:6]}"), c=currency, tz=kw.get("tz", "UTC"))
    return bid


def new_account(user, book, name, kind="checking", currency=None, contact=None):
    aid = uuid.uuid4()
    run(user, "insert into accounts (id, book_id, name, kind, currency, contact_id)"
              " values (:i, :b, :n, :k, coalesce(:c, (select base_currency from books where id = :b)), :ct)",
        i=aid, b=book, n=name, k=kind, c=currency, ct=contact)
    return aid


def new_category(user, book, name, kind="expense", parent=None):
    cid = uuid.uuid4()
    run(user, "insert into categories (id, book_id, name, kind, parent_id) values (:i, :b, :n, :k, :p)",
        i=cid, b=book, n=name, k=kind, p=parent)
    return cid


def add(user, book, type, day, entries, category=None, payee=None):
    from app.domain.transactions import Entry, TxnIn, create_transaction
    tid = uuid.uuid4()
    with session(user) as s:
        create_transaction(s, TxnIn(tid, book, type, day, [Entry(a, n) for a, n in entries], category, payee))
    return tid


def share(owner, book, member, role):
    run(owner, "insert into book_members (book_id, user_id, role, invited_by)"
               " values (:b, find_user_by_username(:u), :r, :o)",
        b=book, u=q(member, "select username from users where id = :i", i=member)[0][0], r=role, o=owner)
    run(member, "select accept_invite(:b)", b=book)


def balance(user, account):
    rows = q(user, "select balance from account_balances where account_id = :a", a=account)
    return rows[0][0] if rows else None


def test_balances_and_ledger_rules():
    u = new_user("ledger_user")
    b = new_book(u)
    chk, visa = new_account(u, b, "Checking"), new_account(u, b, "Visa", "credit_card")
    add(u, b, "opening_balance", date(2026, 10, 1), [(chk, 100000)])
    add(u, b, "expense", date(2026, 10, 2), [(visa, -4500)])
    add(u, b, "transfer", date(2026, 10, 3), [(chk, -4500), (visa, 4500)])
    assert (balance(u, chk), balance(u, visa)) == (95500, 0)
    fix = add(u, b, "adjustment", date(2026, 10, 4), [(chk, -500)])          # reconcile to the bank statement
    run(u, "update transactions set note = 'bank fee' where id = :t", t=fix)
    assert balance(u, chk) == 95000
    assert q(u, "select note from transactions where id = :t", t=fix) == [("bank fee",)]

    with pytest.raises(DBAPIError, match="must sum to 0"):
        add(u, b, "transfer", date(2026, 10, 4), [(chk, -100), (visa, 90)])
    with pytest.raises(DBAPIError, match="must be negative"):
        add(u, b, "expense", date(2026, 10, 4), [(chk, 100)])
    with pytest.raises(DBAPIError, match="needs exactly 1 entry"):
        run(u, "insert into transactions (book_id, type, occurred_on) values (:b, 'income', '2026-10-04')", b=b)


def test_books_are_isolated():
    u = new_user("iso_user")
    b1, b2 = new_book(u), new_book(u)
    a1, a2 = new_account(u, b1, "A"), new_account(u, b2, "B")
    with pytest.raises(DBAPIError, match="foreign key"):
        add(u, b1, "transfer", date(2026, 10, 4), [(a1, -100), (a2, 100)])


def test_account_currency_defaults_and_locks():
    u = new_user("ccy_user")
    b = new_book(u, "VND")
    cash = uuid.uuid4()
    run(u, "insert into accounts (id, book_id, name, kind) values (:i, :b, 'Cash', 'cash')", i=cash, b=b)
    card = new_account(u, b, "US card", "credit_card", "USD")
    assert q(u, "select currency from accounts where id = :i", i=cash)[0][0] == "VND"
    run(u, "update accounts set currency = 'EUR' where id = :i", i=card)        # unused: allowed
    add(u, b, "opening_balance", date(2026, 10, 1), [(cash, 500000)])
    with pytest.raises(DBAPIError, match="currency can't change"):
        run(u, "update accounts set currency = 'USD' where id = :i", i=cash)
    assert refused(u, "insert into books (created_by, name) values (:u, 'no currency')", u=u) == "NotNullViolation"


def test_full_currency_list():
    u = new_user("ccy_list_user")
    ccy = dict((c, (m, n)) for c, m, n in q(u, "select code, minor_unit, name from currencies"))
    assert len(ccy) == 155
    assert {c: ccy[c][0] for c in ("VND", "USD", "JPY", "KWD", "BHD", "ISK", "CLP", "THB")} == \
        {"VND": 0, "USD": 2, "JPY": 0, "KWD": 3, "BHD": 3, "ISK": 0, "CLP": 0, "THB": 2}
    assert ccy["VND"] == (0, "Dong")                                              # baseline row kept as it was
    assert not {"XAU", "XDR", "XXX", "USN", "CLF"} & ccy.keys()                     # metals, funds, test codes left out
    b = new_book(u, "THB")
    assert q(u, "select currency from accounts where id = :i", i=new_account(u, b, "Baht cash", "cash"))[0][0] == "THB"
    assert refused(u, "insert into currencies values ('ZZZ', 2, 'Made up')") == "InsufficientPrivilege"
    assert refused(u, "update currencies set minor_unit = 2 where code = 'VND'") == "InsufficientPrivilege"
    from app.jobs import fx_update
    fx = create_engine(_url("t_fx"))
    assert fx_update.store_rates(fx, date(2026, 10, 7), {"THB": Decimal("36.1"), "BTC": Decimal("0.00001")}, "t") == 1
    fx.dispose()


def test_usernames_are_unique_and_lowercase():
    new_user("minh")
    with pytest.raises(DBAPIError, match="unique"):
        new_user("minh")
    with pytest.raises(DBAPIError, match="check"):
        new_user("Minh")                     # app lowercases before saving
    with pytest.raises(DBAPIError, match="check"):
        new_user("a")                        # too short


def test_sharing_roles():
    owner, editor, viewer, stranger = (new_user(n) for n in ("own_1", "edit_1", "view_1", "strange_1"))
    b = new_book(owner)
    chk = new_account(owner, b, "Joint checking")
    add(owner, b, "opening_balance", date(2026, 10, 1), [(chk, 100000)])

    # Invite is pending until accepted: nothing visible yet, but the invite is.
    run(owner, "insert into book_members (book_id, user_id, role, invited_by) values (:b, find_user_by_username('edit_1'), 'editor', :o)", b=b, o=owner)
    assert q(editor, "select count(*) from accounts")[0][0] == 0
    assert q(editor, "select book_name, invited_by_username from my_pending_invites()")[0][1] == "own_1"
    run(editor, "select accept_invite(:b)", b=b)
    assert balance(editor, chk) == 100000

    share(owner, b, viewer, "viewer")

    # Editor writes; viewer reads only; stranger sees nothing.
    add(editor, b, "expense", date(2026, 10, 2), [(chk, -2500)], payee="Groceries")
    assert balance(viewer, chk) == 97500
    with pytest.raises(DBAPIError, match="row-level security"):
        add(viewer, b, "expense", date(2026, 10, 2), [(chk, -100)])
    assert q(stranger, "select count(*) from transactions")[0][0] == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        add(stranger, b, "expense", date(2026, 10, 2), [(chk, -100)])

    # Only owners manage members and the book.
    assert refused(editor, "insert into book_members (book_id, user_id, role) values (:b, :s, 'viewer')", b=b, s=stranger) == "InsufficientPrivilege"
    run(viewer, "update book_members set role = 'owner' where book_id = :b and user_id = :v", b=b, v=viewer)
    assert q(owner, "select role from book_members where book_id = :b and user_id = :v", b=b, v=viewer)[0][0] == "viewer"
    run(editor, "delete from books where id = :b", b=b)                       # matches 0 rows
    # An owner can only invite; nobody becomes a member without accepting.
    run(owner, "insert into book_members (book_id, user_id, role, invited_by) values (:b, :s, 'viewer', :o)",
        b=b, s=stranger, o=owner)
    assert refused(owner, "update book_members set accepted_at = now() where book_id = :b and user_id = :s",
                   b=b, s=stranger) == "InsufficientPrivilege"
    assert refused(owner, "update book_members set user_id = :s where book_id = :b and user_id = :v",
                   b=b, s=stranger, v=viewer) == "InsufficientPrivilege"
    run(owner, "delete from book_members where book_id = :b and user_id = :s", b=b, s=stranger)
    assert refused(owner, "insert into book_members (book_id, user_id, role, invited_by) values (:b, :s, 'viewer', :e)",
                   b=b, s=stranger, e=editor) == "InsufficientPrivilege"                # can't name someone else as inviter
    assert refused(owner, "update books set created_by = :s where id = :b", b=b, s=stranger) == "InsufficientPrivilege"
    assert refused(editor, "update transactions set created_by = :o where book_id = :b", b=b, o=owner) == "InsufficientPrivilege"
    assert refused(editor, "insert into transactions (book_id, type, occurred_on, created_by) values (:b, 'income', '2026-10-04', :o)",
                   b=b, o=owner) == "InsufficientPrivilege"
    assert q(owner, "select count(*) from books where id = :b", b=b)[0][0] == 1

    # Who added what, by username; nobody else's sign-in details or admin flag.
    assert q(viewer, "select u.username from transactions t join users u on u.id = t.created_by"
                     " where t.payee = 'Groceries'")[0][0] == "edit_1"
    assert refused(viewer, "select is_admin from users") == "InsufficientPrivilege"
    assert q(viewer, "select count(*) from local_credentials where user_id <> :v", v=viewer)[0][0] == 0
    assert {r[0] for r in q(viewer, "select username from book_member_list where book_id = :b", b=b)} == {"own_1", "edit_1", "view_1"}

    # Removing a member cuts access immediately.
    run(owner, "delete from book_members where book_id = :b and user_id = :v", b=b, v=viewer)
    assert balance(viewer, chk) is None

    # The last owner can't leave; after handing over, they can.
    with pytest.raises(DBAPIError, match="at least one owner"):
        run(owner, "delete from book_members where book_id = :b and user_id = :o", b=b, o=owner)
    run(owner, "update book_members set role = 'owner' where book_id = :b and user_id = :e", b=b, e=editor)
    run(owner, "delete from book_members where book_id = :b and user_id = :o", b=b, o=owner)
    assert balance(owner, chk) is None and balance(editor, chk) == 97500
    # The book now counts against the owner who stayed, and the creator sees nothing of it.
    assert q(editor, "select created_by from books where id = :b", b=b)[0][0] == editor
    assert q(owner, "select count(*) from books where id = :b", b=b)[0][0] == 0
    rows, named = q(owner, "select count(*), count(book_name) from my_activity()")[0]
    assert rows > 0 and named == 0                                             # their activity stays, the book's name doesn't


def test_audit_log_is_owner_only(database):
    owner, editor = new_user("own_2"), new_user("edit_2")
    b = new_book(owner)
    share(owner, b, editor, "editor")
    new_account(editor, b, "Cash", "cash")
    assert q(owner, "select count(*) from audit_log where book_id = :b and table_name = 'accounts'", b=b)[0][0] == 1
    assert q(editor, "select count(*) from audit_log")[0][0] == 0
    assert refused(owner, "delete from audit_log") == "InsufficientPrivilege"
    # Deleting the book deletes its audit rows too.
    run(owner, "delete from books where id = :b", b=b)
    with database.connect() as c:
        assert c.execute(text("select count(*) from audit_log where book_id = :b"), {"b": b}).scalar() == 0


def test_edit_history_and_conflicts():
    from app.domain.transactions import Conflict, Entry, TxnIn, create_transaction, delete_transaction, update_transaction
    owner, editor = new_user("own_3"), new_user("edit_3")
    b = new_book(owner)
    share(owner, b, editor, "editor")
    chk, visa = new_account(owner, b, "Checking"), new_account(owner, b, "Visa", "credit_card")
    tid = uuid.uuid4()
    t = TxnIn(tid, b, "expense", date(2026, 10, 7), [Entry(chk, -1000)], payee="Cafe")
    with session(owner) as s:
        assert create_transaction(s, t) is True
    with session(owner) as s:                       # retry with the same id: no duplicate
        assert create_transaction(s, t) is False
    assert q(owner, "select count(*) from entries where transaction_id = :t", t=tid)[0][0] == 1

    # Two members edit version 1 at the same moment: one wins, one gets 409.
    results, gate = {}, threading.Event()

    def first():
        with session(owner) as s:
            results["owner"] = update_transaction(s, TxnIn(tid, b, "expense", date(2026, 10, 7), [Entry(chk, -1250)], payee="Cafe Luna"), 1)
            gate.set()
            time.sleep(0.5)

    def second():
        gate.wait()
        try:
            with session(editor) as s:
                results["editor"] = update_transaction(s, TxnIn(tid, b, "transfer", date(2026, 10, 7), [Entry(chk, -1), Entry(visa, 1)]), 1)
        except Conflict:
            results["editor"] = "409"

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert results == {"owner": 2, "editor": "409"}

    with session(editor) as s:
        assert update_transaction(s, TxnIn(tid, b, "transfer", date(2026, 10, 7), [Entry(chk, -1250), Entry(visa, 1250)]), 2) == 3
    assert q(owner, "select modified_at > created_at, modified_by from transactions where id = :t", t=tid)[0] == \
        (True, editor)
    with session(editor) as s, pytest.raises(Conflict):
        delete_transaction(s, b, tid, 1)
    with session(owner) as s:
        delete_transaction(s, b, tid, 3)

    hist = q(editor, "select h.version, h.action, u.username, h.snapshot->'entries' from transaction_history h"
                     " left join users u on u.id = h.changed_by where transaction_id = :t order by h.id", t=tid)
    assert [(v, a, who) for v, a, who, _ in hist] == [
        (1, "created", "own_3"), (2, "edited", "own_3"), (3, "edited", "edit_3"), (3, "deleted", "own_3")]
    assert [e["amount"] for e in hist[2][3]] == [-1250, 1250]
    assert refused(owner, "delete from transaction_history") == "InsufficientPrivilege"


def test_pooled_connection_does_not_leak_user():
    from app.core import db
    u = new_user("pool_user")
    new_book(u)
    q(u, "select 1")
    with db.engine.connect() as c:
        assert c.execute(text("select count(*) from books")).scalar() == 0


def test_parallel_adds_all_count():
    u = new_user("par_user")
    b = new_book(u)
    chk = new_account(u, b, "Checking")
    threads = [threading.Thread(target=add, args=(u, b, "expense", date(2026, 10, 7), [(chk, -100)])) for _ in range(10)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert balance(u, chk) == -1000


def test_exchange_rates():
    u = new_user("fx_user")
    auto, custom = new_book(u), new_book(u)
    run(u, "update books set auto_fx = false where id = :b", b=custom)
    eur, jpy = new_account(u, auto, "EUR acct", currency="EUR"), new_account(u, auto, "JPY cash", "cash", "JPY")
    add(u, auto, "opening_balance", date(2026, 10, 1), [(eur, 9000)])
    add(u, auto, "opening_balance", date(2026, 10, 1), [(jpy, 15000)])
    conv = dict(q(u, "select name, converted_balance from book_balances_converted where book_id = :b", b=auto))
    assert conv == {"EUR acct": 10000, "JPY cash": 10000}
    assert q(u, "select book_rate(:b, 'USD', 'EUR', '2026-09-15')", b=auto)[0][0] == Decimal("0.8")   # September's rate

    vnd = new_account(u, custom, "VND cash", "cash", "VND")
    add(u, custom, "opening_balance", date(2026, 10, 1), [(vnd, 2400000)])
    assert q(u, "select net_worth, missing_rates from book_net_worth where book_id = :b", b=custom)[0] == (0, 1)
    run(u, "insert into book_fx_rates (book_id, from_currency, to_currency, rate, effective_from)"
           " values (:b, 'USD', 'VND', 24000, '2026-10-01')", b=custom)
    assert q(u, "select net_worth, missing_rates from book_net_worth where book_id = :b", b=custom)[0] == (10000, 0)

    assert refused(u, "insert into fx_rates (quote, as_of, rate, source) values ('EUR', '2026-10-07', 2, 'x')") == "InsufficientPrivilege"

    # Changing a book's currency converts its budgets at today's rate; refused without a rate.
    travel = new_category(u, auto, "Travel")
    run(u, "insert into budgets (book_id, category_id, period, amount) values (:b, :c, 'monthly', 15000)", b=auto, c=travel)
    expected = q(u, "select convert_minor(:b, 15000, 'USD', 'EUR', current_date)", b=auto)[0][0]
    run(u, "update books set base_currency = 'EUR' where id = :b", b=auto)
    assert q(u, "select amount from budgets where book_id = :b", b=auto)[0][0] == expected != 15000
    trip = new_category(u, custom, "Travel")
    run(u, "insert into budgets (book_id, category_id, period, amount) values (:b, :c, 'monthly', 1000)", b=custom, c=trip)
    with pytest.raises(DBAPIError, match="no_rate"):
        run(u, "update books set base_currency = 'JPY' where id = :b", b=custom)


def test_fx_updater_job():
    from app.jobs import fx_update
    fx = create_engine(_url("t_fx"))
    assert fx_update.store_rates(fx, date(2026, 10, 6), {"EUR": Decimal("0.91"), "XYZ": Decimal("1")}, "ecb") == 1
    assert fx_update.store_rates(fx, date(2026, 10, 6), {"EUR": Decimal("0.92")}, "ecb") == 1
    with fx.connect() as c:
        assert c.execute(text("select rate from fx_rates where quote = 'EUR' and as_of = '2026-10-06'")).scalar() == Decimal("0.92")
        with pytest.raises(DBAPIError):
            c.execute(text("select * from accounts"))
    fx.dispose()


def test_lending_and_borrowing():
    u, other = new_user("lend_user"), new_user("lend_other")
    b = new_book(u)
    tom, mom = uuid.uuid4(), uuid.uuid4()
    run(u, "insert into contacts (id, book_id, name) values (:t, :b, 'Tom'), (:m, :b, 'Mom')", t=tom, m=mom, b=b)
    chk = new_account(u, b, "Checking")
    lent, loan = new_account(u, b, "Lent to Tom", "lent", contact=tom), new_account(u, b, "Borrowed from Mom", "loan", contact=mom)
    add(u, b, "opening_balance", date(2026, 10, 1), [(chk, 100000)])
    add(u, b, "transfer", date(2026, 10, 2), [(chk, -20000), (lent, 20000)])
    add(u, b, "transfer", date(2026, 10, 3), [(lent, -5000), (chk, 5000)])
    add(u, b, "transfer", date(2026, 10, 4), [(loan, -50000), (chk, 50000)])
    add(u, b, "transfer", date(2026, 10, 5), [(chk, -10000), (loan, 10000)])
    people = {n: (o, y) for n, o, y in q(u, "select name, owed_to_you, you_owe from contact_balances where book_id = :b", b=b)}
    assert people == {"Tom": (15000, 0), "Mom": (0, 40000)}
    assert q(u, "select net_worth from book_net_worth where book_id = :b", b=b)[0][0] == 100000
    with pytest.raises(DBAPIError, match="check"):
        run(u, "update accounts set contact_id = :t where id = :c", t=tom, c=chk)
    assert q(other, "select count(*) from contacts")[0][0] == 0


def test_people_are_accounts():
    """R-LEND-2: every person has their own account, with the person's id, in the book's currency: positive means they
    owe you, negative that you owe them. Lending, repaying, borrowing and "paid for me" are ordinary transactions on
    it, and it follows the person's name and archiving. It stays a person's account, and doesn't take an account's
    name."""
    u = new_user("person_user")
    b = new_book(u, "VND")
    minh, lan = uuid.uuid4(), uuid.uuid4()
    run(u, "insert into contacts (id, book_id, name) values (:m, :b, 'Minh'), (:l, :b, 'Lan')", m=minh, l=lan, b=b)
    assert q(u, "select id, kind::text, currency, name, contact_id from accounts where book_id = :b order by name", b=b) == [
        (lan, "person", "VND", "Lan", lan), (minh, "person", "VND", "Minh", minh)]
    cash = new_account(u, b, "Cash", "cash")
    food = new_category(u, b, "Food")
    add(u, b, "opening_balance", date(2026, 10, 1), [(cash, 1_000_000)])
    add(u, b, "transfer", date(2026, 10, 2), [(cash, -500_000), (minh, 500_000)])         # lend Minh 500k
    add(u, b, "transfer", date(2026, 10, 3), [(minh, -200_000), (cash, 200_000)])         # he pays back 200k
    add(u, b, "expense", date(2026, 10, 4), [(minh, -450_000)], food)                     # he paid for dinner
    add(u, b, "transfer", date(2026, 10, 5), [(lan, -300_000), (cash, 300_000)])          # borrow 300k from Lan
    people = {n: (o, y) for n, o, y in q(u, "select name, owed_to_you, you_owe from contact_balances where book_id = :b", b=b)}
    assert people == {"Minh": (0, 150_000), "Lan": (0, 300_000)}
    assert q(u, "select net_worth from book_net_worth where book_id = :b", b=b)[0][0] == 1_000_000 - 450_000

    run(u, "update contacts set name = 'Minh Anh', archived_at = now() where id = :m", m=minh)
    assert q(u, "select name, archived_at is not null from accounts where id = :m", m=minh) == [("Minh Anh", True)]
    new_account(u, b, "Lan", "savings")                                                    # an account may share a person's name
    for sql, i in (("update accounts set kind = 'lent' where id = :i", lan), ("update accounts set kind = 'person' where id = :i", cash)):
        with pytest.raises(DBAPIError, match="person_account"):
            run(u, sql, i=i)
    stray = uuid.uuid4()
    run(u, "insert into contacts (id, book_id, name) values (:s, :b, 'Stray')", s=stray, b=b)
    assert refused(u, "insert into accounts (id, book_id, name, kind, currency, contact_id)"
                      " values (:i, :b, 'Stray 2', 'person', 'VND', :s)", i=uuid.uuid4(), b=b, s=stray) == "CheckViolation"


def test_dashboard_and_budgets():
    from app.domain.dashboard import dashboard
    u, stranger = new_user("dash_user"), new_user("dash_stranger")
    b = new_book(u)
    chk, eur = new_account(u, b, "Checking"), new_account(u, b, "Euro card", "credit_card", "EUR")
    tom = uuid.uuid4()
    run(u, "insert into contacts (id, book_id, name) values (:t, :b, 'Tom')", t=tom, b=b)
    lent = new_account(u, b, "Lent to Tom", "lent", contact=tom)
    food, rent = new_category(u, b, "Food"), new_category(u, b, "Rent")
    groc = new_category(u, b, "Groceries", parent=food)
    salary = new_category(u, b, "Salary", "income")
    add(u, b, "opening_balance", date(2026, 8, 1), [(chk, 500000)])
    add(u, b, "income", date(2026, 10, 1), [(chk, 300000)], salary)
    add(u, b, "expense", date(2026, 10, 2), [(chk, -100000)], rent)
    add(u, b, "expense", date(2026, 10, 3), [(eur, -9000)], groc)          # €90 at 0.9 -> $100
    add(u, b, "refund", date(2026, 10, 4), [(eur, 900)], groc)             # €9 -> $10 back
    add(u, b, "expense", date(2026, 10, 5), [(chk, -2500)], food)
    add(u, b, "transfer", date(2026, 10, 6), [(chk, -20000), (lent, 20000)])

    with session(u) as s:
        d = dashboard(s, b, today=date(2026, 10, 7))
    assert d["spent_this_month"] == 111500 and d["income_this_month"] == 300000
    assert [(c["category"], c["spent"]) for c in d["top_categories_this_month"]] == [("Rent", 100000), ("Groceries", 9000), ("Food", 2500)]
    card = next(a for a in d["accounts"] if a["name"] == "Euro card")
    assert card["balance"] == -8100                                   # €81 still owed
    assert d["net_worth"] == 677500 + card["converted_balance"] + 20000   # checking + card at today's rate + lent to Tom
    assert [{k: v for k, v in p.items() if k != "contact_id"} for p in d["people"]] == \
        [{"name": "Tom", "currency": "USD", "owed_to_you": 20000, "you_owe": 0}]
    with session(stranger) as s:
        assert not any(v for k, v in dashboard(s, b, today=date(2026, 10, 7)).items())

    # Budgets: parent includes children; periods follow the book's timezone.
    run(u, "insert into budgets (book_id, category_id, period, amount, starts_on) values"
           " (:b, :f, 'monthly', 15000, '2026-01-01'), (:b, :r, 'monthly', 100000, '2026-01-01')", b=b, f=food, r=rent)
    with pytest.raises(DBAPIError, match="expense categories"):
        run(u, "insert into budgets (book_id, category_id, period, amount) values (:b, :s, 'monthly', 1)", b=b, s=salary)
    run(u, "update books set timezone = 'Pacific/Kiritimati' where id = :b", b=b)   # UTC+14
    start = q(u, "select period_start from budget_progress where book_id = :b and category = 'Food'", b=b)[0][0]
    assert start == q(u, "select date_trunc('month', (now() at time zone 'Pacific/Kiritimati'))::date")[0][0]


def test_budget_periods():
    """R-BUD-1: a budget per category and period; a parent's budget covers its sub-categories."""
    u = new_user("bud_user")
    b = new_book(u)
    chk = new_account(u, b, "Checking")
    food = new_category(u, b, "Food")
    groc = new_category(u, b, "Groceries", parent=food)
    today = q(u, "select (now() at time zone timezone)::date from books where id = :b", b=b)[0][0]   # the book's today
    add(u, b, "expense", today, [(chk, -1000)], groc)
    add(u, b, "expense", date(today.year - 1, 12, 1), [(chk, -7000)], food)            # in no current period
    periods = ["daily", "weekly", "monthly", "quarterly", "yearly"]
    for p in periods:
        run(u, "insert into budgets (book_id, category_id, period, amount, starts_on)"
               " values (:b, :c, cast(:p as budget_period), 5000, '2020-01-01')", b=b, c=food, p=p)
    rows = {p: (start, spent) for p, start, spent in
            q(u, "select period::text, period_start, spent from budget_progress where book_id = :b", b=b)}
    assert {p: spent for p, (_, spent) in rows.items()} == dict.fromkeys(periods, 1000)
    week = rows["weekly"][0]
    assert week.weekday() == 0 and week <= today < week + timedelta(days=7)            # weeks start on Monday
    assert (rows["daily"][0], rows["monthly"][0], rows["quarterly"][0], rows["yearly"][0]) == \
        (today, today.replace(day=1), date(today.year, (today.month - 1) // 3 * 3 + 1, 1), date(today.year, 1, 1))


def test_budgets_leave_out_whole_categories_and_keep_uncategorized_spending():
    u = new_user("bud_left_out")
    b = new_book(u)
    chk = new_account(u, b, "Checking")
    food, rent = new_category(u, b, "Food"), new_category(u, b, "Rent")
    groc = new_category(u, b, "Groceries", parent=food)
    today = q(u, "select (now() at time zone timezone)::date from books where id = :b", b=b)[0][0]
    add(u, b, "expense", today, [(chk, -1000)], groc)
    add(u, b, "expense", today, [(chk, -200)], food)
    add(u, b, "expense", today, [(chk, -30)], rent)
    add(u, b, "expense", today, [(chk, -4)])
    run(u, "insert into budgets (book_id, category_id, excluded_category_ids, period, amount, starts_on) values"
           " (:b, null, '{}', 'monthly', 5000, '2020-01-01'), (:b, null, array[cast(:f as uuid)], 'yearly', 5000, '2020-01-01'),"
           " (:b, :f, '{}', 'monthly', 5000, '2020-01-01')", b=b, f=food)
    assert {(c, p): spent for c, p, spent in
            q(u, "select category, period::text, spent from budget_progress where book_id = :b", b=b)} == \
        {(None, "monthly"): 1234, (None, "yearly"): 34, ("Food", "monthly"): 1200}


def test_amounts_convert_only_between_different_currencies():
    u = new_user("convert_user")
    b = new_book(u, currency="VND")
    run(u, "insert into book_fx_rates (book_id, from_currency, to_currency, rate, effective_from)"
           " values (:b, 'USD', 'VND', 25000, '2026-01-01')", b=b)
    convert = lambda amount, cur, day: q(  # noqa: E731
        u, "select convert_minor(:b, :a, cast(:c as char(3)), 'VND', :d)", b=b, a=amount, c=cur, d=day)[0][0]
    assert convert(-123, "VND", date(2020, 1, 1)) == -123
    assert convert(-250, "USD", date(2026, 2, 1)) == -62_500
    assert convert(None, "VND", date(2026, 2, 1)) is None


def test_only_accepted_members_with_an_open_account_read_a_book(database):
    """Every table's read policy, for each kind of person who must see nothing."""
    from app.jobs import account_deletion as ad
    owner, member, invited, removed, closing, outsider = (new_user(f"read_{n}") for n in (
        "owner", "member", "invited", "removed", "closing", "outsider"))
    b, other = new_book(owner), new_book(member)
    for who in (member, removed, closing):
        share(owner, b, who, "editor")
    run(owner, "insert into book_members (book_id, user_id, role, invited_by)"
               " values (:b, find_user_by_username('read_invited'), 'editor', :o)", b=b, o=owner)
    chk, food = new_account(owner, b, "Checking"), new_category(owner, b, "Food")
    add(owner, b, "expense", date(2026, 10, 2), [(chk, -700)], food)
    card, item = new_account(owner, b, "Card", "credit_card"), uuid.uuid4()
    run(owner, "update accounts set statement_day = 20, payment_due_day = 5 where id = :a", a=card)
    phone = add(owner, b, "expense", date(2026, 10, 3), [(card, -1200)], food)
    ids = {"b": b, "f": food, "a": chk, "t": phone, "i": item}
    for sql in (
        "insert into contacts (book_id, name) values (:b, 'Tom')",
        "insert into budgets (book_id, category_id, period, amount) values (:b, :f, 'monthly', 5000)",
        "insert into book_fx_rates (book_id, from_currency, to_currency, rate, effective_from)"
        " values (:b, 'EUR', 'USD', 1.1, '2026-01-01')",
        "insert into installment_plans (id, book_id, transaction_id, months, converted_on, first_statement)"
        " values (:t, :b, :t, 3, '2026-10-03', '2026-10-20')",
        "insert into recurring (id, book_id, type, account_id, amount, mode, every, unit, starts_on)"
        " values (:i, :b, 'expense', :a, 100, 'remind', 1, 'month', '2026-10-01')",
        "insert into recurring_skips (recurring_id, book_id, due_on) values (:i, :b, '2026-10-01')",
    ):
        run(owner, sql, **{k: v for k, v in ids.items() if f":{k}" in sql})
    run(owner, "delete from book_members where book_id = :b and user_id = :u", b=b, u=removed)
    with session(closing) as s:
        ad.request_deletion(s)

    with database.connect() as c:
        tables = [r[0] for r in c.execute(text(
            "select tablename from pg_policies where schemaname = 'public' and policyname = 'members_read'"
            "   and tablename in (select table_name from information_schema.columns where column_name = 'book_id')"
            "   and tablename <> 'book_members' order by 1"))]
    assert {"accounts", "book_fx_rates", "budgets", "categories", "contacts", "entries", "installment_plans", "recurring",
            "recurring_skips", "transaction_history", "transactions"} <= set(tables)

    def seen(user):
        rows = {t: q(user, f"select count(*) from {t} where book_id = :b", b=b)[0][0] for t in tables}
        return rows | {"books": q(user, "select count(*) from books where id = :b", b=b)[0][0],
                       "people": q(user, "select count(*) from book_people where book_id = :b", b=b)[0][0]}

    empty = dict.fromkeys([*tables, "books", "people"], 0)
    assert seen(owner) == seen(member)
    assert all(seen(member).values())
    for who in (invited, removed, closing, outsider):
        assert seen(who) == empty
    assert {r[0] for r in q(member, "select id from books")} == {b, other}


def test_a_read_checks_membership_once_not_for_every_row(database):
    u = new_user("once_user")
    b = new_book(u)
    with database.connect() as c:
        per_row = c.execute(text("select tablename from pg_policies where schemaname = 'public' and policyname = 'members_read'"
                                 " and qual like 'can_read_book%'")).scalars().all()
    assert per_row == []
    plan = "\n".join(r[0] for r in q(u, "explain select sum(amount) from entries where book_id = :b", b=b))
    assert "InitPlan" in plan and "my_book_role" not in plan


def test_account_deletion_restore_and_purge(database, tmp_path):
    from app.jobs import account_deletion as ad
    leaver, editor, viewer = new_user("leaver"), new_user("stayer_ed"), new_user("stayer_vw")
    solo = new_book(leaver, name="Leaver personal")
    shared = new_book(leaver, name="Household")
    share(leaver, shared, editor, "editor")
    share(leaver, shared, viewer, "viewer")
    mine = new_account(leaver, solo, "Private")
    joint = new_account(leaver, shared, "Joint")
    add(leaver, solo, "opening_balance", date(2026, 10, 1), [(mine, 5000)])
    t_shared = add(leaver, shared, "expense", date(2026, 10, 2), [(joint, -700)], payee="Market")

    # Close: the account sees nothing at once; the household keeps working.
    with session(leaver) as s:
        deletes_on = ad.request_deletion(s)
    assert 29 <= (deletes_on - datetime.now(UTC)).days <= 30                    # the 30-day restore window
    assert balance(leaver, mine) is None and balance(leaver, joint) is None
    assert q(leaver, "select count(*) from books")[0][0] == 0                     # not even the ones they created
    assert balance(editor, joint) == -700
    add(editor, shared, "expense", date(2026, 10, 3), [(joint, -300)])

    # Restore within 30 days: everything is back.
    with session(leaver) as s:
        assert ad.restore(s) is True
    assert balance(leaver, mine) == 5000
    with session(leaver) as s:
        ad.request_deletion(s)

    # The daily job won't run without somewhere outside the database to log ids,
    # and leaves accounts closed for less than 30 days alone.
    purger = create_engine(_url("t_purge"))
    log = tmp_path / "purged.jsonl"
    with pytest.raises(RuntimeError, match="PURGE_LOG"):
        ad.run_purge(purger)
    assert ad.run_purge(purger, str(log)) == []

    # 31 days later: purged, with their password, two-factor and sessions.
    with database.connect() as c:
        c.execute(text("update users set deletion_requested_at = now() - interval '31 days' where id = :u"), {"u": leaver})
        c.execute(text("insert into local_credentials (user_id, password_hash, totp_secret) values (:u, 'h', 's')"),
                  {"u": leaver})
        c.execute(text("insert into recovery_codes (user_id, code_sha256) values (:u, sha256('r'))"), {"u": leaver})
        c.execute(text("insert into sessions (token_sha256, user_id) values (sha256(:t), :u)"),
                  {"u": leaver, "t": leaver.bytes})
    assert ad.run_purge(purger, str(log)) == [leaver]
    assert ad.run_purge(purger, str(log)) == []
    assert [r["user_id"] for r in ad._read(str(log))] == [str(leaver)]

    with database.connect() as c:
        one = lambda sql, **p: c.execute(text(sql), p).scalar()
        assert one("select count(*) from books where id = :b", b=solo) == 0               # private book gone
        assert one("select count(*) from audit_log where book_id = :b", b=solo) == 0
        assert one("select count(*) from transaction_history where book_id = :b", b=solo) == 0
        assert one("select created_by from books where id = :b", b=shared) == editor     # household kept
        assert one("select role from book_members where book_id = :b and user_id = :e", b=shared, e=editor) == "owner"
        # Only a bare id is left, still linked to what they did in the household.
        assert c.execute(text("select username, display_name, deleted_at is not null from users where id = :u"),
                         {"u": leaver}).one() == (None, None, True)
        assert one("select created_by from transactions where id = :t", t=t_shared) == leaver
        assert one("select count(*) from book_members where user_id = :u", u=leaver) == 0
        # Nothing personal is left anywhere.
        for table in ("local_credentials", "recovery_codes", "sessions"):
            assert one(f"select count(*) from {table} where user_id = :u", u=leaver) == 0, table
        for table in ("users", "transaction_history", "audit_log", "books", "transactions"):
            assert one(f"select count(*) from {table} t where t::text like '%\"leaver\"%'") == 0, table
    assert balance(editor, joint) == -1000

    # The household sees each deleted account as its own "Deleted user".
    def people():
        return dict(q(editor, "select user_id, name from book_people where book_id = :b and deleted", b=shared))
    assert people() == {leaver: "Deleted user"}
    assert q(editor, "select count(*) from users where id = :u", u=leaver)[0][0] == 0   # not a row they can read

    # Someone new can take the username; they get a new id and aren't the deleted user.
    newcomer = new_user("leaver")
    assert newcomer != leaver
    share(editor, shared, newcomer, "editor")
    assert q(editor, "select name from book_people where book_id = :b and user_id = :u", b=shared, u=newcomer)[0][0] == "leaver"
    assert people() == {leaver: "Deleted user"}

    # A second deleted account in the same book stays distinct from the first.
    add(newcomer, shared, "expense", date(2026, 10, 4), [(joint, -50)])
    with session(newcomer) as s:
        ad.request_deletion(s)
    with database.connect() as c:
        c.execute(text("update users set deletion_requested_at = now() - interval '31 days' where id = :u"), {"u": newcomer})
    assert ad.run_purge(purger, str(log)) == [newcomer]
    assert people() == {leaver: "Deleted user 1", newcomer: "Deleted user 2"}

    # A backup from before the purge gets restored: the job deletes them again.
    with database.connect() as c:
        c.execute(text("update users set username = 'leaver_old', deleted_at = null where id = :u"), {"u": leaver})
    assert ad.repurge(purger, str(log)) == 1
    assert ad.repurge(purger, str(log)) == 0                    # already gone: nothing to do
    with database.connect() as c:
        assert c.execute(text("select username from users where id = :u"), {"u": leaver}).scalar() is None

    # The purge job can't do anything else.
    with purger.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("select * from users"))
    purger.dispose()


def test_temp_tables_cannot_shadow_real_ones(database):
    """R-SEC-4: a session's own temp table can't stand in for a real table inside the database's checks."""
    api = create_engine(_url("t_api"))
    sneaky, victim_owner = uuid.uuid4(), new_user("shadow_owner")
    victim_book = new_book(victim_owner)
    try:
        with database.connect() as owner:
            owner.execute(text("update instance_settings set signup = 'invite'"))
        with api.connect() as c:
            c.execute(text("create temp table instance_settings (signup text, setup_claimed_by uuid)"))
            c.execute(text("insert into pg_temp.instance_settings values ('open', :u)"), {"u": sneaky})
            c.execute(text("create temp table invites (used_by uuid)"))
            c.execute(text("insert into pg_temp.invites values (:u)"), {"u": sneaky})
            c.execute(text("create temp table book_members (book_id uuid, user_id uuid, role text, accepted_at timestamptz)"))
            c.execute(text("insert into pg_temp.book_members values (:b, :u, 'owner', now())"), {"b": victim_book, "u": sneaky})
            c.commit()
            # An account with a fake invite, open sign-up or setup claim: still refused, and never admin.
            with pytest.raises(DBAPIError, match="invite_required"):
                with c.begin():
                    c.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(sneaky)})
                    c.execute(text("insert into users (id, username) values (:u, 'shadow_x')"), {"u": sneaky})
            c.rollback()
            # A fake membership doesn't open someone else's book.
            with c.begin():
                c.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(sneaky)})
                assert c.execute(text("select my_book_role(:b)"), {"b": victim_book}).scalar() is None

            # Nor can a member fool the currency lock or the expense-only budget rule.
            cash = new_account(victim_owner, victim_book, "Cash", "cash")
            add(victim_owner, victim_book, "opening_balance", date(2026, 10, 1), [(cash, 100)])
            salary = new_category(victim_owner, victim_book, "Salary", "income")
            c.execute(text("create temp table entries (account_id uuid)"))
            c.execute(text("create temp table categories (id uuid, kind text)"))
            c.execute(text("insert into pg_temp.categories values (:c, 'expense')"), {"c": salary})
            c.commit()
            with pytest.raises(DBAPIError, match="currency can't change"):
                with c.begin():
                    c.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(victim_owner)})
                    c.execute(text("update public.accounts set currency = 'EUR' where id = :a"), {"a": cash})
            with pytest.raises(DBAPIError, match="expense categories"):
                with c.begin():
                    c.execute(text("select set_config('app.user_id', :u, true)"), {"u": str(victim_owner)})
                    c.execute(text("insert into public.budgets (book_id, category_id, period, amount)"
                                   " values (:b, :c, 'monthly', 100)"), {"b": victim_book, "c": salary})
    finally:
        api.dispose()
        with database.connect() as owner:
            owner.execute(text("update instance_settings set signup = 'open'"))


def test_archived_categories(database):
    """R-CAT-1: archived categories are hidden but keep their history; their budgets stop showing."""
    u = new_user("arch_user")
    b = new_book(u)
    chk = new_account(u, b, "Checking")
    old = new_category(u, b, "Old hobby")
    today = q(u, "select (now() at time zone timezone)::date from books where id = :b", b=b)[0][0]   # the book's today
    add(u, b, "expense", today, [(chk, -1500)], old)
    run(u, "insert into budgets (book_id, category_id, period, amount, starts_on)"
           " values (:b, :c, 'monthly', 10000, '2026-01-01')", b=b, c=old)
    assert q(u, "select count(*) from budget_progress where book_id = :b", b=b)[0][0] == 1
    run(u, "update categories set archived_at = now() where id = :c", c=old)
    assert q(u, "select count(*) from budget_progress where book_id = :b", b=b)[0][0] == 0
    # History keeps the category, and its spending still counts in reports.
    assert q(u, "select c.name from transactions t join categories c on c.id = t.category_id where t.book_id = :b",
             b=b) == [("Old hobby",)]
    assert q(u, "select category, spent from book_monthly_category_spend where book_id = :b", b=b) == [("Old hobby", 1500)]
    # Unarchive to use it again.
    run(u, "update categories set archived_at = null where id = :c", c=old)
    assert q(u, "select count(*) from budget_progress where book_id = :b", b=b)[0][0] == 1


def test_features_from_the_old_app(database):
    """R-ACC-4, R-CAT-2, R-CAT-3, R-CAT-4: kept from the old BudgetTracking app."""
    import csv
    import io
    import zipfile
    from app.domain.book_setup import add_starter_categories
    from app.domain.dashboard import dashboard
    from app.domain.export import build_export
    u, stranger = new_user("old_app_user"), new_user("old_app_stranger")
    run(u, "update users set language = 'vi' where id = :u", u=u)
    b = new_book(u)
    chk, held = new_account(u, b, "Checking"), new_account(u, b, "Mum's savings", "savings")
    add(u, b, "opening_balance", date(2026, 10, 1), [(chk, 10000)])
    add(u, b, "opening_balance", date(2026, 10, 1), [(held, 50000)])

    # R-ACC-4: an account can be left out of net worth; it still shows, flagged, and keeps its balance.
    run(u, "update accounts set in_net_worth = false where id = :a", a=held)
    with session(u) as s:
        d = dashboard(s, b, today=date(2026, 10, 7))
    assert d["net_worth"] == 10000 and d["net_worth_missing_rates"] == 0
    assert {(a["name"], a["balance"], a["in_net_worth"]) for a in d["accounts"]} == \
        {("Checking", 10000, True), ("Mum's savings", 50000, False)}
    run(u, "update accounts set in_net_worth = false where id = :a", a=chk)        # none counted: 0, not missing
    assert q(u, "select net_worth, missing_rates from book_net_worth where book_id = :b", b=b) == [(0, 0)]
    run(u, "update accounts set in_net_worth = true where id = :a", a=chk)

    # R-CAT-3: starter categories in the user's language, with sub-categories.
    with session(u) as s:
        assert add_starter_categories(s, b, "vi") == 18       # 4 parents, 14 sub-categories
    tree = dict(q(u, "select c.name, p.name from categories c left join categories p on p.id = c.parent_id"
                     " where c.book_id = :b", b=b))
    assert tree["Ăn uống/Đi chợ"] == "Thiết yếu" and tree["Lương"] == "Thu nhập" and tree["Thiết yếu"] is None
    assert q(u, "select count(*) from categories where book_id = :b and kind = 'income'", b=b)[0][0] == 5
    b_en = new_book(u)
    with session(u) as s:
        add_starter_categories(s, b_en)
    assert q(u, "select kind from categories where book_id = :b and name = 'Groceries'", b=b_en) == [("expense",)]
    assert q(u, "select kind from categories where book_id = :b and name = 'Savings'", b=b_en) == [("transfer",)]
    # Nobody can add them to a book they can't edit.
    with pytest.raises(DBAPIError):
        with session(stranger) as s:
            add_starter_categories(s, b)

    # R-CAT-2: a category colour is a lowercase #rrggbb or nothing.
    food = new_category(u, b, "Food")
    run(u, "update categories set color = '#ef4444' where id = :c", c=food)
    assert refused(u, "update categories set color = 'red' where id = :c", c=food) == "CheckViolation"

    # R-CAT-4: transfer categories label transfers only, and never count as spending or take a budget.
    saving = q(u, "select id from categories where book_id = :b and name = 'Tiết kiệm'", b=b)[0][0]
    groceries = q(u, "select id from categories where book_id = :b and name = 'Ăn uống/Đi chợ'", b=b)[0][0]
    t = add(u, b, "transfer", date(2026, 10, 2), [(chk, -3000), (held, 3000)], saving)
    with pytest.raises(DBAPIError, match="category_kind"):
        add(u, b, "transfer", date(2026, 10, 2), [(chk, -1), (held, 1)], groceries)
    with pytest.raises(DBAPIError, match="category_kind"):
        add(u, b, "expense", date(2026, 10, 2), [(chk, -1)], saving)
    assert refused(u, "update transactions set category_id = :c where id = :t", c=groceries, t=t) == "RaiseException"
    with session(u) as s:
        d = dashboard(s, b, today=date(2026, 10, 7))
    assert d["spent_this_month"] == 0 and d["top_categories_this_month"] == []
    with pytest.raises(DBAPIError, match="expense categories"):
        run(u, "insert into budgets (book_id, category_id, period, amount) values (:b, :c, 'monthly', 1)", b=b, c=saving)
    assert refused(u, "update categories set kind = 'expense' where id = :c", c=saving) == "RaiseException"
    with pytest.raises(DBAPIError, match="category_kind"):
        add(u, b, "opening_balance", date(2026, 10, 2), [(chk, 1)], saving)

    # All of it reaches the export.
    with session(u) as s:
        z = zipfile.ZipFile(io.BytesIO(build_export(s)))
    acc = {r["Tài khoản"]: r["Tính vào tài sản ròng"]
           for r in csv.DictReader(io.StringIO(z.read("accounts.csv").decode("utf-8-sig")))}
    assert acc == {"Checking": "Có", "Mum's savings": "Không"}
    cats = {r["Danh mục"]: r["Màu"] for r in csv.DictReader(io.StringIO(z.read("categories.csv").decode("utf-8-sig")))}
    assert cats["Food"] == "#ef4444"
    txns = list(csv.DictReader(io.StringIO(z.read("transactions.csv").decode("utf-8-sig"))))
    assert [r["Danh mục"] for r in txns if r["Loại"] == "chuyển khoản"] == ["Tiết kiệm"]


def test_csv_export():
    """R-EXP-1..2, R-LANG-1: users download all their data as readable CSV, in their language."""
    import csv
    import io
    import re
    import zipfile
    from app.domain.export import build_export
    u, partner = new_user("exp_user"), new_user("exp_partner")
    assert q(u, "select language from my_profile()")[0][0] == "en"
    run(partner, "update users set language = 'vi' where id = :u", u=partner)
    b = new_book(u, "VND", name="Gia dinh")
    share(u, b, partner, "editor")
    cash, card = new_account(u, b, "Tien mat", "cash"), new_account(u, b, "Visa", "credit_card", "USD")
    food = new_category(u, b, "An uong")
    add(u, b, "opening_balance", date(2026, 10, 1), [(cash, 5000000)])
    add(partner, b, "expense", date(2026, 10, 2), [(cash, -125000)], food, "Pho 24")
    add(u, b, "transfer", date(2026, 10, 3), [(cash, -2500000), (card, 10000)])

    with session(u) as s:
        z = zipfile.ZipFile(io.BytesIO(build_export(s)))
    names = set(z.namelist())
    assert names == {"README.txt", "profile.csv", "books.csv", "accounts.csv", "transactions.csv", "categories.csv",
                     "budgets.csv", "recurring.csv", "installments.csv", "people.csv", "assistant_chats.csv", "exchange_rates.csv", "edit_history.csv",
                     "my_activity.csv"}

    def read(name):
        return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig"))))

    assert read("profile.csv")[0]["Username"] == "exp_user"
    txns = read("transactions.csv")
    pho = next(t for t in txns if t["Payee"] == "Pho 24")
    assert (pho["Amount"], pho["Currency"], pho["Category"], pho["Added by"]) == ("-125000", "VND", "An uong", "exp_partner")
    transfer = next(t for t in txns if t["Type"] == "transfer")
    assert (transfer["Account"], transfer["To account"], transfer["Amount received"], transfer["Received currency"]) == \
        ("Tien mat", "Visa", "100.00", "USD")
    assert "exp_partner (editor)" in read("books.csv")[0]["Members"]
    history = {r["Payee"] or r["Type"]: r["Amounts"] for r in read("edit_history.csv")}
    assert history["Pho 24"] == "Tien mat: -125000 VND"
    assert history["transfer"] == "Tien mat: -2500000 VND / Visa: 100.00 USD"

    # The partner's export is in Vietnamese: labels and fixed values, not what people typed.
    with session(partner) as s:
        zv = zipfile.ZipFile(io.BytesIO(build_export(s)))
    assert zv.read("README.txt").decode().startswith("Dữ liệu của bạn")
    vt = list(csv.DictReader(io.StringIO(zv.read("transactions.csv").decode("utf-8-sig"))))
    vtransfer = next(t for t in vt if t["Loại"] == "chuyển khoản")
    assert (vtransfer["Tài khoản"], vtransfer["Số tiền nhận"]) == ("Tien mat", "100.00")
    assert "exp_partner (người chỉnh sửa)" in next(csv.DictReader(io.StringIO(zv.read("books.csv").decode("utf-8-sig"))))["Thành viên"]

    everything = "".join(z.read(n).decode("utf-8-sig") for n in names)
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", everything)   # no internal ids


def test_supabase_api_roles_have_no_access(database):
    """R-SEC-3: Supabase's anon/authenticated roles can't reach any table or function, now or added later."""
    with database.connect() as c:
        for role in ("anon", "authenticated"):
            for table in ("fx_rates", "currencies", "users", "transactions", "local_credentials", "sessions",
                          "invites", "instance_settings"):
                assert not c.execute(text("select has_table_privilege(:r, :t, 'select') or has_table_privilege(:r, :t, 'insert')"),
                                     {"r": role, "t": f"public.{table}"}).scalar(), (role, table)
            for fn in ("find_user_by_username(text)", "sign_in_lookup(text)", "claim_setup(bytea)",
                       "purge_deleted_accounts()"):
                assert not c.execute(text("select has_function_privilege(:r, :f, 'execute')"),
                                     {"r": role, "f": f"public.{fn}"}).scalar(), (role, fn)
        # Nor what later migrations add (created by the same role that ran these).
        c.exec_driver_sql("create function public.t_later() returns int language sql as 'select 1';"
                          " create table public.t_later_table (x int)")
        try:
            for role in ("anon", "authenticated", "public"):
                assert not c.execute(text("select has_function_privilege(:r, 'public.t_later()', 'execute')"),
                                     {"r": role}).scalar(), role
            for role in ("anon", "authenticated"):
                assert not c.execute(text("select has_table_privilege(:r, 'public.t_later_table', 'select')"),
                                     {"r": role}).scalar(), role
        finally:
            c.exec_driver_sql("drop function public.t_later(); drop table public.t_later_table")


def test_fx_sources_and_fallback(monkeypatch):
    """open.er-api.com first; currency-api (CC0) when it fails or announces its end; OXR with a key."""
    from app.jobs import fx_update
    open_ok = {"result": "success", "base_code": "USD", "time_last_update_unix": 1792454552, "time_eol_unix": 0,
               "rates": {"USD": 1, "VND": Decimal("25857.68")}}
    cc0 = {"date": "2026-10-19", "usd": {"vnd": Decimal("25899.67"), "eur": Decimal("0.89"), "btc": Decimal("0.00001")}}
    calls = []

    def serve(answers):
        def get(url):
            calls.append(url)
            answer = answers.get(url.split("/")[2])
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(fx_update, "_get", get)

    monkeypatch.delenv("OXR_APP_ID", raising=False)
    serve({"open.er-api.com": open_ok, "cdn.jsdelivr.net": cc0})
    assert fx_update.fetch_rates() == (date(2026, 10, 20), {"USD": 1, "VND": Decimal("25857.68")}, "open.er-api.com")

    serve({"open.er-api.com": {**open_ok, "time_eol_unix": 1800000000}, "cdn.jsdelivr.net": cc0})
    as_of, rates, source = fx_update.fetch_rates()
    assert (as_of, rates["VND"], rates["BTC"], source) == (date(2026, 10, 19), Decimal("25899.67"), Decimal("0.00001"), "currency-api")

    calls.clear()
    serve({"open.er-api.com": OSError("down"), "cdn.jsdelivr.net": OSError("down"), "latest.currency-api.pages.dev": cc0})
    assert fx_update.fetch_rates()[2] == "currency-api" and len(calls) == 3

    serve({})
    with pytest.raises(fx_update.NoRates, match="no source answered"):
        fx_update.fetch_rates()


def test_fx_failures_say_why_in_one_line(monkeypatch, capsys):
    """No traceback when no source answers: one last line saying why (Server admin shows it), naming a network
    that replaces HTTPS certificates when no source's is trusted."""
    import ssl
    import urllib.error

    from app.jobs import fx_update
    monkeypatch.delenv("OXR_APP_ID", raising=False)
    monkeypatch.setenv("FX_DATABASE_URL", "postgresql+psycopg://nobody@localhost:1/none")     # never reached
    untrusted = ssl.SSLCertVerificationError(1, "certificate verify failed")
    untrusted.verify_message = "unable to get local issuer certificate"

    def fail_with(*errors):
        it = iter(errors)
        monkeypatch.setattr(fx_update, "_get", lambda url: (_ for _ in ()).throw(next(it)))

    fail_with(*[urllib.error.URLError(untrusted)] * 3)
    assert fx_update.main() == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert out[0] == "open.er-api.com: certificate not trusted (unable to get local issuer certificate); trying currency-api"
    assert out[-1].startswith("rates failed: no source's HTTPS certificate was trusted") and "Troubleshooting" in out[-1]
    assert len(out[-1]) <= 300                                    # Server admin keeps 300 characters

    fail_with(urllib.error.URLError(untrusted), urllib.error.URLError(TimeoutError()), urllib.error.URLError("Name or service not known"))
    assert fx_update.main() == 1
    assert capsys.readouterr().out.strip().splitlines()[-1] == (
        "rates failed: no source answered: open.er-api.com: certificate not trusted (unable to get local issuer certificate);"
        " cdn.jsdelivr.net: no answer in time; latest.currency-api.pages.dev: Name or service not known")

    monkeypatch.setenv("OXR_APP_ID", "key")
    fail_with(urllib.error.URLError(untrusted))
    assert fx_update.main() == 1
    assert "no source's HTTPS certificate was trusted" in capsys.readouterr().out


def test_scheduler_runs_what_is_due_as_the_purge_login(database, monkeypatch):
    """The scheduler, logged in as purge_login, reads the schedule and records each run; the API can't
    record runs, and purge_login can't reach the jobs table itself; a job this code doesn't know is left alone."""
    from app.jobs.scheduler import run_due
    purger, api = create_engine(_url("t_purge")), create_engine(_url("t_api"))
    ran = []

    def fake_job(name):
        ran.append(name)
        return name != "backup", f"{name}: the last line"

    def history(**set_to):
        with database.connect() as c:
            if set_to:
                c.execute(text("update jobs set " + ", ".join(f"{k} = {v}" for k, v in set_to.items())))
            return {r.name: (r.last_result, r.last_detail) for r in c.execute(text("select * from jobs"))}

    now = datetime.now(UTC)
    minute = (now.hour * 60 + now.minute - 5) % 1440                       # five minutes ago, in UTC
    try:
        history(at_minute=minute, timezone="'UTC'", enabled="true", changed_at="null", last_started_at="null",
                last_finished_at="null", last_result="null", last_detail="null")
        assert run_due(purger, datetime.now(UTC), fake_job) == ["purge", "recurring", "backup", "rates"] == ran   # never ran
        assert history() == {"purge": ("done", "purge: the last line"), "recurring": ("done", "recurring: the last line"),
                             "backup": ("failed", "backup: the last line"), "rates": ("done", "rates: the last line")}
        assert run_due(purger, datetime.now(UTC), fake_job) == []          # started since today's time
        history(last_started_at="now() - interval '1 day'", enabled="name <> 'rates'")
        assert run_due(purger, datetime.now(UTC), fake_job) == ["purge", "recurring", "backup"]   # the next day; the rates are off
        history(last_started_at="now() - interval '1 day'", changed_at="now()", enabled="true", last_result="'done'")
        assert run_due(purger, datetime.now(UTC), fake_job) == []          # a schedule changed since: tomorrow
        history(last_started_at="now() - interval '61 minutes'", last_result="'failed'")
        assert run_due(purger, datetime.now(UTC), fake_job) == ["purge", "recurring", "backup", "rates"]   # failed an hour ago: again
        assert run_due(purger, datetime.now(UTC), fake_job) == []          # the fake backup failed again just now: in an hour
        from app.jobs import scheduler
        history(last_started_at="null", changed_at="null", last_result="null")
        monkeypatch.setattr(scheduler, "JOBS", {k: v for k, v in scheduler.JOBS.items() if k != "recurring"})
        assert run_due(purger, datetime.now(UTC), fake_job) == ["purge", "backup", "rates"]

        with api.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text("select job_finished('backup', true, 'faked')"))
        with purger.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text("select * from jobs"))
    finally:
        history(at_minute="null", timezone="null", enabled="true", changed_at="null", last_started_at="null",
                last_finished_at="null", last_result="null", last_detail="null")
        purger.dispose()
        api.dispose()


def test_each_job_gets_only_its_own_login(monkeypatch):
    """R-SEC-2: the rates job, which reads a third party's answer, and the purge never see the owner's login, which
    only the backup needs; no job sees another's."""
    from types import SimpleNamespace

    from app.jobs import scheduler
    env = {"PATH": "/bin", "BACKUP_DIR": "/backups", "PURGE_LOG": "/backups/purged_accounts.jsonl", "OXR_APP_ID": "key",
           "PURGE_DATABASE_URL": "purge", "FX_DATABASE_URL": "fx", "BACKUP_DATABASE_URL": "owner",
           "RECURRING_DATABASE_URL": "recurring"}
    secret = {"PURGE_DATABASE_URL", "FX_DATABASE_URL", "BACKUP_DATABASE_URL", "OXR_APP_ID", "RECURRING_DATABASE_URL"}
    jobs = ("purge", "recurring", "backup", "rates")
    assert {job: sorted(secret & scheduler.job_env(job, env).keys()) for job in jobs} == {
        "purge": ["PURGE_DATABASE_URL"], "recurring": ["RECURRING_DATABASE_URL"], "backup": ["BACKUP_DATABASE_URL"],
        "rates": ["FX_DATABASE_URL", "OXR_APP_ID"]}
    assert all(scheduler.job_env(job, env).keys() >= {"PATH", "BACKUP_DIR", "PURGE_LOG"} for job in jobs)

    for k, v in env.items():
        monkeypatch.setenv(k, v)
    given = {}
    monkeypatch.setattr(scheduler.subprocess, "run",
                        lambda cmd, **kw: (given.update(kw["env"]), SimpleNamespace(stdout="1 rate\n", returncode=0))[1])
    assert scheduler.run_job("rates") == (True, "1 rate")
    assert given["FX_DATABASE_URL"] == "fx" and not {"BACKUP_DATABASE_URL", "PURGE_DATABASE_URL"} & given.keys()


@pytest.mark.skipif(not sys.platform.startswith("linux") or os.geteuid() == 0, reason="Linux's /proc, read as another process of the same user")
def test_a_process_holding_the_owners_login_hides_its_environment():
    """The launcher, the scheduler and the backup hold the owner's login in their environment: once they've started,
    another process of the same user (the API) can't read it from /proc."""
    import subprocess
    backend = Path(__file__).parent.parent
    code = ("import sys, time\n"
            "from app.core.hardening import hide_environment\n"
            "print('before', flush=True); sys.stdin.readline()\n"
            "hide_environment(); print('after', flush=True); time.sleep(30)\n")
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=backend,
                         env={**os.environ, "BACKUP_DATABASE_URL": "postgresql://owner:secret@db/postgres"})
    try:
        assert p.stdout.readline().strip() == "before"
        assert b"owner:secret" in Path(f"/proc/{p.pid}/environ").read_bytes()
        p.stdin.write("\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "after"
        with pytest.raises(PermissionError):
            Path(f"/proc/{p.pid}/environ").read_bytes()
    finally:
        p.kill()
        p.wait()

    # The scheduler itself: by its first look at a database that isn't there, it's hidden.
    env = {**os.environ, "BACKUP_DATABASE_URL": "postgresql://owner:secret@db/postgres",
           "PURGE_DATABASE_URL": "postgresql+psycopg://purge@127.0.0.1:1/none?connect_timeout=2"}
    p = subprocess.Popen([sys.executable, "-m", "app.jobs.scheduler"], stdout=subprocess.PIPE, text=True, cwd=backend, env=env)
    try:
        assert p.stdout.readline().startswith("scheduler: ")
        with pytest.raises(PermissionError):
            Path(f"/proc/{p.pid}/environ").read_bytes()
    finally:
        p.kill()
        p.wait()


def test_a_job_asked_to_run_now_runs_once_even_if_off(database):
    from app.jobs.scheduler import run_due
    purger = create_engine(_url("t_purge"))
    ran = []

    def fake_job(name):
        ran.append(name)
        return True, "ok"
    try:
        with database.connect() as c:
            c.execute(text("update jobs set enabled = false, at_minute = null, timezone = null, changed_at = now(),"
                           " last_started_at = now() - interval '1 minute', last_finished_at = now() - interval '1 minute',"
                           " last_result = 'done', run_requested_at = null"))
            c.execute(text("update jobs set run_requested_at = now() where name = 'backup'"))
        assert run_due(purger, datetime.now(UTC), fake_job) == ["backup"]
        assert run_due(purger, datetime.now(UTC), fake_job) == []           # once
    finally:
        with database.connect() as c:
            c.execute(text("update jobs set enabled = true, changed_at = null, last_started_at = null, last_finished_at = null,"
                           " last_result = null, last_detail = null, run_requested_at = null"))
        purger.dispose()


def test_categories_never_loop(database):
    """A category can't be its own parent, and a cycle that slipped in ends the ancestors' walk instead of running
    forever (it serves budgets and the transaction filter)."""
    u = new_user("loop_owner")
    b = new_book(u)
    a = new_category(u, b, "A")
    assert refused(u, "update categories set parent_id = id where id = :c", c=a) == "CheckViolation"
    c = new_category(u, b, "C", parent=a)
    with database.connect() as owner:              # two moves at the same moment: A under C while C is under A
        owner.execute(text("update categories set parent_id = :c where id = :a"), {"c": c, "a": a})
    with session(u) as s:
        s.execute(text("set local statement_timeout = '5s'"))
        assert s.execute(text("select count(*) from category_ancestors where category_id = :a"), {"a": a}).scalar() == 2


def test_two_owners_removing_each_other_at_once_keep_one(database):
    """Each sees the other as an owner unless the second waits for the first: one of them must be refused."""
    from app.core import db
    one, two = new_user("race_one"), new_user("race_two")
    b = new_book(one)
    share(one, b, two, "owner")
    results, release = {}, threading.Event()

    def remove(me, other, first):
        try:
            with db.user_session(me) as s:
                s.execute(text("delete from book_members where book_id = :b and user_id = :u"), {"b": b, "u": other})
                if first:
                    release.wait(10)
            results[me] = "done"
        except DBAPIError as e:
            results[me] = "owner_required" if "owner_required" in str(e) else str(e)

    def advisory(granted):
        with database.connect() as watch:
            while not watch.execute(text("select count(*) from pg_locks where locktype = 'advisory' and granted = :g"),
                                    {"g": granted}).scalar():
                time.sleep(0.05)

    first = threading.Thread(target=remove, args=(one, two, True))
    first.start()
    advisory(True)                                    # the first holds the book's lock
    second = threading.Thread(target=remove, args=(two, one, False))
    second.start()
    advisory(False)                                   # the second waits for it
    release.set()
    first.join()
    second.join()
    assert sorted(results.values()) == ["done", "owner_required"]
    with database.connect() as owner:
        assert owner.execute(text("select count(*) from book_members where book_id = :b and role = 'owner'"), {"b": b}).scalar() == 1


def test_a_self_parented_category_moves_to_the_top_without_a_name_clash(database):
    """An API that let a category be its own parent may have left one beside a sibling of the same name."""
    from pathlib import Path
    u = new_user("self_parent")
    b = new_book(u)
    new_category(u, b, "Food")
    with database.connect() as owner:
        owner.execute(text("alter table categories drop constraint categories_not_own_parent"))
        owner.execute(text("insert into categories (id, book_id, name, kind, parent_id) values"
                           " ('11111111-2222-3333-4444-555555555555', :b, 'Food', 'expense', '11111111-2222-3333-4444-555555555555')"),
                      {"b": b})
        fix = Path(__file__).resolve().parents[1] / "migrations" / "20261101210000_review_fixes.sql"
        owner.execute(text(fix.read_text().replace("%", "%%")))
        assert sorted(owner.execute(text("select name from categories where book_id = :b"), {"b": b}).scalars()) == \
            ["Food", "Food (11111111)"]


def test_a_budgeted_category_stays_an_expense():
    u = new_user("budget_kind")
    b = new_book(u)
    food = new_category(u, b, "Food")
    run(u, "insert into budgets (book_id, category_id, period, amount) values (:b, :c, 'monthly', 1000)", b=b, c=food)
    with pytest.raises(DBAPIError, match="budget_expense_only"):
        run(u, "update categories set kind = 'income' where id = :c", c=food)


def test_a_plan_follows_its_purchase_to_a_later_date():
    """A purchase moved to a later date keeps a plan that can still change (Pay off early); the plan's own dates are
    still checked, with a coded error."""
    from app.domain.transactions import Entry, TxnIn, update_transaction
    u = new_user("plan_date")
    b = new_book(u, "VND")
    card = new_account(u, b, "Visa", "credit_card")
    run(u, "update accounts set statement_day = 20 where id = :a", a=card)
    t = add(u, b, "expense", date(2026, 10, 10), [(card, -6_000_000)])
    run(u, "insert into installment_plans (id, book_id, transaction_id, months, converted_on, first_statement)"
           " values (gen_random_uuid(), :b, :t, 6, '2026-10-10', '2026-10-20')", b=b, t=t)
    with session(u) as s:
        update_transaction(s, TxnIn(t, b, "expense", date(2026, 10, 12), [Entry(card, -6_000_000)]), 1)
    run(u, "update installment_plans set ended_on = '2026-10-15' where transaction_id = :t", t=t)
    with pytest.raises(DBAPIError, match="installment_invalid"):
        run(u, "update installment_plans set converted_on = '2026-10-01' where transaction_id = :t", t=t)


def test_a_job_that_never_finished_counts_as_failed(database):
    """A run killed midway (the container replaced at the jobs hour) isn't today's run: it's retried."""
    with database.connect() as owner:
        owner.execute(text("update jobs set last_started_at = now() - interval '2 hours',"
                           " last_finished_at = now() - interval '26 hours', last_result = 'done' where name = 'rates'"))
        assert owner.execute(text("select last_result from job_schedule() where name = 'rates'")).scalar() == "failed"
        owner.execute(text("update jobs set last_finished_at = now() where name = 'rates'"))
        assert owner.execute(text("select last_result from job_schedule() where name = 'rates'")).scalar() == "done"


def test_the_edit_history_is_indexed_by_book(database):
    with database.connect() as owner:
        assert owner.execute(text("select count(*) from pg_indexes where tablename = 'transaction_history'"
                                  " and indexdef like '%(book_id%'")).scalar() >= 1


def test_a_purged_owners_shared_book_goes_to_a_co_owner_who_can_still_restore(database):
    """Purging the last open owner hands the book to a co-owner whose account is closed but restorable, rather than
    deleting it: within their 30 days, everything is back as it was."""
    u, x = new_user("purge_u"), new_user("purge_x")
    b = new_book(u)
    share(u, b, x, "owner")
    with database.connect() as c:
        c.execute(text("update users set deletion_requested_at = now() - interval '10 days' where id = :x"), {"x": x})
        c.execute(text("update users set deletion_requested_at = now() - interval '31 days' where id = :u"), {"u": u})
        c.execute(text("select purge_account(:u)"), {"u": u})
        assert c.execute(text("select user_id, role from book_members where book_id = :b"), {"b": b}).all() == [(x, "owner")]


def test_a_book_handed_to_a_closing_member_goes_at_their_purge(database):
    """The handover chain ends: a closed editor (with a pending invitee) gets the book, and their own purge deletes it."""
    u, x, p = new_user("chain_u"), new_user("chain_x"), new_user("chain_p")
    b = new_book(u)
    share(u, b, x, "editor")
    run(u, "insert into book_members (book_id, user_id, role, invited_by) values (:b, :p, 'viewer', :u)", b=b, p=p, u=u)
    with database.connect() as c:
        c.execute(text("update users set deletion_requested_at = now() - interval '10 days' where id = :x"), {"x": x})
        c.execute(text("update users set deletion_requested_at = now() - interval '31 days' where id = :u"), {"u": u})
        c.execute(text("select purge_account(:u)"), {"u": u})
        assert c.execute(text("select role from book_members where book_id = :b and user_id = :x"), {"b": b, "x": x}).scalar() == "owner"
        c.execute(text("select purge_account(:x)"), {"x": x})
        assert c.execute(text("select count(*) from books where id = :b"), {"b": b}).scalar() == 0


def new_chat(user, book, title="Why was March high?", shared=False):
    cid = uuid.uuid4()
    run(user, "insert into ai_chats (id, book_id, title) values (:i, :b, :t)", i=cid, b=book, t=title)
    if shared:
        run(user, "update ai_chats set shared = true where id = :i", i=cid)
    return cid


def say(user, chat, content, role="user"):
    run(user, "insert into ai_messages (chat_id, role, content) values (:c, :r, :m)", c=chat, r=role, m=content)


def turn_on_ai(owner, book):
    run(owner, "select set_book_ai(:b, true, true)", b=book)


def visible_chats(user):
    return ({r[0] for r in q(user, "select id from ai_chats")}, {r[0] for r in q(user, "select content from ai_messages")})


def test_a_chat_is_private_until_shared_with_the_book(database):
    """R-AI-1: other members, the book's owner included, see a chat only while it's shared. Nobody outside the book does."""
    owner, member, viewer, outsider = (new_user(f"chat_{n}") for n in ("owner", "member", "viewer", "outsider"))
    b, other = new_book(owner), new_book(outsider)
    share(owner, b, member, "editor")
    share(owner, b, viewer, "viewer")
    turn_on_ai(owner, b)
    turn_on_ai(outsider, other)
    private, theirs = new_chat(member, b), new_chat(viewer, b, "Mine")
    say(member, private, "my secret question")
    say(member, private, "its answer", "assistant")
    say(viewer, theirs, "a viewer asks")
    assert visible_chats(member) == ({private}, {"my secret question", "its answer"})
    assert visible_chats(viewer) == ({theirs}, {"a viewer asks"})
    for who in (owner, outsider):
        assert visible_chats(who) == (set(), set())
    with database.connect() as c:
        assert c.execute(text("select count(*) from audit_log where table_name like 'ai%'")).scalar() == 0

    run(member, "update ai_chats set shared = true where id = :c", c=private)
    for who in (owner, viewer):
        assert private in visible_chats(who)[0] and "my secret question" in visible_chats(who)[1]
    assert visible_chats(outsider) == (set(), set())

    run(member, "update ai_chats set shared = false where id = :c", c=private)
    assert visible_chats(owner) == (set(), set())


def test_only_the_author_changes_a_chat(database):
    """R-AI-2: a shared chat is read-only for everyone else, and what was said is never edited."""
    owner, member = new_user("author_owner"), new_user("author_member")
    b, mine = new_book(owner), new_book(member)
    share(owner, b, member, "editor")
    turn_on_ai(owner, b)
    turn_on_ai(member, mine)
    chat = new_chat(member, b, shared=True)
    say(member, chat, "hello")
    for role in ("user", "assistant"):
        assert refused(owner, "insert into ai_messages (chat_id, role, content) values (:c, :r, 'x')",
                       c=chat, r=role) == "InsufficientPrivilege"
    run(owner, "update ai_chats set title = 'changed', shared = false where id = :c", c=chat)
    run(owner, "delete from ai_chats where id = :c", c=chat)
    assert q(owner, "select title, shared from ai_chats where id = :c", c=chat) == [("Why was March high?", True)]

    assert refused(owner, "insert into ai_chats (book_id, user_id, title) values (:b, :u, 'x')", b=b, u=member) == "InsufficientPrivilege"
    assert refused(owner, "insert into ai_chats (book_id, title) values (:b, 'x')", b=mine) == "InsufficientPrivilege"
    assert refused(member, "update ai_chats set book_id = :b where id = :c", b=mine, c=chat) == "InsufficientPrivilege"
    assert refused(member, "update ai_chats set user_id = :u where id = :c", u=owner, c=chat) == "InsufficientPrivilege"
    assert refused(member, "update ai_messages set content = 'x' where chat_id = :c", c=chat) == "InsufficientPrivilege"
    assert refused(member, "delete from ai_messages where chat_id = :c", c=chat) == "InsufficientPrivilege"

    run(member, "update ai_chats set title = 'March' where id = :c", c=chat)
    assert q(member, "select title from ai_chats where id = :c", c=chat) == [("March",)]
    run(member, "delete from ai_chats where id = :c", c=chat)
    with database.connect() as c:
        assert c.execute(text("select count(*) from ai_messages where chat_id = :c"), {"c": chat}).scalar() == 0


def test_chats_go_with_the_membership_and_the_account(database):
    """R-AI-3: leaving a book, closing the account or deleting the book ends its chats, the shared ones included."""
    owner, removed, closing, invited = (new_user(f"gone_{n}") for n in ("owner", "removed", "closing", "invited"))
    b = new_book(owner)
    share(owner, b, removed, "editor")
    share(owner, b, closing, "editor")
    run(owner, "insert into book_members (book_id, user_id, role, invited_by)"
               " values (:b, find_user_by_username('gone_invited'), 'editor', :o)", b=b, o=owner)
    turn_on_ai(owner, b)
    owners = new_chat(owner, b, shared=True)
    for who in (removed, closing):
        say(who, new_chat(who, b, shared=True), "hello")
    assert visible_chats(invited) == (set(), set())
    assert len(visible_chats(owner)[0]) == 3

    run(owner, "delete from book_members where book_id = :b and user_id = :u", b=b, u=removed)
    assert visible_chats(removed) == (set(), set())
    assert len(visible_chats(owner)[0]) == 2

    with database.begin() as c:
        c.execute(text("update users set deletion_requested_at = now() - interval '31 days' where id = :u"), {"u": closing})
    assert visible_chats(closing) == (set(), set())
    with database.begin() as c:
        c.execute(text("select purge_account(:u)"), {"u": closing})
    assert visible_chats(owner)[0] == {owners}

    run(owner, "delete from books where id = :b", b=b)
    with database.connect() as c:
        assert c.execute(text("select count(*) from ai_chats where book_id = :b"), {"b": b}).scalar() == 0


def test_only_an_owner_who_confirms_turns_the_assistant_on():
    """R-AI-4: off by default, on only with the confirmation, and every member sees which it is."""
    owner, editor, outsider = (new_user(f"switch_{n}") for n in ("owner", "editor", "outsider"))
    b = new_book(owner)
    share(owner, b, editor, "editor")
    state = "select ai_confirmed_at is not null, ai_confirmed_by from books where id = :b"
    assert q(editor, state, b=b) == [(False, None)]
    for who in (editor, outsider):
        with pytest.raises(DBAPIError, match="owner_required"):
            run(who, "select set_book_ai(:b, true, true)", b=b)
    for confirmed in (False, None):
        with pytest.raises(DBAPIError, match="ai_confirm_required"):
            run(owner, "select set_book_ai(:b, true, :c)", b=b, c=confirmed)
    assert refused(owner, "update books set ai_confirmed_at = now() where id = :b", b=b) == "InsufficientPrivilege"
    assert refused(owner, "insert into books (id, created_by, name, base_currency, timezone, ai_confirmed_at)"
                          " values (gen_random_uuid(), :o, 'x', 'USD', 'UTC', now())", o=owner) == "InsufficientPrivilege"
    assert q(editor, state, b=b) == [(False, None)]

    turn_on_ai(owner, b)
    assert q(editor, state, b=b) == [(True, owner)]
    with pytest.raises(DBAPIError, match="owner_required"):
        run(editor, "select set_book_ai(:b, false, false)", b=b)
    run(owner, "select set_book_ai(:b, false, false)", b=b)
    assert q(editor, state, b=b) == [(False, None)]


def test_no_question_is_saved_while_the_assistant_is_off():
    """R-AI-5: a question is saved before it's sent, so with the switch off nothing can be asked. An answer already under
    way is still kept, and old chats can be read, renamed and deleted."""
    u = new_user("off_user")
    b = new_book(u)
    assert refused(u, "insert into ai_chats (book_id, title) values (:b, 'x')", b=b) == "InsufficientPrivilege"
    turn_on_ai(u, b)
    chat = new_chat(u, b)
    say(u, chat, "asked in time")
    run(u, "select set_book_ai(:b, false, false)", b=b)
    say(u, chat, "answered late", "assistant")
    assert refused(u, "insert into ai_messages (chat_id, role, content) values (:c, 'user', 'x')", c=chat) == "InsufficientPrivilege"
    assert visible_chats(u) == ({chat}, {"asked in time", "answered late"})
    run(u, "update ai_chats set title = 'Old' where id = :c", c=chat)
    run(u, "delete from ai_chats where id = :c", c=chat)
    assert visible_chats(u) == (set(), set())


def test_a_new_message_moves_its_chat_to_the_top():
    u = new_user("order_user")
    b = new_book(u)
    turn_on_ai(u, b)
    first, second = new_chat(u, b, "First"), new_chat(u, b, "Second")
    order = "select title from ai_chats where book_id = :b order by last_message_at desc"
    assert [r[0] for r in q(u, order, b=b)] == ["Second", "First"]
    say(u, first, "again")
    assert [r[0] for r in q(u, order, b=b)] == ["First", "Second"]
    run(u, "update ai_chats set title = 'Renamed' where id = :c", c=second)
    assert [r[0] for r in q(u, order, b=b)] == ["First", "Renamed"]
