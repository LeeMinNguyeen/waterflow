"""Needs pg_dump, pg_restore and psql of the server's version on PATH. Restores with the `$` commands in backup.py's
docstring. Drops every database it creates, and the roles it created that weren't there before."""
import ast
import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
ADMIN_URL = make_url(os.environ["TEST_ADMIN_URL"])
SOURCE = f"backup_src_{uuid.uuid4().hex[:8]}"
SECRET = f"pw@{uuid.uuid4().hex[:12]}"
# The restore commands documented in backup.py: steps 2 (outside the dump) and 3 (the app).
RESTORE = [line.strip()[2:] for line in
           ast.get_docstring(ast.parse((ROOT / "app" / "jobs" / "backup.py").read_text())).splitlines()
           if line.strip().startswith("$ ")]
# Roles the migrations and this file create, dropped at the end if they're new.
OUR_ROLES = {"app_user", "fx_updater", "account_purger", "recurring_runner"}

def libpq_url(database, **kw):
    """The test server as a libpq URL, which pg_dump and psql take."""
    return ADMIN_URL.set(drivername="postgresql", database=database, **kw).render_as_string(hide_password=False)


def sql(database, *statements, autocommit=True):
    """Runs statements (one transaction unless autocommit); returns the last one's rows."""
    eng = create_engine(ADMIN_URL.set(database=database), poolclass=NullPool,
                        **({"isolation_level": "AUTOCOMMIT"} if autocommit else {}))
    with eng.begin() as c:
        rows = None
        for s in statements:
            stmt, params = (s, {}) if isinstance(s, str) else s
            result = c.execute(text(stmt), params)
            rows = result.all() if result.returns_rows else None
    return rows


@pytest.fixture(scope="module")
def source():
    roles_before = {r[0] for r in sql(ADMIN_URL.database, "select rolname from pg_roles")}
    sql(ADMIN_URL.database, f'create database "{SOURCE}"')
    from app.jobs import migrate
    with psycopg.connect(libpq_url(SOURCE), autocommit=True) as conn:
        for migration in migrate.pending(conn):
            migrate.apply(conn, migration)
        conn.execute("update instance_settings set signup = 'open'")
    # A user, a book, an account and a transaction, written as that user.
    u, b, a, t = (str(uuid.uuid4()) for _ in range(4))
    sql(SOURCE,
        ("select set_config('app.user_id', :u, true)", {"u": u}),
        ("insert into users (id, username) values (:u, 'backup_user')", {"u": u}),
        ("insert into books (id, created_by, name, base_currency, timezone) values (:b, :u, 'Home', 'USD', 'UTC')", {"b": b, "u": u}),
        ("insert into accounts (id, book_id, name, kind, currency, ai_added_for) values (:a, :b, 'Checking', 'checking', 'USD', :u)", {"a": a, "b": b, "u": u}),
        ("insert into transactions (id, book_id, type, occurred_on) values (:t, :b, 'opening_balance', '2026-10-01')", {"t": t, "b": b}),
        ("insert into entries (book_id, transaction_id, account_id, amount) values (:b, :t, :a, 100000)", {"b": b, "t": t, "a": a}),
        autocommit=False)
    yield SOURCE
    sql(ADMIN_URL.database, f'drop database "{SOURCE}" with (force)')
    for role in OUR_ROLES - roles_before:
        try:
            sql(ADMIN_URL.database, f'drop role if exists "{role}"')
        except DBAPIError:      # another test database uses it now, so it isn't ours alone
            pass


@pytest.fixture
def target(source):
    """An empty database to restore into."""
    name = f"backup_dst_{uuid.uuid4().hex[:8]}"
    sql(ADMIN_URL.database, f'create database "{name}"')
    yield name
    sql(ADMIN_URL.database, f'drop database "{name}" with (force)')


def run_job(url, backup_dir):
    return subprocess.run([sys.executable, "-B", "-m", "app.jobs.backup"], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "BACKUP_DATABASE_URL": url, "BACKUP_DIR": str(backup_dir),
                               "PG_DUMP": shutil.which("pg_dump") or ""})


def backup(tmp_path):
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    r = run_job(libpq_url(SOURCE), bucket)
    assert r.returncode == 0, r.stderr
    files = os.listdir(bucket)
    assert len(files) == 1 and files[0].startswith("waterflow-") and files[0].endswith(".dump"), files
    assert (bucket / files[0]).stat().st_mode & 0o777 == 0o640            # password hashes: the server's two users only
    return bucket / files[0], r.stdout


def restore(dump, database, steps, workdir):
    for step in steps:
        r = subprocess.run(step, shell=True, executable="/bin/bash", cwd=workdir, capture_output=True, text=True,
                           env={**os.environ, "DUMP": str(dump), "NEW_DB_URL": libpq_url(database)})
        assert r.returncode == 0, (step, r.stderr)


def snapshot(database):
    """Row counts of every table in public, and what makes it work: grants, policies, triggers.
    Grants are compared as they take effect (a dump leaves out ones equal to the default)."""
    tables = [r[0] for r in sql(database, "select tablename from pg_tables where schemaname = 'public' order by 1")]
    acl = "(select string_agg(a::text, ',' order by a::text) from unnest({}) a)"
    in_public = "in (select oid from pg_class where relnamespace = 'public'::regnamespace)"
    rel_acl = "coalesce(relacl, acldefault(case relkind when 'S' then 's' else 'r' end::\"char\", relowner))"
    proc_acl = "coalesce(proacl, acldefault('f', proowner))"
    return {
        "rows": {t: sql(database, f'select count(*) from public."{t}"')[0][0] for t in tables},
        "relations": sql(database, f"select relname, relkind, relrowsecurity, {acl.format(rel_acl)} from pg_class"
                                   " where relnamespace = 'public'::regnamespace order by 1"),
        "columns": sql(database, f"select attrelid::regclass::text, attname, {acl.format('attacl')} from pg_attribute"
                                 f" where attrelid {in_public} and attnum > 0 and not attisdropped order by 1, 2"),
        "functions": sql(database, f"select oid::regprocedure::text, prosecdef, {acl.format(proc_acl)} from pg_proc"
                                   " where pronamespace = 'public'::regnamespace and oid not in"
                                   " (select objid from pg_depend where deptype = 'e') order by 1"),   # not pgcrypto's
        "policies": sql(database, "select tablename, policyname, cmd, roles::text, qual, with_check from pg_policies"
                                  " where schemaname = 'public' order by 1, 2"),
        "triggers": sql(database, f"select tgrelid::regclass::text, tgname, tgenabled from pg_trigger"
                                  f" where tgrelid {in_public} and not tgisinternal order by 1, 2"),
        "default_privileges": sql(database, "select defaclrole::regrole::text, defaclnamespace, defaclobjtype,"
                                            f" {acl.format('defaclacl')} from pg_default_acl order by 1, 2, 3"),
    }


def test_restore_commands_documented():
    assert len(RESTORE) == 9 and RESTORE[0].startswith("psql") and RESTORE[3].startswith("pg_restore --no-owner")
    assert "'sessions', 'remembered_devices', 'password_resets', 'calendar_feeds', 'ai_user_keys', 'mcp_connections', 'mcp_clients', 'ai_auto_save'" in RESTORE[4]
    assert "update public.invites set revoked_at = now() where used_at is null and revoked_at is null and expires_at > now()" in RESTORE[5]
    assert "update public.instance_settings set signup = 'invite'" in RESTORE[5]
    assert "update public.ai_server set provider_id = null, key_ciphertext = null" in RESTORE[6]
    assert "update public.instance_settings set mcp_on = false" in RESTORE[7]
    assert "update public.books set ai_confirmed_at = null, ai_confirmed_by = null" in RESTORE[8]


def test_backup_restores_everything(source, target, tmp_path):
    dump, log = backup(tmp_path)
    assert "in public" in log and "in waterflow" in log
    restore(dump, target, RESTORE, tmp_path)
    before, after = snapshot(source), snapshot(target)
    assert before["rows"]["users"] == before["rows"]["transactions"] == before["rows"]["entries"] == 1
    for part in before:
        assert after[part] == before[part], part
    marked = "select ai_added_for from accounts"
    assert sql(target, marked) == sql(source, marked) != [(None,)]
    # The list of applied migrations came back: the server won't run them again.
    assert sql(target, "select version from waterflow.migrations order by 1") == \
        sql(source, "select version from waterflow.migrations order by 1")


def fake_pg_dump(tmp_path, body):
    """A pg_dump stand-in that records how it was called, then runs body."""
    wrapper = tmp_path / "bin" / "pg_dump"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/bash\nprintf "%s\\n" "argv: $*" "PGPASSWORD=${{PGPASSWORD-unset}}" >> "{tmp_path}/calls"\n{body}\n')
    wrapper.chmod(0o755)
    return wrapper


def test_password_goes_to_pg_dump_only_as_pgpassword(source, tmp_path):
    wrapper = fake_pg_dump(tmp_path, f'exec "{shutil.which("pg_dump")}" "$@"')
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    r = subprocess.run([sys.executable, "-B", "-m", "app.jobs.backup"], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "BACKUP_DATABASE_URL": libpq_url(SOURCE, password=SECRET),
                            "BACKUP_DIR": str(bucket), "PG_DUMP": str(wrapper)})
    assert r.returncode == 0, r.stderr                                    # the test server trusts local logins
    argv, env = (tmp_path / "calls").read_text().splitlines()
    assert SECRET not in argv and quote(SECRET) not in argv and env == f"PGPASSWORD={SECRET}"
    assert len(os.listdir(bucket)) == 1


def test_errors_never_show_the_password(source, tmp_path):
    wrapper = fake_pg_dump(tmp_path, 'echo "$* $PGPASSWORD" >&2; exit 1')
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    tail = SECRET.split("@")[1]
    raw = [libpq_url(SOURCE).replace("@", f":{c}{tail}@", 1) for c in "#/?@"]     # unencoded, refused
    for url in (libpq_url(SOURCE, password=SECRET), *raw):
        r = subprocess.run([sys.executable, "-B", "-m", "app.jobs.backup"], cwd=ROOT, capture_output=True, text=True,
                           env={**os.environ, "BACKUP_DATABASE_URL": url, "BACKUP_DIR": str(bucket), "PG_DUMP": str(wrapper)})
        out = r.stdout + r.stderr
        assert r.returncode == 1 and "backup failed" in out and SECRET not in out and quote(SECRET) not in out, out
        assert tail not in out, out
        assert (url in raw) == ("percent-encode" in out), out              # refused before pg_dump runs
    assert os.listdir(bucket) == []


def test_old_dumps_are_deleted_after_a_good_one(source, tmp_path):
    """Dumps older than 5 days 12 hours go once a new dump exists."""
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    five_days_ago = datetime.now(timezone.utc) - timedelta(days=5)
    old, recent, other = "waterflow-20200101T000000Z.dump", f"waterflow-{five_days_ago:%Y%m%dT%H%M%SZ}.dump", "notes.txt"
    old_name = "msaving-20200101T000000Z.dump"                              # made under the app's former name
    for n in (old, old + ".partial", old_name, recent, other):
        (bucket / n).write_text("x")
    r = run_job(libpq_url(SOURCE), bucket)
    assert r.returncode == 0, r.stderr
    left = sorted(os.listdir(bucket))
    assert old not in left and old + ".partial" not in left and old_name not in left
    assert recent in left and other in left and len(left) == 3
    # A failed run deletes nothing.
    (bucket / old).write_text("x")
    assert run_job(libpq_url("no_such_db"), bucket).returncode == 1 and old in os.listdir(bucket)


def test_a_backup_in_the_same_second_keeps_the_one_before(source, tmp_path, monkeypatch):
    """A restore backs up the database, then the migrations back it up again, often within one second."""
    from app.jobs import backup as job
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    second = datetime.now(timezone.utc).replace(microsecond=0)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return second

    monkeypatch.setattr(job, "datetime", Frozen)
    first, _, _ = job.run_backup(libpq_url(SOURCE), str(bucket))
    inode = os.stat(first).st_ino
    later, _, _ = job.run_backup(libpq_url(SOURCE), str(bucket))
    assert later != first and os.stat(first).st_ino == inode
    assert sorted(os.listdir(bucket)) == [f"waterflow-{second:%Y%m%dT%H%M%SZ}.dump",
                                          f"waterflow-{second + timedelta(seconds=1):%Y%m%dT%H%M%SZ}.dump"]
    # A .partial means another backup is still writing that name.
    writing = bucket / f"waterflow-{second + timedelta(seconds=2):%Y%m%dT%H%M%SZ}.dump.partial"
    writing.write_text("x")
    third, _, _ = job.run_backup(libpq_url(SOURCE), str(bucket))
    assert os.path.basename(third) == f"waterflow-{second + timedelta(seconds=3):%Y%m%dT%H%M%SZ}.dump"
    assert writing.read_text() == "x"


@pytest.mark.parametrize("url", [
    libpq_url("no_such_db", username="nobody", password=SECRET),       # pg_dump can't connect
    f"postgresql+psycopg://nobody:{quote(SECRET)}@localhost/x",         # not a URL pg_dump takes
])
def test_failed_backup_leaves_nothing_and_hides_the_password(tmp_path, url):
    r = run_job(url, tmp_path)
    assert r.returncode != 0 and "backup failed" in r.stderr
    assert os.listdir(tmp_path) == []
    out = r.stdout + r.stderr
    assert SECRET not in out and quote(SECRET) not in out and url not in out


@pytest.fixture
def live(source, tmp_path):
    """A running server's database, restored from a backup of the source, and that backup."""
    name = f"backup_live_{uuid.uuid4().hex[:8]}"
    sql(ADMIN_URL.database, f'create database "{name}"')
    dump, _ = backup(tmp_path)
    restore(dump, name, RESTORE, tmp_path)
    sql(name, "update instance_settings set signup = 'open'")       # the tests add users without invites
    yield name, dump
    sql(ADMIN_URL.database, f'drop database "{name}" with (force)')


def requested(tmp_path, dump_bytes, purged=None):
    backups = tmp_path / "backups"
    (backups / "restore").mkdir(parents=True)
    (backups / "restore-state").mkdir()
    (backups / "restore" / "request.dump").write_bytes(dump_bytes)
    if purged is not None:
        (backups / "restore" / "purged_accounts.jsonl").write_text(purged)
    return backups


def users(database):
    return [r[0] for r in sql(database, "select username from users order by 1")]


def test_restore_requested_from_the_web(live, tmp_path):
    """R-INST-8: the launcher restores a backup the admin uploaded, after backing up what it replaces, and adds the
    backup's purged accounts to PURGE_LOG."""
    from app.jobs import restore as web_restore
    name, dump = live
    sql(name, "insert into users (id, username) values (gen_random_uuid(), 'after_backup')")
    gone = str(uuid.uuid4())
    backups = requested(tmp_path, dump.read_bytes(), json.dumps({"user_id": gone, "purged_at": "2026-10-20T00:00:00Z"}) + "\n")
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert users(name) == ["backup_user"]
    status = json.loads((backups / "restore-state" / "status").read_text())
    assert status["status"] == "done" and status["at"]
    assert not (backups / "restore" / "request.dump").exists()
    assert len(list(backups.glob("waterflow-*.dump"))) == 1                 # what it replaced
    assert gone in (backups / "purged_accounts.jsonl").read_text()
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) is None


def test_a_restore_adds_only_the_purged_accounts_the_server_lacks(live, tmp_path):
    """A download carries this server's own list: restoring it here mustn't double the list each time."""
    from app.jobs import restore as web_restore
    name, dump = live
    known = json.dumps({"user_id": str(uuid.uuid4()), "purged_at": "2026-10-20T00:00:00Z"})
    new = json.dumps({"user_id": str(uuid.uuid4()), "purged_at": "2026-10-21T00:00:00Z"})
    backups = requested(tmp_path, dump.read_bytes(), known + "\n" + new + "\n")
    (backups / "purged_accounts.jsonl").write_text(known + "\n")
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert (backups / "purged_accounts.jsonl").read_text() == known + "\n" + new + "\n"
    (backups / "restore" / "request.dump").write_bytes(dump.read_bytes())
    (backups / "restore" / "purged_accounts.jsonl").write_text("")
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert (backups / "purged_accounts.jsonl").read_text() == known + "\n" + new + "\n"


def test_a_restore_keeps_a_list_without_a_final_newline_readable(live, tmp_path):
    from app.jobs import restore as web_restore
    name, dump = live
    known = json.dumps({"user_id": str(uuid.uuid4()), "purged_at": "2026-10-20T00:00:00Z"})
    new = json.dumps({"user_id": str(uuid.uuid4()), "purged_at": "2026-10-21T00:00:00Z"})
    backups = requested(tmp_path, dump.read_bytes(), new + "\n")
    (backups / "purged_accounts.jsonl").write_text(known)
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert (backups / "purged_accounts.jsonl").read_text() == known + "\n" + new + "\n"


def test_a_request_that_is_a_link_is_not_followed(live, tmp_path):
    """The API leaves the request in a folder it can write: a link there in place of a backup is refused, and what it
    points at is never read or touched."""
    from app.jobs import restore as web_restore
    name, dump = live
    backups = requested(tmp_path, b"")
    secret = tmp_path / "secret"
    secret.write_text("not for the API")
    (backups / "restore" / "request.dump").unlink()
    (backups / "restore" / "request.dump").symlink_to(dump)
    (backups / "restore" / "purged_accounts.jsonl").write_text("")
    (backups / "restore" / "purged_accounts.jsonl").unlink()
    (backups / "restore" / "purged_accounts.jsonl").symlink_to(secret)
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert "not a plain file" in json.loads((backups / "restore-state" / "status").read_text())["detail"]
    assert secret.read_text() == "not for the API"
    assert not any(p.is_symlink() for p in (backups / "restore").iterdir())


def test_a_request_that_is_a_folder_fails_and_the_server_still_starts(live, tmp_path):
    from app.jobs import restore as web_restore
    name, _ = live
    backups = requested(tmp_path, b"")
    (backups / "restore" / "request.dump").unlink()
    (backups / "restore" / "request.dump" / "in").mkdir(parents=True)
    (backups / "restore" / "request.dump" / "in" / "x").write_text("")
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"     # again, and no crash


def test_pruning_skips_what_isnt_a_backup_file_of_its_own(tmp_path):
    from datetime import datetime, timezone
    from app.jobs import backup
    (tmp_path / "waterflow-20200101T000000Z.dump").mkdir()
    (tmp_path / "waterflow-20200102T000000Z.dump").write_bytes(b"x")
    assert backup.prune(str(tmp_path), datetime(2026, 11, 1, tzinfo=timezone.utc)) == ["waterflow-20200102T000000Z.dump"]


def test_the_request_is_copied_not_moved_and_only_a_plain_file_is_taken(tmp_path, monkeypatch):
    """The API can swap an entry between a check and a move: the launcher reads the entry once, through a handle it
    checked, into a file of its own."""
    from app.jobs import restore as web_restore
    backups = tmp_path / "backups"
    (backups / "restore").mkdir(parents=True)
    where = web_restore.state(str(backups))
    (backups / "restore" / "request.dump").write_bytes(b"PGDMP")
    os.mkfifo(backups / "restore" / "purged_accounts.jsonl")
    with pytest.raises(web_restore.RestoreError):
        web_restore._take(str(backups), where)
    assert not any(p.exists() or p.is_symlink() for p in (where / "request.dump", where / "purged_accounts.jsonl"))
    assert not os.path.lexists(backups / "restore" / "purged_accounts.jsonl")                  # removed from the API's folder
    (backups / "restore" / "request.dump").write_bytes(b"PGDMP")
    (backups / "restore" / "purged_accounts.jsonl").mkdir()
    (backups / "restore" / "purged_accounts.jsonl" / "x").write_text("")
    with pytest.raises(web_restore.RestoreError):
        web_restore._take(str(backups), where)
    (backups / "restore" / "purged_accounts.jsonl" / "x").unlink()
    (backups / "restore" / "purged_accounts.jsonl").rmdir()
    (backups / "restore" / "request.dump").write_bytes(b"PGDMP")
    (backups / "restore" / "purged_accounts.jsonl").write_text('{"user_id": "11111111-1111-1111-1111-111111111111"}\n')
    web_restore._take(str(backups), where)
    assert (where / "request.dump").read_bytes() == b"PGDMP" and not (backups / "restore" / "request.dump").exists()
    assert os.stat(where / "request.dump").st_uid == os.geteuid()


def test_a_request_bigger_than_an_upload_can_be_is_refused_and_leaves_nothing(tmp_path):
    """A sparse file uses no disk: copied, it would fill the backups volume."""
    from app.jobs import restore as web_restore
    backups = tmp_path / "backups"
    inbox = backups / "restore"
    inbox.mkdir(parents=True)
    where = web_restore.state(str(backups))
    for name, limit in (("request.dump", web_restore.MAX_DUMP), ("purged_accounts.jsonl", web_restore.MAX_PURGED)):
        (inbox / "request.dump").write_bytes(b"PGDMP")
        with open(inbox / name, "r+b" if name == "request.dump" else "wb") as f:
            f.truncate(limit + 1)
        with pytest.raises(web_restore.RestoreError):
            web_restore._take(str(backups), where)
        assert not any(os.path.lexists(d / n) for d in (where, inbox) for n in ("request.dump", "purged_accounts.jsonl"))


def test_a_file_that_says_its_small_is_still_copied_only_up_to_the_limit(tmp_path):
    from app.jobs import restore as web_restore
    assert os.stat("/proc/self/status").st_size == 0
    assert web_restore._copy_in(Path("/proc/self/status"), tmp_path / "copy", 100) is False
    assert not (tmp_path / "copy").exists()
    assert web_restore._copy_in(Path("/proc/self/status"), tmp_path / "copy", 1 << 20) is True


def test_a_status_that_cant_be_written_doesnt_stop_the_server(tmp_path):
    from app.jobs import restore as web_restore
    backups = tmp_path / "backups"
    (backups / "restore" / "request.dump").mkdir(parents=True)
    (web_restore.state(str(backups)) / web_restore.STATUS).mkdir()
    assert web_restore.restore_if_requested("postgresql://unused", str(backups)) == "failed"


def test_a_purged_line_is_kept_only_as_the_purge_job_writes_it():
    """Python reads more forms of a uuid than Postgres does (urn:uuid:...): one that Postgres refuses would break
    every later repurge."""
    from app.jobs import restore as web_restore
    good, at = "2a2b2c2d-2222-2222-2222-222222222222", "2026-10-20T00:00:00Z"
    line = json.dumps({"user_id": good, "purged_at": at})
    assert web_restore._purged_line(line) == line
    assert web_restore._purged_line(json.dumps({"purged_at": at, "user_id": good, "more": [1]})) == line
    for bad in (f"urn:uuid:{good}", "{" + good + "}", good.upper(), good.replace("-", ""), "x", 5, None):
        assert web_restore._purged_line(json.dumps({"user_id": bad, "purged_at": at})) is None
    for other in (json.dumps({"user_id": good}), json.dumps({"user_id": good, "purged_at": 5}), "[1]", "not json", "",
                  "[" * 100_000 + "]" * 100_000):
        assert web_restore._purged_line(other) is None


def test_pruning_skips_a_name_that_only_looks_like_a_backup(tmp_path):
    from datetime import datetime, timezone
    from app.jobs import backup
    (tmp_path / "waterflow-20201399T000000Z.dump").write_bytes(b"x")
    (tmp_path / "waterflow-20200102T000000Z.dump").write_bytes(b"x")
    assert backup.prune(str(tmp_path), datetime(2026, 11, 1, tzinfo=timezone.utc)) == ["waterflow-20200102T000000Z.dump"]


def test_only_lines_naming_an_account_reach_the_purged_list(live, tmp_path):
    from app.jobs import restore as web_restore
    name, dump = live
    gone = "22222222-2222-2222-2222-222222222222"
    backups = requested(tmp_path, dump.read_bytes(), 'not json\n{"user_id": "x"}\n[1]\n{"user_id": "' + gone + '", "purged_at": "2026-10-20T00:00:00Z"}\n')
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert (backups / "purged_accounts.jsonl").read_text().strip().splitlines() == [
        '{"user_id": "' + gone + '", "purged_at": "2026-10-20T00:00:00Z"}']


def test_a_restore_signs_everyone_out(live, tmp_path):
    """Sessions, remembered devices, reset links and calendar links in the backup would work again, even ones ended
    after it; so would an invite used or revoked after it: every unused one is revoked. Sign-up open on the backup's
    day, and closed since, would be open again to anyone: it goes back to invite-only."""
    from app.jobs import backup, restore as web_restore
    name, _ = live
    who = "(select id from users where username = 'backup_user')"
    sql(name, f"insert into sessions (token_sha256, user_id) values (sha256('s'), {who})",
        f"insert into remembered_devices (token_sha256, user_id) values (sha256('d'), {who})",
        f"insert into password_resets (token_sha256, user_id, expires_at) values (sha256('r'), {who}, now() + interval '1 day')",
        "insert into invites (code_sha256, expires_at) values (sha256('open'), now() + interval '1 day')",
        f"insert into invites (code_sha256, expires_at, used_by, used_at) values (sha256('used'), now() + interval '1 day', {who}, now())",
        "update instance_settings set signup = 'open'",
        f"insert into calendar_feeds (book_id, user_id, token_sha256) select book_id, user_id, sha256('c') from book_members"
        f" where user_id = {who} limit 1",
        "insert into mcp_clients (name, redirect_uris) values ('app', array['https://app.example/cb'])",
        f"insert into mcp_connections (user_id, client_id, client_name, redirect_uri, resource, code_sha256,"
        f" code_challenge, code_expires_at) select {who}, id, name, redirect_uris[1], 'r', sha256('m'), 'c', now()"
        " from mcp_clients",
        "update instance_settings set mcp_on = true",
        f"update books set mcp_allowed_at = now(), mcp_write_allowed_at = now() where id in (select book_id from book_members where user_id = {who})",
        f"update books set ai_confirmed_at = now(), ai_confirmed_by = {who} where id in (select book_id from book_members where user_id = {who})",
        f"insert into ai_auto_save (book_id, user_id) select book_id, user_id from book_members where user_id = {who} limit 1")
    assert sql(name, "select count(*) from calendar_feeds") == [(1,)]
    signed_in = tmp_path / "with-sessions"
    signed_in.mkdir()
    dump, _, _ = backup.run_backup(libpq_url(name), str(signed_in))
    backups = requested(tmp_path, Path(dump).read_bytes())
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert sql(name, "select (select count(*) from sessions) + (select count(*) from remembered_devices)"
                     " + (select count(*) from password_resets) + (select count(*) from calendar_feeds)"
                     " + (select count(*) from mcp_connections) + (select count(*) from mcp_clients)") == [(0,)]
    assert sql(name, "select mcp_on from instance_settings") == [(False,)]
    assert sql(name, "select count(*) from books where mcp_allowed_at is not null"
                     " or mcp_write_allowed_at is not null") == [(0,)]
    assert sql(name, "select (select count(*) from books where ai_confirmed_at is not null)"
                     " + (select count(*) from ai_auto_save)") == [(0,)]
    assert sql(name, "select code_sha256 = sha256('open'), revoked_at is not null from invites order by 1") == [(False, False), (True, True)]
    assert sql(name, "select signup from instance_settings") == [("invite",)]


@pytest.mark.parametrize("server_key,kept", [("'\\x01'", 0), ("null", 1)])
def test_a_restore_deletes_the_saved_ai_keys(live, tmp_path, server_key, kept):
    """One removed after the backup would work again. The server keeps using a provider that needs no key."""
    from app.jobs import backup, restore as web_restore
    name, _ = live
    who = "(select id from users where username = 'backup_user')"
    sql(name, "insert into ai_providers (name, base_url, model) values ('local', 'http://127.0.0.1:1/v1', 'm')",
        f"insert into ai_user_keys (user_id, provider_id, key_ciphertext) select {who}, id, '\\x01' from ai_providers",
        f"insert into ai_server_keys (provider_id, key_ciphertext) select id, {server_key} from ai_providers",
        "update ai_server set monthly_limit = 7")
    with_keys = tmp_path / "with-keys"
    with_keys.mkdir()
    dump, _, _ = backup.run_backup(libpq_url(name), str(with_keys))
    backups = requested(tmp_path, Path(dump).read_bytes())
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert sql(name, "select count(*) from ai_user_keys") == [(0,)]
    assert sql(name, "select count(*) from ai_server_keys") == [(kept,)]
    assert sql(name, "select monthly_limit from ai_server") == [(7,)]
    assert sql(name, "select name from ai_providers") == [("local",)]


def test_signing_out_skips_tables_an_older_backup_lacks():
    """A backup from 0.1.x has no remembered_devices: the migrations add it after the restore."""
    from app.jobs import restore as web_restore
    name = f"old_backup_{uuid.uuid4().hex[:8]}"
    sql("postgres", f'create database "{name}"')
    try:
        sql(name, "create table sessions (token_sha256 bytea primary key)", "insert into sessions values ('x')",
            "create table password_resets (token_sha256 bytea primary key)")
        web_restore._sign_everyone_out(libpq_url(name))
        assert sql(name, "select count(*) from sessions") == [(0,)]
    finally:
        sql("postgres", f'drop database "{name}" with (force)')


def test_a_failed_restore_puts_the_database_back(live, tmp_path, monkeypatch):
    from app.jobs import restore as web_restore
    name, dump = live
    sql(name, "insert into users (id, username) values (gen_random_uuid(), 'after_backup')")
    backups = requested(tmp_path, dump.read_bytes())
    real = web_restore._load

    def broken_once(url, path):
        if Path(path).name == "request.dump":
            raise web_restore.RestoreError("pg_restore failed: something broke")
        return real(url, path)

    monkeypatch.setattr(web_restore, "_load", broken_once)
    sql(name, "insert into invites (code_sha256, expires_at) values (sha256('live'), now() + interval '1 day')")
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert users(name) == ["after_backup", "backup_user"]
    assert sql(name, "select revoked_at is null from invites where code_sha256 = sha256('live')") == [(True,)]   # still works
    status = json.loads((backups / "restore-state" / "status").read_text())
    assert status["status"] == "failed" and "something broke" in status["detail"]
    assert not (backups / "restore" / "request.dump").exists()


def test_a_restore_stopped_midway_puts_the_database_back(live, tmp_path):
    """Killed after its safety backup, while loading (a restart, a reboot, a start-up timeout): the next start loads
    the safety backup instead of backing up a half-empty database."""
    from app.jobs import backup, restore as web_restore
    name, dump = live
    sql(name, "insert into users (id, username) values (gen_random_uuid(), 'after_backup')")
    backups = requested(tmp_path, dump.read_bytes())
    safety, _, _ = backup.run_backup(libpq_url(name), str(backups))
    (backups / "restore-state" / "safety").write_text(Path(safety).name)
    web_restore._empty(libpq_url(name))                            # stopped here, before the upload was loaded
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert users(name) == ["after_backup", "backup_user"]
    status = json.loads((backups / "restore-state" / "status").read_text())
    assert status["status"] == "failed" and "interrupted" in status["detail"] and Path(safety).name in status["detail"]
    assert not any((backups / "restore" / f).exists() for f in ("request.dump", "safety"))


def test_a_stopped_restore_whose_safety_backup_is_gone_still_signs_everyone_out(live, tmp_path):
    """Stopped after loading the upload, before signing out, and the backup from before it can't be found: the
    upload's sessions must not work."""
    from app.jobs import restore as web_restore
    name, dump = live
    who = "(select id from users where username = 'backup_user')"
    sql(name, f"insert into sessions (token_sha256, user_id) values (sha256('s'), {who})")
    backups = requested(tmp_path, dump.read_bytes())
    (backups / "restore-state" / "safety").write_text("waterflow-20260101T000000Z.dump")       # not there
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert sql(name, "select count(*) from sessions") == [(0,)]
    assert "is missing" in json.loads((backups / "restore-state" / "status").read_text())["detail"]


def test_a_failed_put_back_keeps_its_backup_until_a_restore_works(live, tmp_path, monkeypatch):
    """Putting the database back failed: the backup to restore by hand stays out of pruning, and the next restore that
    works lets it go."""
    from app.jobs import backup, restore as web_restore
    name, dump = live
    backups = requested(tmp_path, dump.read_bytes())
    safety, _, _ = backup.run_backup(libpq_url(name), str(backups))
    (backups / "restore-state" / "safety").write_text(Path(safety).name)
    real = web_restore._load
    monkeypatch.setattr(web_restore, "_load", lambda url, path: (_ for _ in ()).throw(web_restore.RestoreError("")))
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert "RestoreError" in json.loads((backups / "restore-state" / "status").read_text())["detail"]
    assert (backups / "restore-state" / "keep").read_text().split() == [Path(safety).name]
    assert not (backups / "restore-state" / "safety").exists()
    from datetime import datetime, timedelta, timezone
    assert Path(safety).name not in backup.prune(str(backups), datetime.now(timezone.utc) + timedelta(days=30))
    monkeypatch.setattr(web_restore, "_load", real)
    web_restore._empty(libpq_url(name))                        # the admin restores it by hand, then restores again
    real(libpq_url(name), safety)
    (backups / "restore" / "request.dump").write_bytes(dump.read_bytes())
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert not (backups / "restore-state" / "keep").exists()


def test_every_failed_put_back_keeps_its_backup(live, tmp_path, monkeypatch):
    """Two failed put-backs, with one restored by hand in between: both backups stay out of pruning."""
    from datetime import datetime, timedelta, timezone
    from app.jobs import backup, restore as web_restore
    name, dump = live
    backups = requested(tmp_path, dump.read_bytes())
    real = web_restore._load
    monkeypatch.setattr(web_restore, "_load", lambda url, path: (_ for _ in ()).throw(web_restore.RestoreError("")))
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    first = (backups / "restore-state" / "keep").read_text().split()
    assert len(first) == 1 and (backups / first[0]).exists()
    web_restore._empty(libpq_url(name))
    real(libpq_url(name), str(backups / first[0]))
    (backups / "restore" / "request.dump").write_bytes(dump.read_bytes())
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    kept = (backups / "restore-state" / "keep").read_text().split()
    assert len(kept) == 2 and kept[0] == first[0]
    assert not set(kept) & set(backup.prune(str(backups), datetime.now(timezone.utc) + timedelta(days=30)))


def test_a_restore_names_its_safety_backup_until_it_ends(live, tmp_path, monkeypatch):
    from app.jobs import restore as web_restore
    name, dump = live
    backups = requested(tmp_path, dump.read_bytes())
    seen = []
    real = web_restore._load
    monkeypatch.setattr(web_restore, "_load", lambda url, path: (seen.append((backups / "restore-state" / "safety").read_text()),
                                                                 real(url, path))[1])
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert seen and seen[0].startswith("waterflow-") and (backups / seen[0]).exists()
    assert not (backups / "restore-state" / "safety").exists()


def test_pruning_keeps_the_backup_a_restore_names(tmp_path):
    from datetime import datetime, timezone
    from app.jobs import backup
    (tmp_path / "restore-state").mkdir()
    for n in ("waterflow-20260101T000000Z.dump", "waterflow-20260102T000000Z.dump"):
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "restore-state" / "safety").write_text("waterflow-20260101T000000Z.dump")
    assert backup.prune(str(tmp_path), datetime(2026, 11, 1, tzinfo=timezone.utc)) == ["waterflow-20260102T000000Z.dump"]
    assert (tmp_path / "waterflow-20260101T000000Z.dump").exists()


def test_pruning_keeps_every_backup_left_to_restore_by_hand(tmp_path):
    from datetime import datetime, timezone
    from app.jobs import backup
    (tmp_path / "restore-state").mkdir()
    names = [f"waterflow-2026010{d}T000000Z.dump" for d in (1, 2, 3)]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "restore-state" / "keep").write_text(names[0] + "\n" + names[1] + "\n")
    assert backup.prune(str(tmp_path), datetime(2026, 11, 1, tzinfo=timezone.utc)) == [names[2]]

def test_a_backup_naming_roles_this_server_lacks_restores(live, tmp_path):
    """A backup from Supabase grants to and revokes from Supabase's own roles (anon, service_role...): on a server
    without them they're made, unable to sign in, instead of stopping the restore."""
    from app.jobs import backup, restore as web_restore
    name, _ = live
    role = f"supa_{uuid.uuid4().hex[:8]}"
    sql(name, f"create role {role} nologin", f"grant select on public.users to {role}",
        f"alter default privileges in schema public grant select on tables to {role}")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    dump, _, _ = backup.run_backup(libpq_url(name), str(elsewhere))
    sql(name, f"drop owned by {role}", f"drop role {role}")
    try:
        backups = requested(tmp_path, Path(dump).read_bytes())
        assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done", \
            json.loads((backups / "restore-state" / "status").read_text())
        assert sql(name, f"select count(*) from pg_roles where rolname = '{role}'") == [(0,)]       # made for the load only
        assert users(name) == ["backup_user"]
    finally:
        if sql(name, f"select count(*) from pg_roles where rolname = '{role}'") == [(1,)]:
            sql(name, f"drop owned by {role}", f"drop role {role}")


def test_a_backup_naming_roles_restores_as_an_owner_that_is_no_superuser(live, tmp_path):
    """Supabase's owner, or your own PostgreSQL's, isn't a superuser: the roles made for the load are its own to
    drop after."""
    from app.jobs import backup, restore as web_restore
    name, _ = live
    role, owner, target = (f"{p}_{uuid.uuid4().hex[:8]}" for p in ("supa", "owner", "restored"))
    sql(name, f"create role {role} nologin", f"grant select on public.users to {role}", f"grant usage on schema public to {role}")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    dump, _, _ = backup.run_backup(libpq_url(name), str(elsewhere))
    sql(name, f"drop owned by {role}", f"drop role {role}")
    sql(ADMIN_URL.database, f"create role {owner} login createrole password 'pw'", f'create database "{target}" owner {owner}')
    try:
        as_owner = libpq_url(target, username=owner, password="pw")
        backups = requested(tmp_path, Path(dump).read_bytes())
        (backups / "restore" / "request.dump").rename(backups / "upload.dump")
        web_restore._empty(as_owner)
        web_restore._load(as_owner, str(backups / "upload.dump"))
        assert sql(target, f"select count(*) from pg_roles where rolname = '{role}'") == [(0,)]
        assert users(target) == ["backup_user"]
    finally:
        sql(ADMIN_URL.database, f'drop database "{target}" with (force)')
        for r in (role, owner):
            if sql(ADMIN_URL.database, f"select count(*) from pg_roles where rolname = '{r}'") == [(1,)]:
                sql(ADMIN_URL.database, f"drop owned by {r}", f"drop role {r}")


def test_a_backup_with_default_privileges_for_a_role_the_owner_cant_act_for_restores(live, tmp_path):
    """Supabase's dumps carry default privileges FOR ROLE supabase_admin, which its own owner can't change."""
    from app.jobs import backup, restore as web_restore
    name, _ = live
    role = f"supa_admin_{uuid.uuid4().hex[:8]}"
    sql(name, f"create role {role} nologin", f"alter default privileges for role {role} in schema public grant select on tables to public")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    dump, _, _ = backup.run_backup(libpq_url(name), str(elsewhere))
    sql(name, f"drop owned by {role}", f"drop role {role}")
    try:
        backups = requested(tmp_path, Path(dump).read_bytes())
        assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done", \
            json.loads((backups / "restore-state" / "status").read_text())
        assert sql(name, f"select count(*) from pg_default_acl where defaclrole::regrole::text = '{role}'") == [(0,)]
    finally:
        if sql(name, f"select count(*) from pg_roles where rolname = '{role}'") == [(1,)]:
            sql(name, f"drop owned by {role}", f"drop role {role}")


def test_a_file_that_is_no_backup_changes_nothing(live, tmp_path):
    from app.jobs import restore as web_restore
    name, _ = live
    backups = requested(tmp_path, b"not a dump at all")
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "failed"
    assert users(name) == ["backup_user"]
    assert not list(backups.glob("waterflow-*.dump"))


def test_a_backup_from_before_the_rename_restores(live, tmp_path):
    """A backup made while the app was named MSaving keeps its migrations in the schema msaving: the web restore
    takes it, and the next start renames the schema without applying any migration again."""
    from app.jobs import migrate
    from app.jobs import restore as web_restore
    name, _ = live
    old = f"backup_old_{uuid.uuid4().hex[:8]}"
    sql(ADMIN_URL.database, f'create database "{old}" template "{name}"')
    try:
        sql(old, "alter schema waterflow rename to msaving",
            "insert into users (id, username) values (gen_random_uuid(), 'from_old_backup')")
        dump = tmp_path / "old.dump"
        subprocess.run([shutil.which("pg_dump"), "--format=custom", "--schema=public", "--schema=msaving",
                        f"--file={dump}", f"--dbname={libpq_url(old)}"], check=True, capture_output=True)
    finally:
        sql(ADMIN_URL.database, f'drop database "{old}" with (force)')
    assert web_restore.dump_versions(dump) == web_restore.server_versions()
    backups = requested(tmp_path, dump.read_bytes())
    assert web_restore.restore_if_requested(libpq_url(name), str(backups)) == "done"
    assert users(name) == ["backup_user", "from_old_backup"]
    with psycopg.connect(libpq_url(name), autocommit=True) as conn:
        assert migrate.pending(conn) == []
    assert sql(name, "select to_regnamespace('msaving') is null, to_regnamespace('waterflow') is not null") == [(True, True)]
