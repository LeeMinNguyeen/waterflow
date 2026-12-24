"""The changes waiting for the signed-in user: list, save, discard."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.auth import current_user
from app.domain import assistant_save, mcp_changes

router = APIRouter(prefix="/me/mcp/changes")


class Record(BaseModel):
    type: str               # transaction, account, contact or category
    id: UUID


class Change(BaseModel):
    id: UUID
    book_id: UUID
    book: str
    app: str
    created_at: datetime
    saved_at: datetime | None
    can_save: bool          # false: the user can only view the book now
    steps: list[dict]       # what each step would save, as shown to the user
    records: list[Record]


@router.get("")
def waiting(db: Session = Depends(get_db)) -> list[Change]:
    """Those not saved yet, and the saved ones for as long as they're kept."""
    rows = db.execute(text(
        "select d.id, d.book_id, b.name as book, c.client_name as app, d.created_at, d.saved_at, d.steps,"
        " can_write_book(d.book_id) as can_save from mcp_drafts d join books b on b.id = d.book_id"
        f" join mcp_connections c on c.id = d.connection_id where d.{mcp_changes.KEPT}"
        " order by d.created_at desc, d.id")).mappings().all()
    return [Change(**{**r, "steps": [s["shows"] for s in r["steps"]],
                      "records": [Record(type=t, id=i) for t, i in assistant_save.records(r["steps"])]}) for r in rows]


@router.post("/{draft_id}/save", status_code=204)
def save(draft_id: UUID, user_id: UUID = Depends(current_user)) -> Response:
    mcp_changes.save(user_id, draft_id)
    return Response(status_code=204)


@router.delete("/{draft_id}", status_code=204)
def discard(draft_id: UUID, db: Session = Depends(get_db)) -> Response:
    if db.execute(text("delete from mcp_drafts where id = :d and saved_at is null"), {"d": draft_id}).rowcount == 0:
        raise HTTPException(404, "not_found")
    db.commit()
    return Response(status_code=204)
