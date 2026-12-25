"""Changes a connected AI app prepares and its user saves. The app can't save one."""
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from app.core.db import request_session, user_session
from app.domain import assistant_drafts, assistant_save

WAITING = 50            # a connection
KEPT = "created_at > now() - interval '7 days'"
TOOLS = assistant_drafts.TOOLS


def _content(steps: list[dict]) -> str:
    """What makes two drafts the same change: all of it but the ids made for new records, and whether the category
    still had to be made."""
    steps = [s for s in steps if s.get("create") != "category"]
    content = json.dumps([[s["shows"], s["currencies"], s.get("id"),
                           s["body"] if "update" in s else {k: v for k, v in s["body"].items() if k != "id"}]
                          for s in steps], sort_keys=True)
    for i, step in enumerate(s for s in steps if "create" in s):
        content = content.replace(step["body"]["id"], f"new {i}")
    return content


def prepare(user_id: UUID, connection_id: UUID, book_id: UUID, name: str, arguments: str) -> tuple[dict, UUID | None]:
    """What to tell the app, and the waiting change's id (None: refused). One already waiting with the same content
    is returned again, so a retried call doesn't add a second."""
    answer, steps = assistant_drafts.run(user_id, book_id, name, arguments)
    if not steps:
        return json.loads(answer), None
    answer = json.loads(answer)
    with user_session(user_id) as db:
        steps = assistant_save.currencies(db, steps)
        waiting = db.execute(text(
            f"select id, book_id, steps from mcp_drafts where connection_id = :c and saved_at is null and {KEPT}"),
            {"c": connection_id}).all()
        same = next((w.id for w in waiting if w.book_id == book_id and _content(w.steps) == _content(steps)), None)
        if same is not None:
            answer |= {"already_waiting": "nothing was added, this change waits already;"
                                          " a second identical record needs a different note"}
        else:
            if len(waiting) >= WAITING:
                return {"error": "too many changes are waiting: the user has to save or discard some first"}, None
            same = db.execute(text(
                "insert into mcp_drafts (connection_id, user_id, book_id, steps)"
                " values (:c, :u, :b, cast(:s as jsonb)) returning id"),
                {"c": connection_id, "u": user_id, "b": book_id,
                 "s": json.dumps(steps, ensure_ascii=False)}).scalar()
    return answer, same


def save(user_id: UUID, draft_id: UUID) -> None:
    """Nothing happens to one saved already. HTTPException, as the routes raise it, when it can't be saved."""
    with request_session(user_id, ai_save=True) as db:
        row = db.execute(text(f"select book_id, steps, saved_at from mcp_drafts where id = :d and {KEPT}"),
                         {"d": draft_id}).first()
        if row is None:
            raise HTTPException(404, "not_found")
        if row.saved_at:
            return
        if not db.execute(text("select mcp_on()")).scalar():
            raise HTTPException(409, "mcp_off")
        assistant_save.check_currencies(db, row.steps)
        assistant_save.apply(db, row.book_id, row.steps[:-1])
        # Marked in the transaction that the last step's route commits: a second save, a discard or a withdrawn
        # permission waits for it, and a failure leaves the change waiting.
        claimed = db.execute(text("update mcp_drafts set saved_at = now() where id = :d and saved_at is null"),
                             {"d": draft_id}).rowcount
        if not claimed:
            if db.execute(text("select 1 from mcp_drafts where id = :d"), {"d": draft_id}).first():
                return
            raise HTTPException(404, "not_found")
        assistant_save.apply(db, row.book_id, row.steps[-1:])
        db.commit()
