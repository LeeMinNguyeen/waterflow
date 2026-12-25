"""What the Assistant may prepare when asked to add or edit something: drafts, never saved here, and never a delete.

Each draft is the body of an existing /v1 create or edit route, so saving one goes through that route's own checks, and its id
makes saving it twice harmless. The model names accounts, categories and people; the ids come from the book, and every
read runs read only as the signed-in user. Amounts arrive as written, "12.50", and become whole minor units here."""
import json
import logging
import uuid
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.models import CurrencyCode
from app.api.routes.v1.accounts import opening_balance_id
from app.api.routes.v1.books import get_book
from app.core.db import user_session
from app.domain import assistant_edits
from app.domain.assistant_book import Amount, Arguments, Book, Day, Longer, Refused, Words, draft, entry
from app.domain.assistant_tools import compact

log = logging.getLogger(__name__)

TIME_LIMIT = "10s"
LIABILITIES = ("credit_card", "loan", "other_liability")


class Transaction(Arguments):
    blank_clears = False
    type: Literal["expense", "income", "refund"]
    amount: Amount
    account: Words = Field(description="The account it was paid from (income: paid into), named as the user wrote it")
    category: Words | None = Field(None, description="The category that fits what was bought; if there is none so"
                                                    " called you get the list. Leave out if the user didn't say what")
    new_category: Words | None = Field(None, description="Only when no category in the list fits: a short name for a"
                                                        " new one, in the user's language")
    new_category_under: Words | None = Field(None, description="With new_category: the existing category it goes under")
    payee: Longer | None = Field(None, description="Who was paid, or who paid")
    note: Longer | None = None
    date: Day | None = Field(None, description="YYYY-MM-DD. Leave out for today")


class Transfer(Arguments):
    amount: Amount = Field(description="What leaves from_account")
    from_account: Words
    to_account: Words
    received: Amount | None = Field(None, description="What arrives, only when the two currencies differ")
    note: Longer | None = None
    date: Day | None = Field(None, description="YYYY-MM-DD. Leave out for today")


class Lending(Arguments):
    what: Literal["i_lent", "i_borrowed", "they_repaid_me", "i_repaid_them"] = Field(
        description="i_lent: the user gave them money. i_borrowed: they gave the user money. Or a repayment")
    person: Words
    amount: Amount = Field(description="In the currency of the account")
    account: Words = Field(description="The account the money left or reached")
    in_their_currency: Amount | None = Field(None, description="Only when the person's currency differs from the account's")
    note: Longer | None = None
    date: Day | None = Field(None, description="YYYY-MM-DD. Leave out for today")


class Account(Arguments):
    name: Words
    kind: Literal["cash", "checking", "savings", "investment", "credit_card", "loan", "lent", "other_asset",
                  "other_liability"]
    currency: CurrencyCode | None = Field(None, description="Default: the book's")
    balance: Amount | None = Field(None, description="Now: what it holds, or what is owed on a card or loan")


class Person(Arguments):
    name: Words
    currency: CurrencyCode | None = None


def _category(book: Book, a: Transaction) -> tuple[list[dict], str | None, str | None]:
    """The step that creates the category if it is a new one, then the category's id and name."""
    kind = "income" if a.type == "income" else "expense"
    if a.category and a.new_category:
        raise Refused("give category or new_category, not both")
    if a.category:
        try:
            found = book.category(a.category, kind)
        except Refused as e:
            raise Refused(f"{e}. Call draft_transaction again with the one that fits, or with new_category"
                          " if none does") from None
        return [], str(found.id), found.name
    if not a.new_category:
        return [], None, None
    if found := book.category_like(a.new_category, kind):
        return [], str(found.id), found.name
    under = a.new_category_under and book.category(a.new_category_under, kind)
    book.category_name_is_free(a.new_category, under and under.id)
    made = book.new_category_id(a.new_category, kind, under and under.id)
    body = {"id": made, "name": a.new_category, "kind": kind, "parent_id": under and str(under.id)}
    shows = {"name": a.new_category, "under": under and under.name, "kind": kind}
    return [draft("category", body, shows)], made, f"{under.name} > {a.new_category}" if under else a.new_category


def transaction(book: Book, a: Transaction) -> list[dict]:
    account = book.account(a.account, paid_with=True)
    amount = book.minor(a.amount, account.currency)
    steps, category_id, category_name = _category(book, a)
    on = (a.date or book.today).isoformat()
    note = a.note
    body = {"id": str(uuid.uuid4()), "type": a.type, "occurred_on": on, "category_id": category_id,
            "payee": a.payee, "note": note,
            "entries": [entry(account.id, -amount if a.type == "expense" else amount)]}
    return [*steps, draft("transaction", body, {"type": a.type, "date": on, "amount": book.money(amount, account.currency),
                                         "account": account.name, "category": category_name, "payee": a.payee,
                                         "note": note})]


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
            "entries": [entry(from_id, -sent), entry(to_id, received)]}
    return draft("transaction", body, {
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
    made, on = uuid.uuid4(), book.today.isoformat()
    shows = {"name": a.name, "kind": a.kind, "currency": currency, "balance": book.money(opening, currency)}
    steps = [draft("account", {"id": str(made), "name": a.name, "kind": a.kind, "currency": currency}, shows)]
    if opening:
        body = {"id": str(opening_balance_id(made)), "type": "opening_balance", "occurred_on": on,
                "entries": [entry(made, opening)]}
        steps.append(draft("transaction", body, {"type": "opening_balance", "date": on, "account": a.name,
                                                 "amount": book.money(opening, currency)}))
    return steps


def person(book: Book, a: Person) -> list[dict]:
    book.name_is_free(a.name, "contacts")
    currency = a.currency or book.currency
    if currency not in book.units:
        raise Refused(f"there is no currency {currency}")
    body = {"id": book.new_person_id(a.name, currency), "name": a.name, "currency": currency}
    return [draft("contact", body, {"name": a.name, "currency": currency})]


TOOLS = {
    "draft_transaction": (Transaction, transaction,
                          "Prepare ONE new expense, income or refund, only when the user asks to record it. Between the"
                          " user's own accounts use draft_transfer, with a person draft_lending, and to change a record"
                          " that exists draft_transaction_edit."),
    "draft_transfer": (Transfer, transfer,
                       "Prepare money moved between two of the book's own accounts, only when the user asks."),
    "draft_lending": (Lending, lending,
                      "Prepare money lent to, borrowed from, or repaid between the user and a person, only when the"
                      " user asks. A new person is added with it."),
    "draft_account": (Account, account, "Prepare a new account, only when the user asks."),
    "draft_person": (Person, person,
                     "Prepare a new person to lend to or borrow from, without any money, only when the user asks."),
    **assistant_edits.TOOLS,
}


def definitions() -> list[dict]:
    """The tools as an OpenAI-compatible request names them."""
    out = []
    for name, (arguments, _, description) in TOOLS.items():
        schema = compact(arguments.model_json_schema())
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
            book = Book(db, book_id)
            steps = tool(book, given)
    except HTTPException:
        return refused("this book can't be read")
    except Refused as e:
        return refused(str(e))
    except DBAPIError:
        log.exception("the %s tool failed", name)
        return refused("the query failed")
    drafted = [d["shows"] | {"new" if "create" in d else "edit": d.get("create") or d["update"]} for d in steps]
    return json.dumps({"saved": False, "drafted": drafted}, ensure_ascii=False), steps
