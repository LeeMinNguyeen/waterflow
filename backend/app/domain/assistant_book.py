"""What the drafting tools share: argument types, the book's names, money as written and the AI note."""
import re
import unicodedata
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.models import MAX_AMOUNT

NOTE_LIMIT = 500
SEPARATOR = " · "
# The note's last part on every record the Assistant adds or edits, in the asking user's language.
MARKS = {"en": {"added": "Added by AI for ", "edited": "Edited by AI for "},
         "vi": {"added": "AI thêm cho ", "edited": "AI sửa cho "}}
ALL_MARKS = tuple(m for by_language in MARKS.values() for m in by_language.values())
EDIT_MARKS = tuple(by_language["edited"] for by_language in MARKS.values())
# A mark and its username, then whatever a person typed after it.
MARKED = re.compile(f"({'|'.join(map(re.escape, ALL_MARKS))})([a-z0-9][a-z0-9_.]{{2,29}})(.*)", re.DOTALL)


def _looks(value: str) -> str:
    """As it reads: no invisible characters, one kind of space."""
    value = unicodedata.normalize("NFKC", value)
    return " ".join("".join(c for c in value if unicodedata.category(c) != "Cf").split()).casefold()


def _split(note: str) -> tuple[list[str], list[tuple[str, str]]]:
    """A note as the person's own parts and its marks, (mark, mark with username)."""
    own, marks = [], []
    for part in note.split(SEPARATOR) if note else []:
        found = MARKED.fullmatch(part)
        if found:
            marks.append((found[1], found[1] + found[2]))
            part = found[3].strip()
        if part:
            own.append(part)
    return own, marks
NAMES_LISTED = 30
Day = Annotated[date, Field(ge=date(1900, 1, 1), le=date(2200, 1, 1))]
PEOPLE = uuid.UUID("0c5b7a9e-3f21-4d6b-9a18-7e4f2c6d1b83")
# Controls and direction overrides: the database refuses NUL, and an override makes a confirmation read as another.
HIDDEN = {*map(chr, range(9)), *map(chr, range(11, 32)), *map(chr, range(127, 160)), *map(chr, range(0x202A, 0x202F)),
          *map(chr, range(0x2066, 0x206A))}


def _plain(value: str) -> str:
    if HIDDEN.intersection(value):
        raise ValueError("has control characters")
    return value


def _same(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100), AfterValidator(_plain)]
Longer = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(_plain)]
Amount = Annotated[str, Field(pattern=r"^[0-9]{1,16}(\.[0-9]{1,4})?$",
                              description="Digits, with '.' before decimals, no thousands separators: 45000 or 12.50")]


class Refused(Exception):
    """Said to the model, so it can ask the user instead of guessing."""


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Book:
    def __init__(self, db: Session, book_id: UUID):
        self.db, self.id = db, book_id
        row = db.execute(text("select base_currency, (now() at time zone timezone)::date from books where id = :b"),
                         {"b": book_id}).first()
        self.currency, self.today = row
        self.units = dict(db.execute(text("select code, minor_unit from currencies")).all())
        me = db.execute(text("select username, language from my_profile()")).first()
        self.username, self.marks = me.username, MARKS.get(me.language, MARKS["en"])

    def marked(self, what: str, written: str | None, kept: str | None = None) -> str:
        """written: the model's note, None to keep the record's own (kept). what: 'added' or 'edited'."""
        if written and any(_looks(mark) in _looks(written) for mark in ALL_MARKS):
            raise Refused("leave the AI mark out of the note: it is added for you")
        own, marks = _split(kept or "")
        if written is not None:
            own = [written] if written else []
        kept_marks = [whole for mark, whole in marks if mark not in EDIT_MARKS]
        note = SEPARATOR.join(own + kept_marks + [self.marks[what] + self.username])
        if len(note) > NOTE_LIMIT:
            raise Refused("the note is too long to add the AI mark: it needs to be shorter")
        return note

    def rows(self, sql: str, **params) -> list:
        return self.db.execute(text(sql), {"b": self.id, **params}).all()

    def minor(self, written: str, currency: str) -> int:
        unit = self.units.get(currency)
        if unit is None:
            raise Refused(f"there is no currency {currency}")
        # The digits as written, not the value: "45.000" in a currency without decimals means forty-five thousand.
        if len(written.partition(".")[2]) > unit:
            raise Refused(f"{currency} takes {unit} decimals: write {written!r} again without thousands separators")
        amount = int(Decimal(written).scaleb(unit))
        if not 0 < amount <= MAX_AMOUNT:
            raise Refused("the amount must be above zero and within what a book can hold")
        return amount

    def money(self, minor: int, currency: str) -> str:
        unit = self.units[currency]
        return f"{Decimal(minor).scaleb(-unit):,.{unit}f} {currency}"

    def account(self, name: str):
        rows = self.rows("select id, name, currency from accounts where book_id = :b and archived_at is null"
                         " and kind <> 'person' order by name")
        return _one(rows, name, "account")

    def category(self, name: str, kind: str):
        rows = self.rows("select c.id, case when p.id is null then c.name else p.name || ' > ' || c.name end as name,"
                         " c.name as short from categories c left join categories p on p.id = c.parent_id"
                         " where c.book_id = :b and c.kind = :k and c.archived_at is null order by 2", k=kind)
        return _one(rows, name, f"{kind} category")

    def person(self, name: str):
        rows = self.rows("select c.id, c.name, a.currency from contacts c join accounts a on a.id = c.id"
                         " where c.book_id = :b and c.archived_at is null")
        rows = [r for r in rows if r.name == name] or [r for r in rows if _same(r.name) == _same(name)]
        if len(rows) > 1:
            raise Refused(f"several people match, say which: {', '.join(r.name for r in rows)}")
        return rows[0] if rows else None

    def name_is_free(self, name: str, among: str, but: UUID | None = None) -> None:
        """among: 'accounts' or 'contacts'; a person and an account may share a name."""
        sql = {"accounts": "select id, name from accounts where book_id = :b and kind <> 'person'",
               "contacts": "select id, name from contacts where book_id = :b"}[among]
        if any(_same(r.name) == _same(name) and r.id != but for r in self.rows(sql)):
            raise Refused(f"there is already one called {name!r}")

    def new_person_id(self, name: str, currency: str) -> str:
        """The same for every draft of one new person, so their drafts save in any order; the currency is in it
        because a second create with an id keeps the first's currency."""
        key = f"{self.id}:{currency}:{_same(name)}"
        made, n = uuid.uuid5(PEOPLE, key), 0
        while self.rows("select 1 from contacts where book_id = :b and id = :i", i=made):  # a renamed person's
            made, n = uuid.uuid5(PEOPLE, f"{key}\x00{n}"), n + 1
        return str(made)


def _one(rows: list, name: str, what: str):
    wanted = _same(name)
    found = ([r for r in rows if r.name == name] or [r for r in rows if _same(r.name) == wanted]
             or [r for r in rows if _same(getattr(r, "short", r.name)) == wanted])
    if len(found) == 1:
        return found[0]
    listed = ", ".join(r.name for r in (found or rows)[:NAMES_LISTED])
    raise Refused(f"{'several match' if found else 'there is no'} {what} {name!r}; say which: {listed}")


def draft(kind: str, body: dict, shows: dict, edit_of: str | None = None) -> dict:
    """A create (edit_of None) or an edit of that record; an edit's body is the whole request, gaps and all."""
    shown = {k: v for k, v in shows.items() if v not in (None, "")}
    if edit_of:
        return {"update": kind, "id": edit_of, "body": body, "shows": shown}
    return {"create": kind, "body": {k: v for k, v in body.items() if v not in (None, "")}, "shows": shown}


def entry(account_id: UUID, amount: int) -> dict:
    return {"account_id": str(account_id), "amount": amount}
