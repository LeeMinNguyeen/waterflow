"""Restoring a backup uploaded in the web app (Server admin, or at setup). The API, which never has the database
owner's login, only checks the file, leaves it in BACKUP_DIR/restore/ and stops the server. As the server starts
again, the launcher calls restore_if_requested() before the migrations:

    1. a backup of the database as it is, like the nightly one;
    2. the schemas public and waterflow emptied and the upload loaded: the own-database steps on the public Backups
       and restore page, which work on the built-in database too;
    3. the upload's purged accounts added to PURGE_LOG, and every account in it purged again;
    4. if 2 or 3 fails, the backup from 1 loaded back.

restore/safety names the backup from 1 from the moment it's made until the restore ends: a start that finds it
(the server was stopped midway) loads that backup back instead of backing up a half-loaded database.

restore/status records the outcome for Server admin. The migrations and the logins then run as on every start.
"""
import contextlib
import json
import os
import re
import stat
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql

from app.core import users
from app.jobs import account_deletion, backup, migrate

REQUEST = "request.dump"
PURGED = "purged_accounts.jsonl"
MAX_DUMP = 100 * 2**20
MAX_PURGED = 10 * 2**20
STATUS = "status"
SAFETY = "safety"
KEEP = "keep"                            # names a backup a failed put-back left to restore by hand; kept from pruning
ROLES = ("app_user", "account_purger", "fx_updater", "recurring_runner")


class RestoreError(Exception):
    pass


class TooNew(RestoreError):
    pass


def folder(backup_dir: str) -> Path:
    """Where the API leaves a request: the API can write it."""
    return Path(backup_dir) / "restore"


def state(backup_dir: str) -> Path:
    """The launcher's: the request once taken, the status and the markers. The API can only read it."""
    where = Path(backup_dir) / "restore-state"
    where.mkdir(exist_ok=True)
    return where


def _plain_own(path: Path, owner: int | None = None) -> bool:
    """A regular file under this one name (not a link, not a hard link), and the given user's if one is given."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and (owner is None or st.st_uid == owner)


def _copy_in(source: Path, target: Path, limit: int) -> bool:
    """Reads the API's entry once, through a handle checked to be a plain file (the API can swap the name between a
    check and a use), into a new file of the launcher's own. False, and nothing made, for anything else or for more
    than limit bytes (a sparse file says it's big and uses no disk; a growing one says it's small)."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
            return False
        out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
        try:
            left = limit + 1
            with os.fdopen(out, "wb") as dst, os.fdopen(os.dup(fd), "rb") as src:
                while left and (chunk := src.read(min(left, 2**20))):
                    dst.write(chunk)
                    left -= len(chunk)
        except BaseException:
            _remove(target)
            raise
        if not left:
            _remove(target)
            return False
        return True
    finally:
        os.close(fd)


def _take(backup_dir: str, where: Path) -> None:
    """The API's request, copied into the launcher's folder where the API can't change it. Anything but a plain file
    (a link, a hard link, a folder, a pipe) is refused, and removed from the API's folder if it can be."""
    inbox = folder(backup_dir)
    for name in (REQUEST, PURGED):
        _remove(where / name)
    taken = False
    try:
        copied = [_copy_in(inbox / REQUEST, where / REQUEST, MAX_DUMP), _copy_in(inbox / PURGED, where / PURGED, MAX_PURGED)]
        taken = all(copied) and (where / REQUEST).exists()
    finally:
        for name in (REQUEST, PURGED):
            _remove(inbox / name)
            if not taken:
                _remove(where / name)
    if not taken:
        raise RestoreError("the upload is missing, too big or not a plain file")


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        if path.is_dir() and not path.is_symlink():
            path.rmdir()
        else:
            path.unlink(missing_ok=True)


def server_versions() -> list[str]:
    return sorted(f.name.split("_", 1)[0] for f in migrate.MIGRATIONS.glob("*.sql"))


def dump_versions(path: Path) -> list[str]:
    """The migrations a backup had applied. RestoreError when it isn't a Waterflow backup (or an MSaving one, the
    app's former name, whose migrations are in schema msaving)."""
    _, pg_restore = backup._tools()
    toc = subprocess.run([pg_restore, "--list", str(path)], capture_output=True, text=True)
    schema = next((s for s in ("waterflow", "msaving") if f" TABLE DATA {s} migrations " in toc.stdout), None)
    if toc.returncode != 0 or schema is None or " TABLE DATA public users " not in toc.stdout:
        raise RestoreError("not a Waterflow backup")
    data = subprocess.run([pg_restore, "--data-only", f"--schema={schema}", "--table=migrations", "--file=-", str(path)],
                          capture_output=True, text=True)
    lines = data.stdout.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(f"COPY {schema}.migrations")), None)
    if data.returncode != 0 or start is None:
        raise RestoreError("the backup's list of migrations can't be read")
    versions = [line.split("\t", 1)[0] for line in lines[start + 1:lines.index("\\.", start)]]
    if not versions:
        raise RestoreError("the backup lists no migrations")
    return sorted(versions)


def check(path: Path) -> None:
    """Refuses a file that isn't a Waterflow backup, or one from a newer version than this server."""
    if set(dump_versions(path)) - set(server_versions()):
        raise TooNew("the backup is from a newer version of Waterflow than this server")


def _empty(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("drop schema if exists waterflow cascade")
        conn.execute("drop schema if exists msaving cascade")
        conn.execute("drop schema if exists public cascade")
        conn.execute("create schema public")
        conn.execute("alter default privileges revoke execute on functions from public")
        for role in ROLES:
            if not conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
                conn.execute(f'create role "{role}" nologin')


# Default privileges only shape objects a role makes later, and the migrations grant each object anyway; Supabase's
# name supabase_admin, whose defaults only a superuser or its members may change. So they're left out of a restore.
LEFT_OUT = [f" {kind} - {schema}public " for kind in ("SCHEMA", "COMMENT") for schema in ("", "SCHEMA ")] + [" DEFAULT ACL "]
GRANTEE = re.compile(r'\b(?:TO|FROM)\s+("(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)')


def _grantees(pg_restore: str, path: str, toc: str, env: dict) -> set[str]:
    """The roles the dump's privileges name, PUBLIC aside."""
    acl = [line for line in toc.splitlines() if " ACL " in line and " DEFAULT ACL " not in line]
    if not acl:
        return set()
    with tempfile.NamedTemporaryFile("w", suffix=".list") as listing:
        listing.write("\n".join(acl))
        listing.flush()
        statements = backup._run([pg_restore, f"--use-list={listing.name}", "--file=-", path], env)
    names = {m[1:-1].replace('""', '"') if m.startswith('"') else m.lower() for m in GRANTEE.findall(statements)}
    return names - {"public"}


def _make_missing_roles(url: str, names: set[str], made: list[str]) -> None:
    """A backup from Supabase names its own roles (anon, authenticated, service_role...): made here, unable to sign
    in, so their grants load instead of stopping the restore. Each one made is added to `made`."""
    with psycopg.connect(url, autocommit=True) as conn:
        for name in sorted(names):
            if not conn.execute("select 1 from pg_roles where rolname = %s", (name,)).fetchone():
                conn.execute(sql.SQL("create role {} nologin").format(sql.Identifier(name)))
                made.append(name)
                # An owner that isn't a superuser may drop what a role owns only as a member of it.
                conn.execute(sql.SQL("grant {} to current_user").format(sql.Identifier(name)))


def _drop_roles(url: str, names: list[str]) -> None:
    """The roles made for a load, with what the dump granted them: the app never uses them. One that can't be dropped
    is left, and said, rather than failing a restore that worked."""
    with psycopg.connect(url, autocommit=True) as conn:
        for name in names:
            try:
                conn.execute(sql.SQL("drop owned by {}").format(sql.Identifier(name)))
                conn.execute(sql.SQL("drop role {}").format(sql.Identifier(name)))
            except psycopg.Error as e:
                print(f"restore: the role {name} made for it stays: {str(e).splitlines()[0]}", flush=True)


def _load(url: str, path: str) -> None:
    _, pg_restore = backup._tools()
    dsn, password = backup._split(url)
    env = dict(os.environ, **({"PGPASSWORD": password} if password else {}))
    try:
        toc = backup._run([pg_restore, "--list", path], env)
        made: list[str] = []
        try:
            _make_missing_roles(url, _grantees(pg_restore, path, toc, env), made)
            with tempfile.NamedTemporaryFile("w", suffix=".list") as listing:
                listing.write("\n".join(line for line in toc.splitlines() if not any(part in line for part in LEFT_OUT)))
                listing.flush()
                backup._run([pg_restore, "--no-owner", "--single-transaction", "--exit-on-error",
                             f"--use-list={listing.name}", f"--dbname={dsn}", path], env)
        finally:
            _drop_roles(url, made)
    except backup.BackupError as e:
        raise RestoreError(str(e)) from None


def _repurge(url: str, purge_log: str) -> None:
    ids = list(dict.fromkeys(r["user_id"] for r in account_deletion._read(purge_log) if "purged_at" in r))
    if ids:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("select repurge_accounts(%s::uuid[])", (ids,))


SIGN_IN_STATE = ("sessions", "remembered_devices", "password_resets", "calendar_feeds", "ai_user_keys",
                 "mcp_connections", "mcp_clients", "ai_auto_save")


def _sign_everyone_out(url: str) -> None:
    """The backup's sessions, remembered devices, reset links, calendar links and AI app connections would work
    again, even ones ended after it, and so would an invite used or revoked after it, and an AI key removed after it.
    Sign-up, AI app access or a book's Assistant on at the backup's day, and off since, would be on again. A backup from before a table
    existed lacks it: the migrations add it after the restore."""
    with psycopg.connect(url, autocommit=True) as conn:
        for table in SIGN_IN_STATE:
            if conn.execute("select to_regclass(%s)", (f"public.{table}",)).fetchone()[0]:
                conn.execute(f"delete from public.{table}")
        if conn.execute("select to_regclass('public.invites')").fetchone()[0]:
            conn.execute("update public.invites set revoked_at = now() where used_at is null and revoked_at is null and expires_at > now()")
        if conn.execute("select to_regclass('public.instance_settings')").fetchone()[0]:
            conn.execute("update public.instance_settings set signup = 'invite'")
        if conn.execute("select to_regclass('public.ai_server')").fetchone()[0]:
            conn.execute("update public.ai_server set provider_id = null, key_ciphertext = null, confirmed_at = null,"
                         " confirmed_by = null where key_ciphertext is not null")
        if conn.execute("select to_regclass('public.ai_server_keys')").fetchone()[0]:
            conn.execute("delete from public.ai_server_keys where key_ciphertext is not null")
        if conn.execute("select to_regclass('public.mcp_connections')").fetchone()[0]:
            conn.execute("update public.instance_settings set mcp_on = false")
            conn.execute("update public.books set mcp_allowed_at = null, mcp_allowed_by = null"
                         " where mcp_allowed_at is not null")
        if conn.execute("select to_regclass('public.ai_chats')").fetchone()[0]:
            conn.execute("update public.books set ai_confirmed_at = null, ai_confirmed_by = null"
                         " where ai_confirmed_at is not null")


def _purged_line(line: str) -> str | None:
    """The line as the purge job writes it, when it names an account in the form Postgres reads; None otherwise. The
    purge job reads every line back, and one bad id fails every later repurge."""
    try:
        record = json.loads(line)
        user_id, at = record["user_id"], record["purged_at"]
        if isinstance(user_id, str) and isinstance(at, str) and str(uuid.UUID(user_id)) == user_id:
            return json.dumps({"user_id": user_id, "purged_at": at})
    except Exception:
        pass
    return None


def _apply(url: str, path: str, purged: Path | None, purge_log: str, sign_out: bool = True) -> None:
    _empty(url)
    _load(url, path)
    if sign_out:
        _sign_everyone_out(url)
    if purged and purged.exists():
        kept = Path(purge_log).read_text() if os.path.exists(purge_log) else ""
        have = set(kept.split("\n"))
        lines = [x for x in dict.fromkeys(map(_purged_line, purged.read_text(errors="replace").split("\n"))) if x and x not in have]
        if lines:
            unfinished = "\n" if kept and not kept.endswith("\n") else ""      # a list edited by hand
            users.append_own(Path(purge_log), unfinished + "\n".join(lines) + "\n")
    _repurge(url, purge_log)


def _record(where: Path, status: str, detail: str | None = None) -> None:
    with contextlib.suppress(OSError):                  # a full disk mustn't stop the server starting
        (where / STATUS).write_text(json.dumps({"status": status, "at": datetime.now(timezone.utc).isoformat(), "detail": detail}))


def _name_safety(where: Path, before: str) -> None:
    partial = where / (SAFETY + ".partial")
    with open(partial, "w") as f:
        f.write(os.path.basename(before))
        f.flush()
        os.fsync(f.fileno())             # a power cut mustn't leave the name and not its content
    partial.replace(where / SAFETY)


def _first_line(e: Exception, url: str) -> str:
    text = backup._scrub(str(e), url).strip()
    return text.splitlines()[0] if text else type(e).__name__


def _keep(where: Path) -> None:
    """The put-back failed: the backup to restore by hand stays out of pruning until a restore works."""
    with contextlib.suppress(OSError), open(where / KEEP, "a") as f:
        f.write((where / SAFETY).read_text().strip() + "\n")
        f.flush()
        os.fsync(f.fileno())


def _resume(url: str, backup_dir: str, where: Path, purge_log: str) -> str:
    """A restore stopped midway: the database may be half loaded, so the backup from before it goes back."""
    name, loaded = "", False
    print("a restore was interrupted: putting back the database from before it", flush=True)
    try:
        name = (where / SAFETY).read_text().strip()
        m = backup.DUMP_NAME.fullmatch(name)
        if not m or m[2] or not _plain_own(Path(backup_dir) / name, os.geteuid()):
            raise FileNotFoundError(name)
        _empty(url)
        _load(url, str(Path(backup_dir) / name))
        loaded = True
        _repurge(url, purge_log)
        reason = f"the restore was interrupted; the database from before it is back ({name})"
    except Exception as e:
        if not loaded:
            # The upload may be loaded: what _sign_everyone_out ends must not work.
            with contextlib.suppress(Exception):
                _sign_everyone_out(url)
            _keep(where)
        if isinstance(e, FileNotFoundError):
            reason = f"the restore was interrupted, and the backup from before it ({name or 'unnamed'}) is missing: restore one by hand"
        else:
            reason = f"the restore was interrupted, and putting the database back failed ({_first_line(e, url)}): restore {name} by hand"
    _record(where, "failed", reason)
    print(f"restoring the uploaded backup failed: {reason}", flush=True)
    return "failed"


def restore_if_requested(url: str, backup_dir: str, purge_log: str | None = None) -> str | None:
    """'done' or 'failed' when a restore was waiting, None otherwise. Never raises: the server starts either way."""
    inbox = folder(backup_dir)
    if not os.path.lexists(inbox / REQUEST) and not (Path(backup_dir) / "restore-state" / SAFETY).exists():
        return None
    where = state(backup_dir)
    request = where / REQUEST
    purge_log = purge_log or os.environ.get("PURGE_LOG") or os.path.join(backup_dir, "purged_accounts.jsonl")
    if (where / SAFETY).exists():
        try:
            return _resume(url, backup_dir, where, purge_log)
        finally:
            for name in (REQUEST, PURGED, SAFETY):
                _remove(where / name)
            for name in (REQUEST, PURGED):
                _remove(inbox / name)
    try:
        _take(backup_dir, where)
    except (RestoreError, OSError) as e:
        _record(where, "failed", str(e))
        print(f"restoring the uploaded backup failed: {e}", flush=True)
        return "failed"
    _record(where, "running")
    before = None
    try:
        check(request)
        taken, _, _ = backup.run_backup(url, backup_dir)
        _name_safety(where, taken)
        before = taken
        _apply(url, str(request), where / PURGED, purge_log)
        (where / SAFETY).unlink(missing_ok=True)
        (where / KEEP).unlink(missing_ok=True)
        _record(where, "done")
        print(f"restored the uploaded backup; the database before it is in {os.path.basename(before)}", flush=True)
        return "done"
    except Exception as e:
        reason = _first_line(e, url)
        if before:
            try:
                _apply(url, before, None, purge_log, sign_out=False)     # taken seconds ago: its sessions are the live ones
                (where / SAFETY).unlink(missing_ok=True)
            except Exception as again:
                _keep(where)
                reason += f"; putting the database back failed too ({_first_line(again, url)}): restore {os.path.basename(before)} by hand"
        _record(where, "failed", reason)
        print(f"restoring the uploaded backup failed: {reason}", flush=True)
        return "failed"
    finally:
        for name in (REQUEST, PURGED, SAFETY):
            _remove(where / name)
