"""Saves one of the Assistant's drafts through the same routes as the forms, in a session that marks what it writes.

Each route commits, so a draft of two steps can stop halfway. Saving again finishes it: creates are idempotent, and an
edit is always a single step."""
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.routes.v1 import accounts, categories, contacts, transactions
from app.core.db import request_session

CREATE = {"transaction": (transactions.CreateTxn, transactions.create),
          "account": (accounts.CreateAccount, accounts.create_account),
          "contact": (contacts.CreateContact, contacts.create_contact),
          "category": (categories.CreateCategory, categories.create_category)}
UPDATE = {"transaction": (transactions.UpdateTxn, transactions.update),
          "account": (accounts.UpdateAccount, accounts.update_account),
          "contact": (contacts.UpdateContact, contacts.update_contact)}


def currencies(db: Session, steps: list[dict]) -> list[dict]:
    """The steps, each with its accounts' currencies now: an amount in minor units means nothing in another one."""
    used = [e["account_id"] for s in steps for e in s["body"].get("entries", [])]
    found = {str(i): c for i, c in db.execute(
        text("select id, currency from accounts where id = any (cast(:i as uuid[]))"), {"i": used})}
    return [s | {"currencies": {e["account_id"]: found[e["account_id"]] for e in s["body"].get("entries", [])
                                if e["account_id"] in found}} for s in steps]


def check_currencies(db: Session, steps: list[dict]) -> None:
    """Before the first step, so that a refused draft leaves nothing behind."""
    for step in steps:
        for account_id, currency in step["currencies"].items():
            now = db.execute(text("select currency from accounts where id = :i"), {"i": account_id}).scalar()
            if now != currency:
                raise HTTPException(409, "conflict")


def apply(db: Session, book_id: UUID, steps: list[dict]) -> None:
    """Each step through its route, which commits. `db` must be a session that marks what it writes."""
    for step in steps:
        try:
            if "create" in step:
                model, route = CREATE[step["create"]]
                route(book_id, body=model(**step["body"]), db=db)
            else:
                model, route = UPDATE[step["update"]]
                route(book_id, UUID(step["id"]), body=model(**step["body"]), db=db)
        except ValidationError:
            raise HTTPException(422, "invalid") from None


def records(steps: list[dict]) -> list[tuple[str, UUID]]:
    """The record each step makes or changes."""
    return [(s.get("create") or s["update"], UUID(s["id"] if "update" in s else s["body"]["id"])) for s in steps]


def save(user_id: UUID, book_id: UUID, chat_id: UUID, draft_id: UUID, auto: bool = False) -> None:
    """Nothing happens to a draft saved already. HTTPException, as the routes raise it, when it can't be saved."""
    with request_session(user_id, ai_save=True) as db:
        row = db.execute(text(
            "select d.steps, d.saved_at from ai_drafts d join ai_chats c on c.id = d.chat_id"
            " where d.id = :d and c.id = :c and c.book_id = :b and c.user_id = current_app_user()"),
            {"d": draft_id, "c": chat_id, "b": book_id}).first()
        if row is None:
            raise HTTPException(404, "not_found")
        if row.saved_at:
            return
        check_currencies(db, row.steps)
        apply(db, book_id, row.steps)
        db.execute(text("update ai_drafts set saved_at = now(), auto = :a where id = :d"), {"a": auto, "d": draft_id})
        db.commit()
