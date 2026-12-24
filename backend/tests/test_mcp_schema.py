"""The database's side of AI apps reading books: who may approve, the codes and tokens, and what ends them."""
import hashlib
import threading
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from test_schema import new_book, new_user, q, refused, run, share
from test_schema import session as session_of

RESOURCE = "https://money.example.com/v1/mcp"
BACK = "https://app.example.com/callback"


def h(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def owner_sql(database, sql, **params):
    with database.connect() as c:
        result = c.execute(text(sql), params)
        return result.all() if result.returns_rows else None


def call(user, sql, **params):
    return q(user or uuid.uuid4(), sql, **params)[0][0]


@pytest.fixture(autouse=True)
def on(database):
    owner_sql(database, "update instance_settings set mcp_on = true")
    yield
    owner_sql(database, "update instance_settings set mcp_on = false")


def setup(name, books=1):
    user = new_user(f"mcp_{name}_{uuid.uuid4().hex[:6]}")
    run(user, "insert into sessions (token_sha256, user_id) values (:h, :u)", h=h(str(user)), u=user)
    made = [new_book(user) for _ in range(books)]
    for book in made:
        run(user, "select set_book_mcp(:b, true, true)", b=book)
    return user, made


def register(uris=(BACK,)):
    return call(None, "select mcp_register_client('Some app', :u)", u=list(uris))


APPROVE = "select mcp_approve(:c, :r, :res, :code, :ch, :books, sha256(convert_to(current_app_user()::text, 'UTF8')))"


def approve(user, client, books, code):
    return call(user, APPROVE, c=client, r=BACK, res=RESOURCE, code=h(code), ch="challenge", books=books)


def exchange(client, code, access, refresh, challenge="challenge", redirect=BACK, resource=RESOURCE):
    return call(None, "select mcp_exchange_code(:code, :c, :r, :ch, :res, :a, :f)", code=h(code), c=client, r=redirect,
                ch=challenge, res=resource, a=h(access), f=h(refresh))


def connected(name):
    user, (book,) = setup(name)
    client = register()
    code, access, refresh = (uuid.uuid4().hex for _ in range(3))
    connection = approve(user, client, [book], code)
    assert exchange(client, code, access, refresh)
    return user, book, client, connection, access, refresh


def session(access, resource=RESOURCE):
    rows = q(uuid.uuid4(), "select user_id from mcp_session(:a, :r)", a=h(access), r=resource)
    return rows[0][0] if rows else None


def refresh_with(client, old, access, new):
    return call(None, "select mcp_refresh(:c, :o, null, :a, :n)", c=client, o=h(old), a=h(access), n=h(new))


def connections(database, user):
    return owner_sql(database, "select count(*) from mcp_connections where user_id = :u", u=user)[0][0]


def test_nothing_works_while_the_server_has_it_off(database):
    user, book, client, _, access, refresh = connected("off")
    owner_sql(database, "update instance_settings set mcp_on = false")
    assert session(access) is None
    assert not refresh_with(client, refresh, "a2", "r2")
    assert refused(user, "select mcp_register_client('x', array['https://a.example/cb'])") == "RaiseException"
    assert refused(user, APPROVE, c=client, r=BACK, res=RESOURCE, code=h("c"), ch="x", books=[book]) == "RaiseException"
    owner_sql(database, "update instance_settings set mcp_on = true")
    assert session(access) == user


def test_only_the_admin_switches_it_and_only_an_owner_allows_a_book(database):
    user, (book,) = setup("switch")
    other = new_user(f"mcp_editor_{uuid.uuid4().hex[:6]}")
    share(user, book, other, "editor")
    owner_sql(database, "update users set is_admin = false where id = :u", u=other)
    assert refused(other, "select admin_set_mcp(true)") == "RaiseException"
    assert refused(other, "select set_book_mcp(:b, false, false)", b=book) == "RaiseException"
    run(user, "select set_book_mcp(:b, false, false)", b=book)
    assert refused(user, "select set_book_mcp(:b, true, false)", b=book) == "RaiseException"


def test_a_book_is_granted_only_to_its_member_and_only_when_allowed():
    user, (book,) = setup("grant")
    stranger, _ = setup("stranger", books=0)
    client = register()
    args = dict(c=client, r=BACK, res=RESOURCE, ch="x", books=[book])
    assert refused(stranger, APPROVE, code=h(uuid.uuid4().hex), **args) == "RaiseException"
    run(user, "select set_book_mcp(:b, false, false)", b=book)
    assert refused(user, APPROVE, code=h(uuid.uuid4().hex), **args) == "RaiseException"
    assert refused(user, APPROVE, code=h(uuid.uuid4().hex), **args | {"books": []}) == "RaiseException"
    assert refused(user, APPROVE, code=h(uuid.uuid4().hex), **args | {"r": "https://evil.example/cb"}) == "RaiseException"


@pytest.mark.parametrize("wrong", [{"challenge": "other"}, {"redirect": "https://other.example/cb"},
                                   {"resource": "https://other.example/v1/mcp"}])
def test_a_code_needs_its_challenge_return_address_and_server(wrong):
    user, (book,) = setup("code")
    client = register()
    approve(user, client, [book], code := uuid.uuid4().hex)
    assert not exchange(client, code, "a", "r", **wrong)
    assert not exchange(register(), code, "a", "r")


def test_an_expired_code_is_refused(database):
    user, (book,) = setup("late")
    client = register()
    connection = approve(user, client, [book], code := uuid.uuid4().hex)
    owner_sql(database, "update mcp_connections set code_expires_at = now() - interval '1 second' where id = :i",
              i=connection)
    assert not exchange(client, code, "a", "r")


def test_a_code_used_twice_ends_the_connection(database):
    user, (book,) = setup("twice")
    client = register()
    code, access, refresh = (uuid.uuid4().hex for _ in range(3))
    approve(user, client, [book], code)
    assert exchange(client, code, access, refresh)
    assert session(access) == user
    assert not exchange(client, code, "a2", "r2")
    assert session(access) is None and connections(database, user) == 0


def test_a_token_is_for_one_server_and_one_hour(database):
    user, _, _, connection, access, _ = connected("token")
    assert session(access) == user
    assert session(access, "https://other.example/v1/mcp") is None
    owner_sql(database, "update mcp_connections set access_expires_at = now() where id = :i", i=connection)
    assert session(access) is None


def test_a_refresh_token_works_once(database):
    user, _, client, connection, first, refresh = connected("rotate")
    a2, r2 = uuid.uuid4().hex, uuid.uuid4().hex
    assert refresh_with(client, refresh, a2, r2)
    assert session(first) is None and session(a2) == user
    assert not refresh_with(client, refresh, "a3", "r3")           # asked twice: refused, still connected
    assert session(a2) == user
    owner_sql(database, "update mcp_used_refresh set used_at = now() - interval '2 minutes' where connection_id = :i",
              i=connection)
    assert not refresh_with(client, refresh, "a3", "r3")           # replayed later: someone else has it
    assert session(a2) is None and connections(database, user) == 0


def test_90_days_unused_ends_a_connection(database):
    user, _, client, connection, _, refresh = connected("idle")
    owner_sql(database, "update mcp_connections set last_used_at = now() - interval '91 days' where id = :i",
              i=connection)
    assert not refresh_with(client, refresh, "a2", "r2")
    assert connections(database, user) == 0


@pytest.mark.parametrize("column", ["disabled_at", "deletion_requested_at"])
def test_a_disabled_or_closed_account_ends_its_connections(database, column):
    user, *_ = connected("closed")
    owner_sql(database, f"update users set {column} = now() where id = :u", u=user)
    owner_sql(database, f"update users set {column} = null where id = :u", u=user)
    assert connections(database, user) == 0


def test_a_password_reset_ends_connections(database):
    user, *_ = connected("reset")
    owner_sql(database, "insert into password_resets (token_sha256, user_id, expires_at)"
                        " values (:t, :u, now() + interval '1 day')", t=h(str(user)), u=user)
    owner_sql(database, "update password_resets set used_at = now() where user_id = :u", u=user)
    assert connections(database, user) == 0


def test_a_book_stops_being_granted_when_the_owner_turns_it_off_or_the_member_leaves(database):
    owner, (book,) = setup("leave")
    member = new_user(f"mcp_member_{uuid.uuid4().hex[:6]}")
    share(owner, book, member, "viewer")
    run(member, "insert into sessions (token_sha256, user_id) values (:h, :u)", h=h(str(member)), u=member)
    client = register()
    for who in (owner, member):
        approve(who, client, [book], uuid.uuid4().hex)
    granted = lambda who: q(who, "select count(*) from mcp_connection_books")[0][0]
    assert (granted(owner), granted(member)) == (1, 1)
    run(owner, "delete from book_members where book_id = :b and user_id = :u", b=book, u=member)
    assert (granted(owner), granted(member)) == (1, 0)
    run(owner, "select set_book_mcp(:b, false, false)", b=book)
    run(owner, "select set_book_mcp(:b, true, true)", b=book)
    assert granted(owner) == 0


def test_connections_are_private_and_their_secrets_unreadable():
    user, _, _, connection, _, _ = connected("private")
    other, _ = setup("nosy", books=0)
    assert q(other, "select count(*) from mcp_connections where id = :i", i=connection) == [(0,)]
    run(other, "delete from mcp_connections where id = :i", i=connection)
    assert q(user, "select client_name from mcp_connections where id = :i", i=connection) == [("Some app",)]
    for column in ("access_sha256", "refresh_sha256", "code_sha256"):
        assert refused(user, f"select {column} from mcp_connections") == "InsufficientPrivilege"
    assert refused(user, "select name from mcp_clients") == "InsufficientPrivilege"
    run(user, "delete from mcp_connections where id = :i", i=connection)
    assert q(user, "select count(*) from mcp_connections") == [(0,)]


def test_the_purge_removes_what_is_left_over(database):
    user, (book,) = setup("purge")
    client = register()
    approve(user, client, [book], uuid.uuid4().hex)
    owner_sql(database, "update mcp_connections set code_expires_at = now() - interval '1 second' where user_id = :u",
              u=user)
    unused = register()
    owner_sql(database, "update mcp_clients set created_at = now() - interval '8 days' where id in (:a, :b)",
              a=client, b=unused)
    assert connections(database, user) == 1
    owner_sql(database, "select purge_mcp()")
    assert connections(database, user) == 0
    assert owner_sql(database, "select count(*) from mcp_clients where id in (:a, :b)", a=client, b=unused) == [(0,)]


@pytest.mark.parametrize("missing", ["client", "redirect", "challenge"])
def test_a_missing_value_is_refused(missing):
    user, (book,) = setup("null")
    client = register()
    approve(user, client, [book], code := uuid.uuid4().hex)
    given = {"client": client, "redirect": BACK, "challenge": "challenge"} | {missing: None}
    assert not call(None, "select mcp_exchange_code(:code, :c, :r, :ch, null, :a, :f)", code=h(code),
                    c=given["client"], r=given["redirect"], ch=given["challenge"], a=h(code + "a"), f=h(code + "r"))


def test_a_token_needs_its_server_named():
    *_, access, _ = connected("noresource")
    assert session(access, None) is None


def test_an_old_refresh_token_ends_the_connection_after_later_rotations(database):
    user, _, client, connection, _, first = connected("twotimes")
    second, third = uuid.uuid4().hex, uuid.uuid4().hex
    assert refresh_with(client, first, uuid.uuid4().hex, second)
    assert refresh_with(client, second, uuid.uuid4().hex, third)
    owner_sql(database, "update mcp_used_refresh set used_at = now() - interval '1 hour' where connection_id = :i",
              i=connection)
    assert not refresh_with(client, first, "a4", "r4")
    assert connections(database, user) == 0


def test_a_password_change_ends_connections(database):
    user, *_ = connected("password")
    owner_sql(database, "insert into local_credentials (user_id, password_hash) values (:u, 'a')"
                        " on conflict (user_id) do nothing", u=user)
    owner_sql(database, "update local_credentials set password_hash = 'b' where user_id = :u", u=user)
    assert connections(database, user) == 0


@pytest.mark.parametrize("revoke", ["book", "reset", "disable"])
def test_a_revocation_during_an_approval_waits_and_wins(database, revoke):
    user, (book,) = setup(f"race_{revoke}")
    client = register()
    if revoke == "reset":
        owner_sql(database, "insert into password_resets (token_sha256, user_id, expires_at)"
                            " values (:t, :u, now() + interval '1 day')", t=h(str(user)), u=user)
    done = threading.Event()

    def revoking():
        if revoke == "book":
            run(user, "select set_book_mcp(:b, false, false)", b=book)
        elif revoke == "reset":
            owner_sql(database, "update password_resets set used_at = now() where user_id = :u", u=user)
        else:
            owner_sql(database, "update users set disabled_at = now() where id = :u", u=user)
        done.set()

    other = threading.Thread(target=revoking)
    with session_of(user) as s:
        s.execute(text(APPROVE), dict(c=client, r=BACK, res=RESOURCE, code=h(uuid.uuid4().hex), ch="x", books=[book]))
        other.start()
        assert not done.wait(0.5)
    other.join(10)
    assert done.is_set()
    assert owner_sql(database, "select count(*) from mcp_connection_books where user_id = :u", u=user) == [(0,)]


def test_an_app_cannot_register_an_empty_address():
    assert refused(uuid.uuid4(), "select mcp_register_client('x', array['https://a.example/cb', null])") == "CheckViolation"


def test_an_approval_that_arrives_during_a_password_reset_is_refused(database):
    user, (book,) = setup("after_reset")
    client = register()
    result = []

    def approving():
        try:
            result.append(approve(user, client, [book], uuid.uuid4().hex))
        except DBAPIError:
            result.append(None)

    other = threading.Thread(target=approving)
    with database.execution_options(isolation_level="READ COMMITTED").connect() as c, c.begin():
        c.execute(text("insert into password_resets (token_sha256, user_id, expires_at)"
                       " values (:t, :u, now() + interval '1 day')"), {"t": h(str(user)), "u": user})
        c.execute(text("select use_password_reset(:t)"), {"t": h(str(user))})
        other.start()
        time.sleep(0.5)
    other.join(10)
    assert result == [None] and connections(database, user) == 0


def test_a_member_removed_while_books_change_is_not_held_up(database):
    owner, (shared,) = setup("set_owner")
    user, (own, added) = setup("set_member", books=2)
    share(owner, shared, user, "viewer")
    client = register()
    code = uuid.uuid4().hex
    connection = approve(user, client, [shared, own], code)
    assert exchange(client, code, "a" + code, "f" + code)
    left, result = threading.Event(), []

    def change():
        try:
            result.append(call(user, "select mcp_set_books(:i, :b)", i=connection, b=[shared, own, added]))
        except DBAPIError as e:
            result.append(str(e))

    def leave():
        owner_sql(database, "delete from book_members where book_id = :b and user_id = :u", b=shared, u=user)
        left.set()

    changing, leaving = threading.Thread(target=change), threading.Thread(target=leave)
    with database.connect().execution_options(isolation_level="READ COMMITTED") as blocker, blocker.begin():
        blocker.execute(text("select 1 from books where id = :b for update"), {"b": added})
        changing.start()
        time.sleep(0.5)
        leaving.start()
        assert left.wait(5)
    changing.join(10)
    leaving.join(10)
    assert result[0] is True or "mcp_books_invalid" in result[0]
    assert owner_sql(database, "select 1 from mcp_connection_books where connection_id = :i and book_id = :b",
                     i=connection, b=shared) == []


def test_a_full_queue_of_apps_drops_the_oldest_and_takes_the_new_one(database):
    owner_sql(database, "delete from mcp_clients")
    owner_sql(database, "insert into mcp_clients (name, redirect_uris, created_at)"
                        " select g::text, array['https://a.example/cb'], now() - make_interval(secs => g)"
                        " from generate_series(1, 5000) g")
    register()
    assert owner_sql(database, "select count(*), max(name::int) filter (where name <> 'Claude')"
                               " from mcp_clients where name ~ '^[0-9]+$'") == [(4950, 4950)]
    owner_sql(database, "delete from mcp_clients")


WRITE = APPROVE.replace("current_app_user()::text, 'UTF8')))", "current_app_user()::text, 'UTF8')), :write)")


def writing(name):
    """An owner whose app may prepare changes in their book."""
    user, (book,) = setup(name)
    run(user, "select set_book_mcp_write(:b, true, true)", b=book)
    client = register()
    connection = call(user, WRITE, c=client, r=BACK, res=RESOURCE, code=h(code := uuid.uuid4().hex), ch="challenge",
                      books=[book], write=[book])
    assert exchange(client, code, "a" + code, "f" + code)
    return user, book, connection


def draft(user, connection, book):
    run(user, "insert into mcp_drafts (connection_id, user_id, book_id, steps) values (:c, :u, :b, '[]')",
        c=connection, u=user, b=book)


def waiting(user):
    return q(user, "select count(*) from mcp_drafts")[0][0]


DRAFT = "insert into mcp_drafts (connection_id, user_id, book_id, steps) values (:c, :u, :b, '[]')"


def test_changes_need_reading_the_owners_second_switch_and_the_users_tick():
    user, (book,) = setup("write_off")
    client = register()
    args = dict(c=client, r=BACK, res=RESOURCE, ch="x", books=[book])
    assert refused(user, WRITE, code=h(uuid.uuid4().hex), write=[book], **args) == "RaiseException"
    connection = approve(user, client, [book], uuid.uuid4().hex)
    assert refused(user, DRAFT, c=connection, u=user, b=book) == "InsufficientPrivilege"
    run(user, "select set_book_mcp_write(:b, true, true)", b=book)
    assert refused(user, DRAFT, c=connection, u=user, b=book) == "InsufficientPrivilege"
    assert refused(user, "update mcp_connection_books set can_write = true") == "InsufficientPrivilege"
    assert refused(user, "update books set mcp_write_allowed_at = now() where id = :b", b=book) == "InsufficientPrivilege"
    run(user, "select set_book_mcp(:b, false, false)", b=book)
    assert refused(user, "select set_book_mcp_write(:b, true, true)", b=book) == "RaiseException"


def test_only_an_owner_allows_changes_and_a_viewer_never_gets_them():
    owner, book, _ = writing("write_roles")
    viewer = new_user(f"mcp_viewer_{uuid.uuid4().hex[:6]}")
    share(owner, book, viewer, "viewer")
    run(viewer, "insert into sessions (token_sha256, user_id) values (:h, :u)", h=h(str(viewer)), u=viewer)
    assert refused(viewer, "select set_book_mcp_write(:b, false, false)", b=book) == "RaiseException"
    assert refused(viewer, WRITE, c=register(), r=BACK, res=RESOURCE, code=h(uuid.uuid4().hex), ch="x", books=[book],
                   write=[book]) == "RaiseException"


@pytest.mark.parametrize("revoke", [
    "select set_book_mcp_write(:b, false, false)", "select set_book_mcp(:b, false, false)",
    "select mcp_set_books(:c, array[cast(:b as uuid)])", "delete from mcp_connections where id = :c",
])
def test_what_is_waiting_goes_when_the_permission_does(revoke):
    user, book, connection = writing("write_revoke")
    draft(user, connection, book)
    assert waiting(user) == 1
    run(user, revoke, b=book, c=connection)
    assert waiting(user) == 0
    assert q(user, "select count(*) from mcp_connection_books where can_write")[0][0] == 0
    [(off,)] = q(user, "select mcp_write_allowed_at is null from books where id = :b", b=book)
    assert off == ("set_book_mcp" in revoke and "mcp_set_books" not in revoke)


def test_waiting_changes_are_private_and_purged_after_seven_days(database):
    user, book, connection = writing("write_private")
    draft(user, connection, book)
    other, _ = setup("write_nosy", books=0)
    assert waiting(other) == 0
    assert refused(other, DRAFT, c=connection, u=user, b=book) == "InsufficientPrivilege"
    owner_sql(database, "select purge_mcp()")
    assert waiting(user) == 1
    owner_sql(database, "update mcp_drafts set created_at = now() - interval '8 days'")
    owner_sql(database, "select purge_mcp()")
    assert waiting(user) == 0


def test_a_demoted_members_app_loses_the_permission_for_good():
    owner, book, _ = writing("demote_owner")
    member = new_user(f"mcp_demoted_{uuid.uuid4().hex[:6]}")
    share(owner, book, member, "editor")
    run(member, "insert into sessions (token_sha256, user_id) values (:h, :u)", h=h(str(member)), u=member)
    connection = call(member, WRITE, c=register(), r=BACK, res=RESOURCE, code=h(uuid.uuid4().hex), ch="x",
                      books=[book], write=[book])
    draft(member, connection, book)
    for role in ("viewer", "editor"):
        run(owner, f"update book_members set role = '{role}' where book_id = :b and user_id = :u", b=book, u=member)
    assert waiting(member) == 0
    assert refused(member, DRAFT, c=connection, u=member, b=book) == "InsufficientPrivilege"


def test_an_approval_during_a_demotion_waits_and_gets_no_permission():
    owner, book, _ = writing("demote_race")
    member = new_user(f"mcp_racing_{uuid.uuid4().hex[:6]}")
    share(owner, book, member, "editor")
    run(member, "insert into sessions (token_sha256, user_id) values (:h, :u)", h=h(str(member)), u=member)
    client, result = register(), []

    def approving():
        try:
            call(member, WRITE, c=client, r=BACK, res=RESOURCE, code=h(uuid.uuid4().hex), ch="x", books=[book],
                 write=[book])
            result.append("approved")
        except DBAPIError:
            result.append("refused")

    other = threading.Thread(target=approving)
    with session_of(owner) as s:
        s.execute(text("update book_members set role = 'viewer' where book_id = :b and user_id = :u"),
                  {"b": book, "u": member})
        other.start()
        time.sleep(0.5)
        assert result == []
    other.join(10)
    assert result == ["refused"]


def test_a_change_drafted_as_the_permission_is_taken_back_does_not_survive():
    user, book, connection = writing("draft_race")
    done = threading.Event()

    def revoking():
        run(user, "select set_book_mcp_write(:b, false, false)", b=book)
        done.set()

    other = threading.Thread(target=revoking)
    with session_of(user) as s:
        s.execute(text(DRAFT), {"c": connection, "u": user, "b": book})
        other.start()
        assert not done.wait(0.5)
    other.join(10)
    assert done.is_set() and waiting(user) == 0


def test_saving_is_one_way():
    user, book, connection = writing("saved")
    draft(user, connection, book)
    run(user, "update mcp_drafts set saved_at = now()")
    run(user, "update mcp_drafts set saved_at = null")
    assert q(user, "select saved_at is not null from mcp_drafts") == [(True,)]


@pytest.mark.parametrize("call_", ["approve", "set"])
@pytest.mark.parametrize("gone", ["member", "book"])
def test_removing_the_books_creator_or_the_book_does_not_deadlock(database, gone, call_):
    creator, (book,) = setup(f"dl_{gone[0]}{call_[0]}")
    other = new_user(f"mcp_co_{uuid.uuid4().hex[:6]}")
    share(creator, book, other, "owner")
    client = register()
    connection = approve(creator, client, [book], code := uuid.uuid4().hex)
    assert exchange(client, code, "a" + code, "f" + code)
    result = []

    def calling():
        try:
            if call_ == "approve":
                approve(creator, register(), [book], uuid.uuid4().hex)
            else:
                call(creator, "select mcp_set_books(:i, :b)", i=connection, b=[book])
            result.append("done")
        except DBAPIError as e:
            result.append(type(e.orig).__name__)

    thread = threading.Thread(target=calling)
    where = ("book_members where book_id = :b and user_id = :u" if gone == "member" else "books where id = :b")
    with database.connect().execution_options(isolation_level="READ COMMITTED") as c, c.begin():
        c.execute(text(f"select 1 from {where} for update"), {"b": book, "u": creator})
        thread.start()
        time.sleep(0.5)
        c.execute(text(f"delete from {where}"), {"b": book, "u": creator})
    thread.join(10)
    assert result and result[0] != "DeadlockDetected"
