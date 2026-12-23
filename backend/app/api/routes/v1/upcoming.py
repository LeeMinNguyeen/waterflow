from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.routes.v1.accounts import ACCOUNT, Account
from app.api.routes.v1.books import get_book
from app.domain.upcoming import MAX_ROWS, upcoming

router = APIRouter()


class UpcomingItem(BaseModel):
    kind: Literal["recurring", "card", "loan"]
    recurring_id: UUID | None = None
    mode: Literal["auto", "remind"] | None = None
    type: Literal["expense", "income", "transfer"] | None = None
    account_id: UUID
    to_account_id: UUID | None = None
    account: str
    currency: str
    amount: int                          # positive: an item's amount or a reminder's estimate; what a bill still asks for
    name: str
    due_on: date
    overdue: bool


def book_upcoming(db: Session, book_id: UUID, days: int, max_rows: int = MAX_ROWS,
                  today: date | None = None) -> list[UpcomingItem]:
    today = today or db.execute(text("select (now() at time zone timezone)::date from books where id = :b"), {"b": book_id}).scalar()
    accounts = [Account(**r) for r in db.execute(text(
        ACCOUNT + " and a.archived_at is null and a.kind in ('credit_card', 'loan')"
        " and exists (select 1 from books where id = :book and archived_at is null) order by a.created_at"),
        {"book": book_id}).mappings()]
    return [UpcomingItem(**r) for r in upcoming(db, book_id, today, days, accounts, max_rows)]


@router.get("/books/{book_id}/upcoming")
def read_upcoming(book_id: UUID, days: int = Query(14, ge=1, le=400), db: Session = Depends(get_db)) -> list[UpcomingItem]:
    get_book(db, book_id)
    return book_upcoming(db, book_id, days)
