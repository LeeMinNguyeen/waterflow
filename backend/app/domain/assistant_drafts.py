"""What the Assistant may prepare when asked to add something: drafts, never saved here.

Each draft is the body of an existing /v1 create route, so saving one goes through that route's own checks, and its id
makes saving it twice harmless. The model names accounts, categories and people; the ids come from the book, and every
read runs read only as the signed-in user. Amounts arrive as written, "12.50", and become whole minor units here."""
import json
import logging
import unicodedata
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.api.models import MAX_AMOUNT, CurrencyCode
from app.api.routes.v1.books import get_book
from app.core.db import user_session

log = logging.getLogger(__name__)

TIME_LIMIT = "10s"
NAMES_LISTED = 30
LIABILITIES = ("credit_card", "loan", "other_liability")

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


class Transaction(Arguments):
    type: Literal["expense", "income", "refund"]
    amount: Amount
    account: Words = Field(description="The account paid from or into")
    category: Words | None = Field(None, description="'Parent > Child', or a name alone")
    payee: Longer | None = None
    note: Longer | None = None
    date: Day | None = Field(None, description="Default: today")


class Transfer(Arguments):
    amount: Amount = Field(description="What leaves from_account")
    from_account: Words
    to_account: Words
    received: Amount | None = Field(None, description="What arrives, only when the two currencies differ")
    note: Longer | None = None
    date: Day | None = None


class Lending(Arguments):
    what: Literal["i_lent", "i_borrowed", "they_repaid_me", "i_repaid_them"]
    person: Words
    amount: Amount = Field(description="In the currency of the account")
    account: Words = Field(description="The account the money left or reached")
    in_their_currency: Amount | None = Field(None, description="Only when the person's currency differs from the account's")
    note: Longer | None = None
    date: Day | None = None


class Account(Arguments):
    name: Words
    kind: Literal["cash", "checking", "savings", "investment", "credit_card", "loan", "lent", "other_asset",
                  "other_liability"]
    currency: CurrencyCode | None = Field(None, description="Default: the book's")
    balance: Amount | None = Field(None, description="Now: what it holds, or what is owed on a card or loan")


class Person(Arguments):
    name: Words
    currency: CurrencyCode | None = None


class Book:
    def __init__(self, db: Session, book_id: UUID):
        self.db, self.id = db, book_id
        row = db.execute(text("select base_currency, (now() at time zone timezone)::date from books where id = :b"),
                         {"b": book_id}).first()
        self.currency, self.today = row
        self.units = dict(db.execute(text("select code, minor_unit from currencies")).all())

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

    def name_is_free(self, name: str, among: str) -> None:
        """among: 'accounts' or 'contacts'; a person and an account may share a name."""
        sql = {"accounts": "select name from accounts where book_id = :b and kind <> 'person'",
               "contacts": "select name from contacts where book_id = :b"}[among]
        if any(_same(r.name) == _same(name) for r in self.rows(sql)):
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


def _draft(create: str, body: dict, shows: dict) -> dict:
    return {"create": create, "body": {k: v for k, v in body.items() if v not in (None, "")},
            "shows": {k: v for k, v in shows.items() if v not in (None, "")}}


def _entry(account_id: UUID, amount: int) -> dict:
    return {"account_id": str(account_id), "amount": amount}


def transaction(book: Book, a: Transaction) -> list[dict]:
    account = book.account(a.account)
    amount = book.minor(a.amount, account.currency)
    category = a.category and book.category(a.category, "income" if a.type == "income" else "expense")
    on = (a.date or book.today).isoformat()
    body = {"id": str(uuid.uuid4()), "type": a.type, "occurred_on": on, "category_id": category and str(category.id),
            "payee": a.payee, "note": a.note,
            "entries": [_entry(account.id, -amount if a.type == "expense" else amount)]}
    return [_draft("transaction", body, {"type": a.type, "date": on, "amount": book.money(amount, account.currency),
                                         "account": account.name, "category": category and category.name, "payee": a.payee,
                                         "note": a.note})]


def _move(book: Book, out: tuple, into: tuple, other: str | None, note: str | None, on: date | None) -> dict:
    """out and into are (id, name, currency); `other` is what arrives when the currencies differ."""
    (from_id, from_name, from_currency, sent), (to_id, to_name, to_currency) = out, into
    if from_id == to_id:
        raise Refused("a transfer needs two different accounts")
    if (other is None) != (from_currency == to_currency):
        raise Refused(f"say what arrives in {to_currency}" if other is None else
                      "both accounts have the same currency: give one amount")
    received = sent if other is None else book.minor(other, to_currency)
    day = (on or book.today).isoformat()
    body = {"id": str(uuid.uuid4()), "type": "transfer", "occurred_on": day, "note": note,
            "entries": [_entry(from_id, -sent), _entry(to_id, received)]}
    return _draft("transaction", body, {
        "type": "transfer", "date": day, "amount": book.money(sent, from_currency), "account": from_name,
        "to_account": to_name, "amount_received": other and book.money(received, to_currency), "note": note})


def transfer(book: Book, a: Transfer) -> list[dict]:
    out, into = book.account(a.from_account), book.account(a.to_account)
    return [_move(book, (out.id, out.name, out.currency, book.minor(a.amount, out.currency)),
                  (into.id, into.name, into.currency), a.received, a.note, a.date)]


def lending(book: Book, a: Lending) -> list[dict]:
    account = book.account(a.account)
    amount = book.minor(a.amount, account.currency)
    steps, known = [], book.person(a.person)
    if known:
        their_id, name, currency = known
    else:
        if a.what in ("they_repaid_me", "i_repaid_them"):
            raise Refused(f"there is nobody called {a.person!r} in this book")
        steps = person(book, Person(name=a.person, currency=account.currency))
        their_id, name, currency = steps[0]["body"]["id"], a.person, account.currency
    mine, theirs = (account.id, account.name, account.currency), (their_id, name, currency)
    if a.what in ("i_lent", "i_repaid_them"):
        move = _move(book, (*mine, amount), theirs, a.in_their_currency, a.note, a.date)
    elif currency == account.currency:
        move = _move(book, (*theirs, amount), mine, a.in_their_currency, a.note, a.date)
    else:
        if a.in_their_currency is None:
            raise Refused(f"say how much that is in {currency}")
        move = _move(book, (*theirs, book.minor(a.in_their_currency, currency)), mine, a.amount, a.note, a.date)
    move["shows"] |= {"lending": a.what, "person": name}
    return [*steps, move]


def account(book: Book, a: Account) -> list[dict]:
    book.name_is_free(a.name, "accounts")
    currency = a.currency or book.currency
    if currency not in book.units:
        raise Refused(f"there is no currency {currency}")
    held = book.minor(a.balance, currency) if a.balance and Decimal(a.balance) else 0
    opening = -held if a.kind in LIABILITIES else held
    body = {"id": str(uuid.uuid4()), "name": a.name, "kind": a.kind, "currency": currency,
            "opening_balance": opening or None, "opened_on": book.today.isoformat()}
    return [_draft("account", body, {"name": a.name, "kind": a.kind, "currency": currency,
                                     "balance": book.money(opening, currency)})]


def person(book: Book, a: Person) -> list[dict]:
    book.name_is_free(a.name, "contacts")
    currency = a.currency or book.currency
    if currency not in book.units:
        raise Refused(f"there is no currency {currency}")
    return [_draft("contact", {"id": book.new_person_id(a.name, currency), "name": a.name, "currency": currency},
                   {"name": a.name, "currency": currency})]


TOOLS = {
    "draft_transaction": (Transaction, transaction, "Prepare an expense, income or refund for the user to save."),
    "draft_transfer": (Transfer, transfer, "Prepare a transfer between two of the book's accounts."),
    "draft_lending": (Lending, lending, "Prepare money lent, borrowed or paid back. A new person is added with it."),
    "draft_account": (Account, account, "Prepare a new account."),
    "draft_person": (Person, person, "Prepare a new person to lend to or borrow from."),
}


def definitions() -> list[dict]:
    """The tools as an OpenAI-compatible request names them."""
    out = []
    for name, (arguments, _, description) in TOOLS.items():
        schema = arguments.model_json_schema()
        schema.pop("title", None)
        out.append({"type": "function", "function": {"name": name, "description": description, "parameters": schema}})
    return out


def run(user_id: UUID, book_id: UUID, name: str, arguments: str) -> tuple[str, list[dict]]:
    """The answer for the model, and the drafts to save in order ([] when refused)."""
    def refused(why: str) -> tuple[str, list[dict]]:
        return json.dumps({"error": why}, ensure_ascii=False), []

    if name not in TOOLS:
        return refused("there is no such tool")
    kind, tool, _ = TOOLS[name]
    try:
        given = kind.model_validate_json(arguments or "{}")
    except ValidationError as e:
        wrong = [f"{'.'.join(map(str, x['loc'])) or 'arguments'}: {x['msg']}" for x in e.errors(include_input=False)]
        return refused("; ".join(wrong))
    try:
        with user_session(user_id) as db:
            db.execute(text("set transaction read only"))
            db.execute(text(f"set local statement_timeout = '{TIME_LIMIT}'"))
            if get_book(db, book_id).role == "viewer":
                return refused("this user can only read this book")
            steps = tool(Book(db, book_id), given)
    except HTTPException:
        return refused("this book can't be read")
    except Refused as e:
        return refused(str(e))
    except DBAPIError:
        log.exception("the %s tool failed", name)
        return refused("the query failed")
    return json.dumps({"saved": False, "drafted": [d["shows"] | {"new": d["create"]} for d in steps]},
                      ensure_ascii=False), steps
