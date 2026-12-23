"""How the `waterflow` container starts:

    python -m app.launch secrets   first start only: the built-in database's password, before Postgres starts
    python -m app.launch           the server: a backup when an update brings migrations, the migrations and logins,
                                   the setup code, then the API and the scheduler side by side (if either stops,
                                   the container stops and Docker restarts it)
    python -m app.launch jobs      the due jobs, once, for a server with RUN_JOBS=off (Cloud Run); non-zero if one
                                   failed. Needs the server to have started once.

The API gets only its own login, never the owner's password, so even a flaw in the API can't get around row-level
security. The logins' passwords file can be mounted read-only (Cloud Run's Secret Manager): the server then sets
those passwords instead of making new ones.
"""
import contextlib
import errno
import hashlib
import hmac
import json
import os
import secrets
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import psycopg

from app.core import users
from app.core.hardening import hide_environment
from app.jobs import backup, migrate, owner, restore

SECRETS = Path(os.environ.get("SECRETS_DIR", "/secrets"))
POSTGRES_PASSWORD = SECRETS / "postgres_password"
LOGIN_PASSWORDS = SECRETS / "db_logins.json"
OWNER_PASSWORD = SECRETS / "owner_password"
AI_SECRET = SECRETS / "ai_secret"


def _write_secret(path: Path, value: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())


def make_postgres_password() -> None:
    if not POSTGRES_PASSWORD.exists():
        # The database container reads it with the postgres image's group (app/core/users.py sets the owners).
        _write_secret(POSTGRES_PASSWORD, secrets.token_hex(24), 0o640 if os.geteuid() == 0 else 0o644)
        print("made the built-in database's password", flush=True)


def login_passwords(admin: str) -> dict[str, str]:
    """A login added after the file was made gets its password from the admin login's: on Cloud Run the file is a
    read-only secret, and the server and the jobs, which each read it, must agree without anyone editing it."""
    if not LOGIN_PASSWORDS.exists():
        _write_secret(LOGIN_PASSWORDS, json.dumps({login: secrets.token_hex(24) for login in migrate.LOGINS}))
    stored = json.loads(LOGIN_PASSWORDS.read_text())
    missing = [login for login in migrate.LOGINS if login not in stored]
    if not missing:
        return stored
    key = unquote(urlsplit(admin).password or "")
    if not key:
        raise SystemExit(f"{LOGIN_PASSWORDS} has no password for {', '.join(missing)}, and the admin login has none "
                         f"to make one from: add it to the file (any long random string)")
    return {**stored, **{login: hmac.new(key.encode(), f"waterflow login {login}".encode(), hashlib.sha256).hexdigest()
                         for login in missing}}


def ai_secret(admin: str) -> str:
    """What the API encrypts AI keys with. Where the secrets folder is read-only (Cloud Run), it's made from the admin
    login's password, so it stays the same across starts. Empty when it can't be had: no AI key can then be saved."""
    with contextlib.suppress(FileNotFoundError):
        if stored := AI_SECRET.read_text().strip():
            return stored
    value, partial = secrets.token_hex(32), AI_SECRET.with_name(AI_SECRET.name + ".partial")
    try:
        partial.unlink(missing_ok=True)
        _write_secret(partial, value)
        os.replace(partial, AI_SECRET)          # never a half-written secret under the real name
    except OSError as e:
        if e.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
            print(f"WARNING: no AI keys this time: {AI_SECRET} can't be written ({e.strerror})", flush=True)
            return ""
        key = unquote(urlsplit(admin).password or "")
        return hmac.new(key.encode(), b"waterflow ai secret", hashlib.sha256).hexdigest() if key else ""
    return value


def admin_url() -> str:
    own = os.environ.get("ADMIN_DATABASE_URL", "").strip()
    if own:
        # An unencoded @ / ? # in the password makes libpq and urlsplit read part of it as the host, port or query,
        # and quote it in their errors: refused before anything reads the URL, with nothing of it in the message.
        if any(c in own.partition("://")[2].rpartition("@")[0] for c in "@/?#"):
            raise SystemExit("ADMIN_DATABASE_URL: percent-encode @ / ? # in the password (%40 %2F %3F %23)")
        return own.replace("postgresql+psycopg://", "postgresql://")
    password = POSTGRES_PASSWORD.read_text().strip()
    return f"postgresql://postgres:{password}@db:5432/postgres?sslmode=disable"


def as_owner(admin: str, role: str = owner.OWNER) -> str:
    """On the built-in database, the URL of the owner that is no superuser, after handing it everything (app/jobs/owner.py).
    A server with its own database keeps the owner it was given. Once that owner exists the server never goes back to
    the superuser, whatever fails: what the owner holds may come from a restored backup. Only a first hand-over that
    fails leaves the server as it was before."""
    if os.environ.get("ADMIN_DATABASE_URL", "").strip():
        return admin
    handed_over_before = owner.exists(admin, role)
    if not OWNER_PASSWORD.exists():
        _write_secret(OWNER_PASSWORD, secrets.token_hex(24))
    password = OWNER_PASSWORD.read_text().strip()
    try:
        owner.hand_over(admin, password, role)
    except psycopg.Error as e:
        why = backup._scrub(str(e).splitlines()[0], admin)
        if not handed_over_before:
            OWNER_PASSWORD.unlink()
            print(f"WARNING: the database is still run as its superuser: handing it to {role} failed ({why})", flush=True)
            return admin
        print(f"WARNING: the hand-over to {role} failed this time ({why}); carrying on as {role}", flush=True)
    return login_url(admin, role, password, "postgresql")


def superuser_options() -> dict[str, str]:
    """Only for the built-in database's superuser: an operator's own URL keeps its options, and a pooler may refuse ours."""
    return {} if os.environ.get("ADMIN_DATABASE_URL", "").strip() else {"options": owner.PINNED}


def owner_url(admin: str) -> str:
    """For the operator's commands: the owner's URL once the built-in database has been handed over, without doing it
    again. What they change belongs to the owner, and its triggers mustn't run as the superuser."""
    if os.environ.get("ADMIN_DATABASE_URL", "").strip() or not OWNER_PASSWORD.exists():
        return admin
    return login_url(admin, owner.OWNER, OWNER_PASSWORD.read_text().strip(), "postgresql")


def login_url(admin: str, login: str, password: str, driver: str = "postgresql+psycopg") -> str:
    """The owner's URL with another login: same server, database and options.
    An owner name with a dot is a pooler's (Supabase's shared pooler, Supavisor: postgres.<project ref>), which
    reads the part after the dot as the project: the login gets the same suffix."""
    parts = urlsplit(admin)
    host = parts.hostname or ""
    host = f"[{host}]" if ":" in host else host
    port = f":{parts.port}" if parts.port else ""
    _, dot, project = unquote(parts.username or "").partition(".")
    netloc = f"{quote(login + dot + project, safe='')}:{quote(password, safe='')}@{host}{port}"
    return urlunsplit((driver, netloc, parts.path, parts.query, ""))


def wait_for(url: str, seconds: int = 120) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            psycopg.connect(url, connect_timeout=5).close()
            return
        except psycopg.OperationalError as e:
            if time.monotonic() > deadline:
                raise SystemExit(f"the database isn't reachable: {backup._scrub(str(e).splitlines()[0], url)}") from None
            time.sleep(2)
        except psycopg.Error as e:       # a URL psycopg can't read: its message may quote the password
            raise SystemExit(f"ADMIN_DATABASE_URL can't be read: {backup._scrub(str(e).splitlines()[0], url)}") from None


def print_setup_code(code: str) -> None:
    line = "=" * 64
    print(f"\n{line}\n  This server has no admin yet. Open it in a browser and enter\n"
          f"  this setup code to create the admin account:\n\n      {code}\n\n"
          f"  A new code is printed every time the server starts, until then.\n{line}\n", flush=True)


def _without_owner() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != "ADMIN_DATABASE_URL"}


def jobs_env(admin: str, passwords: dict[str, str], backup_dir: str) -> dict[str, str]:
    """What the scheduler and its jobs need: their own logins, and the owner's for the backup."""
    return {"PURGE_DATABASE_URL": login_url(admin, "purge_login", passwords["purge_login"]),
            "FX_DATABASE_URL": login_url(admin, "fx_login", passwords["fx_login"]),
            "RECURRING_DATABASE_URL": login_url(admin, "recurring_login", passwords["recurring_login"]),
            "BACKUP_DATABASE_URL": admin, "BACKUP_DIR": backup_dir,
            "PURGE_LOG": os.environ.get("PURGE_LOG", str(Path(backup_dir) / "purged_accounts.jsonl"))}


def jobs_here() -> bool:
    return os.environ.get("RUN_JOBS", "on").lower() not in ("off", "false", "0")


def run_jobs_once() -> None:
    admin = admin_url()
    passwords = login_passwords(admin)
    wait_for(admin)
    with psycopg.connect(admin, autocommit=True, **superuser_options()) as conn:
        migrate.rename_old_schema(conn)
    admin = as_owner(admin)
    env = {**_without_owner(), **jobs_env(admin, passwords, os.environ.get("BACKUP_DIR", "/backups"))}
    sys.exit(subprocess.run([sys.executable, "-m", "app.jobs.scheduler", "--once"], env=env).returncode)


def backup_before_updating(admin: str, backup_dir: str) -> None:
    """Stops the server with a plain reason, not a traceback, when the backup an update needs can't be made."""
    try:
        path, _, _ = backup.run_backup(admin, backup_dir)
    except (backup.BackupError, OSError, ValueError) as e:
        hint = (" The image's pg_dump can't back up a newer PostgreSQL than its own: see Own database in the docs."
                if "version mismatch" in str(e) else "")
        raise SystemExit(f"the backup before updating failed, so nothing was updated: {backup._scrub(str(e), admin)}.{hint}") from None
    print(f"before updating: backed up to {path}", flush=True)


def serve(split: bool = False) -> None:
    started = time.time()              # before the backup and migrations: see app/core/updates.py status()
    admin = admin_url()
    passwords = login_passwords(admin)
    wait_for(admin)
    backup_dir = os.environ.get("BACKUP_DIR", "/backups")
    with psycopg.connect(admin, autocommit=True, **superuser_options()) as conn:
        migrate.rename_old_schema(conn)          # before any backup, which dumps schema waterflow
    admin = as_owner(admin)

    def backup_first():
        backup_before_updating(admin, backup_dir)

    # A stop asked for during a restore or the migrations waits for them to end, so a short one isn't cut midway
    # (a long one still is, by the kill after the grace period: the restore then picks up on the next start).
    stop_asked = []
    signal.signal(signal.SIGTERM, lambda *_: stop_asked.append(True))
    signal.signal(signal.SIGINT, lambda *_: stop_asked.append(True))
    restored = restore.restore_if_requested(admin, backup_dir)
    if restored:
        print(f"restore from the web app: {restored}", flush=True)
    applied, setup_code = migrate.run(admin, passwords, before_migrating=backup_first)
    print(f"database ready ({len(applied)} migration(s) applied{': ' + ', '.join(applied) if applied else ''})",
          flush=True)
    if setup_code:
        print_setup_code(setup_code)
    if stop_asked:
        print("stopping, as asked while starting", flush=True)
        sys.exit(0)

    stop_read, stop_write = os.pipe()
    alive_read, alive_write = os.pipe()
    base = {**_without_owner(), "SERVER_STARTED_AT": str(started), "LAUNCHER_PID": str(os.getpid())}
    api_env = {**base, "DATABASE_URL": login_url(admin, "api_login", passwords["api_login"]),
               "AI_SECRET": ai_secret(admin_url())}
    port = os.environ.get("PORT", "8080")
    reload = ["--reload"] if os.environ.get("DEV_RELOAD") else []        # development only (scripts/dev.sh)
    if not reload:                       # a reloading API runs in a process of its own that doesn't get the pipes
        api_env |= {"STOP_FD": str(stop_write), "LAUNCHER_ALIVE_FD": str(alive_read)}
    children = [
        subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", port,
                          "--proxy-headers", "--forwarded-allow-ips", "*", *reload],
                         env=users.env_as(users.IDS.api, api_env) if split else api_env, pass_fds=(stop_write, alive_read),
                         preexec_fn=users.become(users.IDS.api, users.IDS.api_group, users.IDS.files) if split else None),
    ]
    if split:
        users.drop()
    os.close(stop_write)
    os.close(alive_read)
    if jobs_here():
        children.append(subprocess.Popen([sys.executable, "-m", "app.jobs.scheduler"],
                                         env={**base, **jobs_env(admin, passwords, backup_dir)}))
    else:
        print("RUN_JOBS=off: the daily jobs run elsewhere (python -m app.launch jobs)", flush=True)

    stop = lambda *_: let_go(children, alive_write)                          # noqa: E731
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if stop_asked:                       # asked between the check above and these
        stop()
    sys.exit(supervise(children, stop_read, alive_write))


_let_go: set[int] = set()


def let_go(children: list[subprocess.Popen], alive_write: int | None) -> None:
    """Stops the children: a signal to those running as this user, the closed pipe to the API when it runs as
    another (app/api/main.py watch_launcher)."""
    if alive_write is not None and alive_write not in _let_go:
        _let_go.add(alive_write)
        with contextlib.suppress(OSError):
            os.close(alive_write)
    for c in children:
        if c.poll() is None:
            with contextlib.suppress(PermissionError):
                c.terminate()


def supervise(children: list[subprocess.Popen], stop_read: int, alive_write: int | None = None) -> int:
    """Until a child stops, or the API asks through the pipe (a restore): then stops them all. Their first non-zero
    exit code, or 0."""
    while all(c.poll() is None for c in children):
        if select.select([stop_read], [], [], 1)[0] and os.read(stop_read, 1):
            break
    let_go(children, alive_write)
    for c in children:
        with contextlib.suppress(subprocess.TimeoutExpired):
            c.wait(timeout=20)
    return next((c.returncode for c in children if c.returncode), 0)


def main(argv: list[str]) -> None:
    hide_environment()
    how = users.plan(os.geteuid(), os.environ)
    if argv == ["secrets"]:
        make_postgres_password()
        if how == "split":
            users.prepare_as_root(SECRETS)
        return
    backups = Path(os.environ.get("BACKUP_DIR", "/backups"))
    if how == "split":
        users.prepare_as_root(SECRETS, backups, Path(os.environ.get("UPDATES_DIR", "/updates")))
    if how != "as_is":
        users.drop_keeping_root()
        if how == "one_user" or argv == ["jobs"]:
            users.drop()
    if how == "split":
        users.prepare_as_launcher(backups, Path(os.environ.get("PURGE_LOG") or backups / "purged_accounts.jsonl"))
    if argv == ["jobs"]:
        run_jobs_once()
    else:
        serve(split=how == "split")


if __name__ == "__main__":
    main(sys.argv[1:])
