"""The shape rules (a transfer has two entries, an expense is negative) are checked by the database when the route
commits."""
import base64
import json
from dataclasses import replace
from datetime import date, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.models import MAX_AMOUNT, CurrencyCode
from app.api.routes.v1.books import get_book, require_role
from app.domain.transactions import Entry as EntryIn
from app.domain.transactions import TxnIn, create_transaction, delete_transaction, update_transaction
from app.core import usage

router = APIRouter(prefix="/books/{book_id}/transactions")

Type = Literal["expense", "income", "refund", "transfer", "opening_balance", "adjustment"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class Entry(BaseModel):
    account_id: UUID
    amount: int                                # signed, in the account's currency
    currency: str | None = None                # filled in on the way out


class NewEntry(Entry):
    # Bounded only on the way in: a larger amount saved before the bound can still be read, fixed and deleted.
    amount: Annotated[int, Field(ge=-MAX_AMOUNT, le=MAX_AMOUNT)]


class AccountBalance(BaseModel):
    account_id: UUID
    balance: int                               # in the account's currency


class Transaction(BaseModel):
    id: UUID
    type: Type
    occurred_on: date
    occurred_time: time
    posted_on: date | None = None              # a card purchase billed on the next statement: that statement's first day
    counted_on: date | None = None             # counted in the next month: its first day
    category_id: UUID | None
    payee: str | None
    note: str | None
    entries: list[Entry]
    version: int
    created_at: datetime
    modified_at: datetime
    created_by: str | None                     # username, or "Deleted user" (the app translates it)
    modified_by: str | None
    ai_added_for: str | None = None            # username: the Assistant added it for them, or last edited it
    ai_edited_for: str | None = None
    running_balance: int | None = None         # only when the list is filtered to one account
    balances_after: list[AccountBalance] | None = None  # only in the list
    recurring_id: UUID | None = None           # the recurring item this records a day of, and that day
    due_on: date | None = None


# book_people reads the whole book each time it's queried: read it once per query, not once per row.
PEOPLE = "people as materialized (select user_id, name from book_people where book_id = :b)"

SELECT = """
select t.id, t.type::text as type, t.occurred_on, t.occurred_time, t.posted_on, t.counted_on, t.category_id, t.payee, t.note, t.version, t.created_at, t.modified_at,
       t.recurring_id, t.due_on,
       (select p.name from people p where p.user_id = t.created_by) as created_by,
       (select p.name from people p where p.user_id = t.modified_by) as modified_by,
       (select p.name from people p where p.user_id = t.ai_added_for) as ai_added_for,
       (select p.name from people p where p.user_id = t.ai_edited_for) as ai_edited_for,
       coalesce((select jsonb_agg(jsonb_build_object('account_id', e.account_id, 'amount', e.amount, 'currency', a.currency)
                                  order by e.amount)
                   from entries e join accounts a on a.id = e.account_id where e.transaction_id = t.id), '[]') as entries
"""


def get_transaction(db: Session, book_id: UUID, txn_id: UUID) -> Transaction:
    row = db.execute(text("with " + PEOPLE + SELECT + " from transactions t where t.book_id = :b and t.id = :t"),
                     {"b": book_id, "t": txn_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    return Transaction(**row)


class Page(BaseModel):
    items: list[Transaction]
    next: str | None                           # pass as `after` for the next page


def _cursor(t: Transaction) -> str:
    raw = json.dumps([t.occurred_on.isoformat(), t.occurred_time.isoformat(), t.created_at.isoformat(), str(t.id)])
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _uncursor(c: str) -> tuple[date, time, datetime, UUID]:
    try:
        on, tm, at, i = json.loads(base64.urlsafe_b64decode(c.encode()))
        return date.fromisoformat(on), time.fromisoformat(tm), datetime.fromisoformat(at), UUID(i)
    except (ValueError, TypeError):
        raise HTTPException(422, "invalid") from None


class Filters(BaseModel):
    account_id: UUID | None = None
    category_id: UUID | None = None            # includes its sub-categories
    no_category: bool = False                  # without one: expenses, income and refunds, or any of the type asked
    type: Type | None = None
    date_from: date | None = None
    date_to: date | None = None
    q: str | None = None                       # in payee or note
    currencies: list[str] | None = None        # the amount's: the filtered account's side, else what left
    # Minor units of the filtered account's currency, else the only currency asked for, else the book's; each amount is
    # read in its own currency, without its sign.
    min: int | None = None
    max: int | None = None

    def params(self) -> dict:
        return {"acc": self.account_id, "cat": self.category_id, "no_cat": self.no_category, "type": self.type,
                "from": self.date_from, "to": self.date_to, "q": self.q.strip() if self.q and self.q.strip() else None,
                "cur": self.currencies, "min": self.min, "max": self.max}


def filters(
    account_id: UUID | None = None,
    category_id: UUID | Literal["none"] | None = None,
    type: Type | None = None,
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    q: Annotated[str | None, Query(max_length=100)] = None,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}(,[A-Z]{3}){0,19}$")] = None,
    min: Annotated[int | None, Query(ge=0, le=MAX_AMOUNT)] = None,
    max: Annotated[int | None, Query(ge=0, le=MAX_AMOUNT)] = None,
) -> Filters:
    none = category_id == "none"
    return Filters(account_id=account_id, category_id=None if none else category_id, no_category=none, type=type,
                   date_from=date_from, date_to=date_to, q=q, currencies=currency.split(",") if currency else None,
                   min=min, max=max)


FILTERS = """
   and (cast(:acc as uuid) is null or exists (select 1 from entries e where e.transaction_id = t.id and e.account_id = cast(:acc as uuid)))
   and (cast(:cat as uuid) is null or t.category_id in (select category_id from category_ancestors where ancestor_id = cast(:cat as uuid)))
   and (not cast(:no_cat as boolean)
        or (t.category_id is null and (cast(:type as text) is not null or t.type in ('expense', 'income', 'refund'))))
   and (cast(:type as text) is null or t.type = cast(:type as txn_type))
   and (cast(:from as date) is null or t.occurred_on >= cast(:from as date))
   and (cast(:to as date) is null or t.occurred_on <= cast(:to as date))
   and (cast(:q as text) is null
        or position(lower(cast(:q as text)) in lower(coalesce(t.payee, '') || ' ' || coalesce(t.note, ''))) > 0)
   and (cast(:cur as text[]) is null or exists (
        select 1 from entries e join accounts a on a.id = e.account_id
         where e.transaction_id = t.id and a.currency = any (cast(:cur as text[]))
           and case when cast(:acc as uuid) is not null then e.account_id = cast(:acc as uuid)
                    else t.type <> 'transfer' or e.amount < 0 end))
   and ((cast(:min as bigint) is null and cast(:max as bigint) is null)
        or (select abs(sum(e.amount * power(10::numeric, ref.minor_unit - c.minor_unit)))
              from entries e join accounts a on a.id = e.account_id join currencies c on c.code = a.currency,
                   (select minor_unit from currencies where code = coalesce(
                      (select currency from accounts where id = cast(:acc as uuid)),
                      case when cardinality(cast(:cur as text[])) = 1 then (cast(:cur as text[]))[1] end,
                      (select base_currency from books where id = :b))) ref
             where e.transaction_id = t.id
               and case when cast(:acc as uuid) is not null then e.account_id = cast(:acc as uuid)
                        else t.type <> 'transfer' or e.amount < 0 end)
           between coalesce(cast(:min as bigint), 0) and coalesce(cast(:max as bigint), 9223372036854775807))"""


@router.get("")
def list_transactions(
    book_id: UUID,
    f: Annotated[Filters, Depends(filters)],
    after: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    db: Session = Depends(get_db),
) -> Page:
    get_book(db, book_id)
    if after is None and f.model_dump(exclude={"account_id"}, exclude_defaults=True):
        usage.count(db, "filters")
        db.commit()
    c_on, c_tm, c_at, c_id = _uncursor(after) if after else (None, None, None, None)
    rows = db.execute(text("with " + PEOPLE + """,
page as (""" + SELECT + """
  from transactions t
 where t.book_id = :b""" + FILTERS + """
   and (cast(:c_on as date) is null
        or (t.occurred_on, t.occurred_time, t.created_at, t.id)
           < (cast(:c_on as date), cast(:c_tm as time), cast(:c_at as timestamptz), cast(:c_id as uuid)))
 order by t.occurred_on desc, t.occurred_time desc, t.created_at desc, t.id desc
 limit :n),
running as (
  select e.transaction_id, e.account_id,
         sum(e.amount) over (partition by e.account_id
                             order by t2.occurred_on, t2.occurred_time, t2.created_at, t2.id) as balance
    from entries e join transactions t2 on t2.id = e.transaction_id
   where e.account_id in (select pe.account_id from entries pe where pe.transaction_id in (select id from page))),
after as (
  select r.transaction_id,
         jsonb_agg(jsonb_build_object('account_id', r.account_id, 'balance', r.balance) order by r.account_id) as balances_after
    from running r
   where r.transaction_id in (select id from page)
   group by r.transaction_id)
select page.*, coalesce(after.balances_after, '[]') as balances_after
  from page left join after on after.transaction_id = page.id
 order by page.occurred_on desc, page.occurred_time desc, page.created_at desc, page.id desc"""),
                      {"b": book_id, **f.params(), "c_on": c_on, "c_tm": c_tm, "c_at": c_at, "c_id": c_id,
                       "n": limit + 1}).mappings().all()
    items = [Transaction(**r) for r in rows[:limit]]
    if f.account_id is not None:
        for t in items:
            t.running_balance = next((b.balance for b in t.balances_after if b.account_id == f.account_id), None)
    return Page(items=items, next=_cursor(items[-1]) if len(rows) > limit else None)


class TxnBody(BaseModel):
    type: Type
    occurred_on: date
    occurred_time: time | None = None          # none: 00:00 on a new one, unchanged on an edit
    posted_on: date | None = None              # left out: the purchase is billed by its date
    counted_on: date | None = None             # left out: it counts in the month of its date
    entries: list[NewEntry] = Field(min_length=1, max_length=2)
    category_id: UUID | None = None
    payee: Text | None = None
    note: Text | None = None

    def to_domain(self, txn_id: UUID, book_id: UUID) -> TxnIn:
        return TxnIn(id=txn_id, book_id=book_id, type=self.type, occurred_on=self.occurred_on, occurred_time=self.occurred_time,
                     posted_on=self.posted_on, counted_on=self.counted_on,
                     entries=[EntryIn(e.account_id, e.amount) for e in self.entries],
                     category_id=self.category_id, payee=self.payee or None, note=self.note or None)


class Repeat(BaseModel):
    id: UUID                                   # the new recurring item's, generated by the client
    mode: Literal["auto", "remind"]
    every: Annotated[int, Field(ge=1, le=366)]
    unit: Literal["day", "week", "month", "year"]
    ends_on: date | None = None


class CreateTxn(TxnBody):
    id: UUID                                   # generated by the client when the user taps Save
    repeat: Repeat | None = None               # also make a recurring item from it, with this as its first day

    @model_validator(mode="after")
    def _repeats_simply(self):
        if self.repeat is not None and not (
                (self.type in ("expense", "income") and len(self.entries) == 1)
                or (self.type == "transfer" and len(self.entries) == 2)):
            raise ValueError("only a plain expense, income or transfer can repeat")
        return self

    def item(self):
        from app.api.routes.v1.recurring import CreateItem
        out = min(self.entries, key=lambda e: e.amount)
        into = max(self.entries, key=lambda e: e.amount) if self.type == "transfer" else None
        try:
            return CreateItem(id=self.repeat.id, type=self.type, account_id=out.account_id,
                              to_account_id=into and into.account_id, amount=abs(out.amount), category_id=self.category_id,
                              payee=self.payee or None, note=self.note or None, count_next_month=self.counted_on is not None,
                              mode=self.repeat.mode, every=self.repeat.every, unit=self.repeat.unit,
                              starts_on=self.occurred_on, ends_on=self.repeat.ends_on)
        except ValidationError:
            raise HTTPException(422, "invalid") from None


def _on_a_card_with_statements(db: Session, book_id: UUID, body: TxnBody) -> None:
    """The database checks the rest: an expense, posted within a month after its date."""
    if body.posted_on and not db.execute(text(
            "select 1 from accounts where id = :a and book_id = :b and kind = 'credit_card' and statement_day is not null"),
            {"a": body.entries[0].account_id, "b": book_id}).first():
        raise HTTPException(422, "invalid")


@router.post("", status_code=201)
def create(book_id: UUID, body: CreateTxn, db: Session = Depends(get_db)) -> Transaction:
    require_role(get_book(db, book_id), "owner", "editor")
    _on_a_card_with_statements(db, book_id, body)
    txn = body.to_domain(body.id, book_id)
    saved = create_transaction(db, replace(txn, recurring_id=body.repeat.id, due_on=body.occurred_on) if body.repeat else txn)
    if body.repeat and saved:
        from app.api.routes.v1.recurring import insert_item
        insert_item(db, book_id, body.item())
    usage.count(db, f"transaction_{body.type}" if body.type in ("expense", "income", "transfer", "refund") else "transaction_other")
    if body.posted_on:
        usage.count(db, "next_statement")
    if body.counted_on:
        usage.count(db, "next_month")
    db.commit()
    return get_transaction(db, book_id, body.id)


class Suggestion(BaseModel):
    account_id: UUID
    category_id: UUID | None
    payee: str | None


SUGGEST = """
select e.account_id, t.category_id, t.payee
  from transactions t join entries e on e.transaction_id = t.id join books b on b.id = t.book_id
 where t.book_id = :b and t.type = cast(:ty as txn_type) and t.created_by = current_app_user()
   and t.occurred_on >= (now() at time zone b.timezone)::date - 90
   and abs(e.amount) between :lo and :hi
   and (cast(:cur as text) is null or e.account_id in (select id from accounts where book_id = :b and currency = :cur))
   and (select count(*) from entries x where x.transaction_id = t.id) = 1
 order by t.occurred_on desc, t.occurred_time desc, t.created_at desc
 limit 3"""


@router.get("/suggest")
def suggest(book_id: UUID, type: Literal["expense", "income"], amount: Annotated[int, Query(gt=0)],
            currency: CurrencyCode | None = None, db: Session = Depends(get_db)) -> Suggestion | None:
    """From this user's own transactions of the type, within 10 % of the amount, in the last 90 days: what makes up at
    least 2 of the last 3, or null."""
    get_book(db, book_id)
    rows = [tuple(r) for r in db.execute(text(SUGGEST), {"b": book_id, "ty": type, "lo": amount * 9 // 10,
                                                          "hi": amount * 11 // 10, "cur": currency}).all()]
    best = max(set(rows), key=rows.count, default=None)
    if best is None or rows.count(best) < 2:
        return None
    return Suggestion(account_id=best[0], category_id=best[1], payee=best[2])


class Usual(BaseModel):
    account_id: UUID
    category_id: UUID | None
    payee: str | None
    amount: int                                # in the account's currency, above zero
    count: int
    last_on: date


USUAL = """
select e.account_id, t.category_id, t.payee, abs(e.amount) as amount, count(*)::int as count, max(t.occurred_on) as last_on
  from transactions t join entries e on e.transaction_id = t.id join books b on b.id = t.book_id
  join accounts a on a.id = e.account_id left join categories c on c.id = t.category_id
 where t.book_id = :b and t.type = cast(:ty as txn_type) and t.created_by = current_app_user()
   and t.occurred_on >= (now() at time zone b.timezone)::date - 60
   and a.archived_at is null and c.archived_at is null
 group by e.account_id, t.category_id, t.payee, abs(e.amount)
having count(*) >= 3
 order by count(*) desc, max(t.occurred_on) desc, max(t.created_at) desc
 limit 5"""


@router.get("/usual")
def usual(book_id: UUID, type: Literal["expense", "income"], db: Session = Depends(get_db)) -> list[Usual]:
    """This user's own transactions of the type repeated at least 3 times in the last 60 days, the most frequent first."""
    get_book(db, book_id)
    return [Usual(**r) for r in db.execute(text(USUAL), {"b": book_id, "ty": type}).mappings()]


class Deleted(BaseModel):
    id: UUID
    type: Type
    occurred_on: date
    occurred_time: time | None
    category_id: UUID | None
    payee: str | None
    entries: list[Entry]                       # as last saved
    deleted_at: datetime
    deleted_by: str | None


@router.get("/deleted")
def deleted(book_id: UUID, db: Session = Depends(get_db)) -> list[Deleted]:
    """Deleted in the last 30 days and not brought back, the latest deleted first."""
    get_book(db, book_id)
    rows = db.execute(text("with " + PEOPLE + """
select h.transaction_id as id, h.changed_at as deleted_at,
       (select p.name from people p where p.user_id = h.changed_by) as deleted_by, s.snapshot
  from (select distinct on (transaction_id) * from transaction_history
         where book_id = :b and action = 'deleted' order by transaction_id, version desc, id desc) h
  join lateral (select x.snapshot from transaction_history x
                 where x.book_id = h.book_id and x.transaction_id = h.transaction_id and x.action <> 'deleted' and x.version = h.version
                   and (x.snapshot->>'created_at')::timestamptz = (h.snapshot->>'created_at')::timestamptz
                 order by x.id desc limit 1) s on true
 where h.changed_at > now() - interval '30 days'
   and not exists (select 1 from transactions t where t.id = h.transaction_id)"""), {"b": book_id}).mappings().all()
    out = [Deleted(id=r["id"], deleted_at=r["deleted_at"], deleted_by=r["deleted_by"], type=r["snapshot"]["type"],
                   occurred_on=r["snapshot"]["occurred_on"], occurred_time=r["snapshot"].get("occurred_time"),
                   category_id=r["snapshot"].get("category_id"), payee=r["snapshot"].get("payee"),
                   entries=r["snapshot"].get("entries") or []) for r in rows]
    return sorted(out, key=lambda d: d.deleted_at, reverse=True)


@router.post("/{txn_id}/restore")
def restore(book_id: UUID, txn_id: UUID, db: Session = Depends(get_db)) -> Transaction:
    require_role(get_book(db, book_id), "owner", "editor")
    db.execute(text("select restore_transaction(:b, :t)"), {"b": book_id, "t": txn_id})
    usage.count(db, "transaction_restore")
    db.commit()
    return get_transaction(db, book_id, txn_id)


class Summary(BaseModel):
    count: int
    spent: int                                 # in the book's currency: expenses minus refunds
    income: int
    net: int
    not_converted: int                         # transactions left out of the sums for want of a rate


@router.get("/summary")
def summary(book_id: UUID, f: Annotated[Filters, Depends(filters)], db: Session = Depends(get_db)) -> Summary:
    get_book(db, book_id)
    r = db.execute(text("""
with m as (select t.id, t.type, t.occurred_on from transactions t where t.book_id = :b""" + FILTERS + """),
     x as (select m.id, m.type, convert_minor(:b, e.amount, a.currency, bk.base_currency, m.occurred_on) as base
             from m join entries e on e.transaction_id = m.id join accounts a on a.id = e.account_id
             join books bk on bk.id = :b
            where m.type in ('expense', 'refund', 'income') and (cast(:acc as uuid) is null or e.account_id = cast(:acc as uuid)))
select (select count(*) from m)::int as count,
       coalesce(-sum(base) filter (where type in ('expense', 'refund')), 0)::bigint as spent,
       coalesce(sum(base) filter (where type = 'income'), 0)::bigint as income,
       count(distinct id) filter (where base is null)::int as not_converted
  from x"""), {"b": book_id, **f.params()}).mappings().one()
    return Summary(**r, net=r["income"] - r["spent"])


@router.get("/{txn_id}")
def read(book_id: UUID, txn_id: UUID, db: Session = Depends(get_db)) -> Transaction:
    get_book(db, book_id)
    return get_transaction(db, book_id, txn_id)


class UpdateTxn(TxnBody):
    version: int


def _not_in_another_book(db: Session, book_id: UUID, txn_id: UUID) -> None:
    """404 for a transaction in another of the user's books; one deleted meanwhile stays a 409 conflict."""
    if db.execute(text("select book_id <> :b from transactions where id = :i"), {"b": book_id, "i": txn_id}).scalar():
        raise HTTPException(404, "not_found")


@router.put("/{txn_id}")
def update(book_id: UUID, txn_id: UUID, body: UpdateTxn, db: Session = Depends(get_db)) -> Transaction:
    """Replaces the whole transaction (header and entries)."""
    require_role(get_book(db, book_id), "owner", "editor")
    _not_in_another_book(db, book_id, txn_id)
    _on_a_card_with_statements(db, book_id, body)
    update_transaction(db, body.to_domain(txn_id, book_id), body.version)
    usage.count(db, "transaction_edit")
    db.commit()
    return get_transaction(db, book_id, txn_id)


@router.delete("/{txn_id}", status_code=204)
def delete(book_id: UUID, txn_id: UUID, version: int, db: Session = Depends(get_db)) -> Response:
    require_role(get_book(db, book_id), "owner", "editor")
    _not_in_another_book(db, book_id, txn_id)
    delete_transaction(db, book_id, txn_id, version)
    usage.count(db, "transaction_delete")
    db.commit()
    return Response(status_code=204)


class HistoryEntry(BaseModel):
    version: int
    action: Literal["created", "edited", "deleted", "restored"]
    changed_at: datetime
    changed_by: str | None                     # username, or "Deleted user"
    type: Type
    occurred_on: date
    occurred_time: time | None                 # none: saved before times were kept
    posted_on: date | None = None
    counted_on: date | None = None
    category_id: UUID | None
    payee: str | None
    note: str | None
    entries: list[Entry] | None                # not recorded on a delete


@router.get("/{txn_id}/history")
def history(book_id: UUID, txn_id: UUID, db: Session = Depends(get_db)) -> list[HistoryEntry]:
    """Every saved version, oldest first; kept after the transaction is deleted."""
    get_book(db, book_id)
    rows = db.execute(text(
        "with " + PEOPLE + " select h.version, h.action, h.changed_at, h.snapshot,"
        "       (select p.name from people p where p.user_id = h.changed_by) as changed_by"
        "  from transaction_history h where h.book_id = :b and h.transaction_id = :t order by h.id"),
        {"b": book_id, "t": txn_id}).mappings().all()
    if not rows:
        raise HTTPException(404, "not_found")
    return [HistoryEntry(version=r["version"], action=r["action"], changed_at=r["changed_at"], changed_by=r["changed_by"],
                         type=r["snapshot"]["type"], occurred_on=r["snapshot"]["occurred_on"],
                         occurred_time=r["snapshot"].get("occurred_time"), posted_on=r["snapshot"].get("posted_on"),
                         counted_on=r["snapshot"].get("counted_on"),
                         category_id=r["snapshot"].get("category_id"), payee=r["snapshot"].get("payee"),
                         note=r["snapshot"].get("note"), entries=r["snapshot"].get("entries")) for r in rows]
