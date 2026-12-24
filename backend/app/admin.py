"""Commands for whoever runs the server, for when the web app can't help:

    docker compose exec waterflow python -m app.admin reset-password <username>
        A one-time reset link (24 hours) for any account that isn't disabled, the
        admin included. Like the admin's reset link: also turns their two-factor off.
    docker compose exec waterflow python -m app.admin make-admin <username>
        Makes that account the admin (for example after the admin left).
    docker compose exec waterflow python -m app.admin repurge
        After restoring a backup: purges again the accounts purged since it.

Runs as the database owner, so it needs no admin account.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import psycopg
from sqlalchemy import create_engine

from app.core.sign_in import new_token
from app.jobs import account_deletion
from app.launch import admin_url, login_passwords, login_url, owner_url

USAGE = __doc__


def _user(conn: psycopg.Connection, username: str):
    row = conn.execute("select id, deletion_requested_at is not null, disabled_at is not null from users"
                       " where username = lower(%s) and deleted_at is null", (username,)).fetchone()
    if not row:
        raise SystemExit(f"no account named {username!r}")
    return row


def reset_password(username: str) -> None:
    token, digest = new_token()
    with psycopg.connect(owner_url(admin_url())) as conn:
        user_id, _, disabled = _user(conn, username)
        if disabled:
            raise SystemExit(f"{username} is disabled, so a reset link wouldn't work: enable it first under "
                             "Settings > Server > People, or make it the admin (make-admin), which enables it")
        conn.execute("insert into password_resets (token_sha256, user_id, expires_at) values (%s, %s, %s)",
                     (digest, user_id, datetime.now(timezone.utc) + timedelta(hours=24)))
    print("Open this path on the server's address within 24 hours (for example https://money.example.com"
          f"/reset?token=...):\n\n    /reset?token={token}\n")


def make_admin(username: str) -> None:
    with psycopg.connect(owner_url(admin_url())) as conn:
        user_id, closing, _ = _user(conn, username)
        if closing:
            raise SystemExit(f"{username} is closing (deleted, can be restored within 30 days): an admin only once"
                             " they restore it")
        conn.execute("update users set is_admin = true, disabled_at = null where id = %s", (user_id,))
    print(f"{username} is now an admin")


def repurge() -> None:
    admin = admin_url()
    engine = create_engine(login_url(admin, "purge_login", login_passwords(admin)["purge_login"]))
    log = os.environ.get("PURGE_LOG", os.path.join(os.environ.get("BACKUP_DIR", "/backups"), "purged_accounts.jsonl"))
    print(f"re-deleted {account_deletion.repurge(engine, log)} accounts restored from backup")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["reset-password", username]:
            reset_password(username)
        case ["make-admin", username]:
            make_admin(username)
        case ["repurge"]:
            repurge()
        case _:
            raise SystemExit(USAGE)
