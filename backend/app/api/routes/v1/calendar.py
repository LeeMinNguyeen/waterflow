"""A member's calendar link: the book's Upcoming as an iCalendar feed (RFC 5545) that calendar apps read without a
session. The token in the link is the key, so it's shown once, kept only as its SHA-256, and every way a link can
stop working answers the same 404."""
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.routes.v1.books import get_book
from app.api.routes.v1.upcoming import UpcomingItem, book_upcoming
from app.core import usage
from app.core.db import SessionLocal, user_session
from app.core.sign_in import RateLimit, new_token, token_hash

router = APIRouter()

# Calendar apps read every few hours; Google reads from a few shared addresses for all its users.
per_ip = RateLimit(60, 15 * 60)

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
DAYS_AHEAD = 365
DAYS_BACK = 31
MAX_EVENTS = 1000
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]")


class CalendarFeed(BaseModel):
    show_amounts: bool
    created_at: datetime
    last_read_at: datetime | None          # when a calendar app last read it, to the hour


class NewCalendarFeed(CalendarFeed):
    token: str
    path: str                              # the feed under this server's address; shown only now


class MakeFeed(BaseModel):
    show_amounts: bool | None = None       # none: as the link it replaces, else off


class ChangeFeed(BaseModel):
    show_amounts: bool


FEED = ("select show_amounts, created_at, last_read_at from calendar_feeds"
        " where book_id = :b and user_id = current_app_user()")


def _own_feed(db: Session, book_id: UUID):
    return db.execute(text(FEED), {"b": book_id}).mappings().first()


@router.get("/books/{book_id}/calendar-feed")
def read_feed(book_id: UUID, db: Session = Depends(get_db)) -> CalendarFeed | None:
    get_book(db, book_id)
    row = _own_feed(db, book_id)
    return CalendarFeed(**row) if row else None


@router.post("/books/{book_id}/calendar-feed", status_code=201)
def make_feed(book_id: UUID, body: MakeFeed, db: Session = Depends(get_db)) -> NewCalendarFeed:
    get_book(db, book_id)
    old = _own_feed(db, book_id)
    show = body.show_amounts if body.show_amounts is not None else bool(old and old["show_amounts"])
    db.execute(text("delete from calendar_feeds where book_id = :b and user_id = current_app_user()"), {"b": book_id})
    token, digest = new_token()
    row = db.execute(text("insert into calendar_feeds (book_id, user_id, token_sha256, show_amounts)"
                          " values (:b, current_app_user(), :h, :s) returning show_amounts, created_at, last_read_at"),
                     {"b": book_id, "h": digest, "s": show}).mappings().one()
    usage.count(db, "calendar_feed")
    db.commit()
    return NewCalendarFeed(**row, token=token, path=f"/v1/calendar/{token}.ics")


@router.patch("/books/{book_id}/calendar-feed")
def change_feed(book_id: UUID, body: ChangeFeed, db: Session = Depends(get_db)) -> CalendarFeed:
    get_book(db, book_id)
    row = db.execute(text("update calendar_feeds set show_amounts = :s where book_id = :b and user_id = current_app_user()"
                          " returning show_amounts, created_at, last_read_at"),
                     {"b": book_id, "s": body.show_amounts}).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    db.commit()
    return CalendarFeed(**row)


@router.delete("/books/{book_id}/calendar-feed", status_code=204)
def turn_off_feed(book_id: UUID, db: Session = Depends(get_db)) -> None:
    get_book(db, book_id)
    db.execute(text("delete from calendar_feeds where book_id = :b and user_id = current_app_user()"), {"b": book_id})
    db.commit()


def _text(value: str) -> str:
    value = CONTROL.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545 3.1: at most 75 octets a line, never inside a UTF-8 character."""
    parts, current, size = [], "", 0
    for ch in line:
        n = len(ch.encode())
        if size + n > 75:
            parts.append(current)
            current, size = " ", 1
        current, size = current + ch, size + n
    parts.append(current)
    return "\r\n".join(parts)


def _money(amount: int, minor_unit: int) -> str:
    return f"{Decimal(amount).scaleb(-minor_unit):,.{minor_unit}f}"


def _calendar(book_name: str, rows: list[UpcomingItem], minor_units: dict[str, int], show_amounts: bool) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Waterflow//Calendar link//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{_text(book_name)}", "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
             "X-PUBLISHED-TTL:PT6H"]
    for r in rows:
        summary = r.name
        if show_amounts:
            sign = "+" if r.type == "income" else ""
            summary += f" · {sign}{_money(r.amount, minor_units.get(r.currency, 0))} {r.currency}"
        summary = _text(summary)
        lines += ["BEGIN:VEVENT", f"UID:{r.kind}-{r.recurring_id or r.account_id}-{r.due_on:%Y%m%d}@waterflow",
                  f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{r.due_on:%Y%m%d}",
                  f"DTEND;VALUE=DATE:{r.due_on + timedelta(days=1):%Y%m%d}", f"SUMMARY:{summary}", "TRANSP:TRANSPARENT",
                  # An all-day event starts at midnight: 15 hours before is 9 in the morning the day before.
                  "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{summary}", "TRIGGER:-PT15H", "END:VALARM",
                  "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "".join(_fold(line) + "\r\n" for line in lines)


@router.get("/calendar/{token}.ics")
def read_calendar(token: str, request: Request) -> Response:
    if not per_ip.allow(f"calendar:{request.client.host if request.client else 'unknown'}"):
        raise HTTPException(429, "rate_limited")
    if not TOKEN.fullmatch(token):
        raise HTTPException(404, "not_found")
    with SessionLocal() as s, s.begin():
        feed = s.execute(text("select * from calendar_feed_reader(:h)"), {"h": token_hash(token)}).mappings().first()
    if feed is None:
        raise HTTPException(404, "not_found")
    with user_session(feed["user_id"]) as db:
        book = get_book(db, feed["book_id"])
        today: date = db.execute(text("select (now() at time zone :tz)::date"), {"tz": book.timezone}).scalar()
        rows = [r for r in book_upcoming(db, book.id, DAYS_AHEAD, MAX_EVENTS) if r.due_on >= today - timedelta(days=DAYS_BACK)]
        minor_units = {c: m for c, m in db.execute(text("select code, minor_unit from currencies"))}
    return Response(_calendar(book.name, rows, minor_units, feed["show_amounts"]), media_type="text/calendar; charset=utf-8")
