"""What the Assistant may read of a book: a fixed list of tools, never SQL from the model.

Each call runs in its own read-only transaction as the signed-in user, so row-level security applies and nothing can be
written. The server chooses the book. The database does the arithmetic and amounts come formatted with their currency,
so the model has nothing to add up. Card and account last digits are never selected.

Payees, notes and names are what members typed: to the model they are data, whatever they say."""
import json
import logging
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.api.routes.v1.upcoming import book_upcoming
from app.core.db import user_session
from app.domain.dashboard import dashboard

log = logging.getLogger(__name__)

MAX_TRANSACTIONS = 200
MAX_GROUPS = 50

Day = Annotated[date, Field(ge=date(1900, 1, 1), le=date(2200, 1, 1))]
Words = Annotated[str, Field(min_length=1, max_length=100)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Period(Arguments):
    date_from: Day = Field(alias="from", description="First day, YYYY-MM-DD")
    date_to: Day = Field(alias="to", description="Last day, YYYY-MM-DD")

    @model_validator(mode="after")
    def in_order(self):
        if self.date_to < self.date_from:
            raise ValueError("'to' is before 'from'")
        return self


class Spending(Period):
    by: Literal["category", "payee"]


class Transactions(Arguments):
    date_from: Day | None = Field(None, alias="from", description="First day, YYYY-MM-DD")
    date_to: Day | None = Field(None, alias="to", description="Last day, YYYY-MM-DD")
    type: Literal["expense", "income", "refund", "transfer"] | None = None
    category: Words | None = Field(None, description="A category's name; its sub-categories are included")
    account: Words | None = Field(None, description="An account's name")
    search: Words | None = Field(None, description="Text in the payee or note")
    order: Literal["newest", "largest"] = "newest"
    limit: int = Field(50, ge=1, le=MAX_TRANSACTIONS)


class Upcoming(Arguments):
    days: int = Field(30, ge=1, le=400, description="How far ahead")


class Nothing(Arguments):
    pass


class Money:
    def __init__(self, db: Session, base: str):
        self.base = base
        self._units = dict(db.execute(text("select code, minor_unit from currencies")).all())

    def __call__(self, minor: int | None, currency: str | None = None) -> str | None:
        if minor is None:
            return None
        currency = currency or self.base
        unit = self._units[currency]
        return f"{Decimal(minor).scaleb(-unit):,.{unit}f} {currency}"


def _rows(db: Session, sql: str, **params) -> list[dict]:
    return [dict(r) for r in db.execute(text(sql), params).mappings()]


def _previous(start: date, end: date) -> tuple[date, date]:
    """As many whole months before whole months, else as many days before."""
    after = end + timedelta(days=1)
    if start.day == 1 and after.day == 1:
        months = (after.year - start.year) * 12 + after.month - start.month
        m = start.year * 12 + start.month - 1 - months
        return date(m // 12, m % 12 + 1, 1), start - timedelta(days=1)
    return start - (after - start), start - timedelta(days=1)


# Months count as on the Overview: a transaction counted in the next month belongs there (counts_on), and it is at
# most 31 days after its date, which lets the index on occurred_on narrow the read.
IN_PERIOD = ("x.book_id = :b and x.occurred_on between cast(:from as date) - 31 and cast(:to as date)"
             " and x.counts_on between :from and :to")


def totals(db: Session, book_id: UUID, money: Money, a: Period) -> dict:
    before = _previous(a.date_from, a.date_to)
    sql = ("select coalesce(-sum(x.base_amount) filter (where x.type in ('expense', 'refund')), 0)::bigint as spent,"
           " coalesce(sum(x.base_amount) filter (where x.type = 'income'), 0)::bigint as income,"
           " coalesce(sum(x.base_amount), 0)::bigint as saved,"
           " count(*) filter (where x.base_amount is null) as not_converted"
           " from book_txn_amounts x where " + IN_PERIOD)
    both = []
    for start, end in ((a.date_from, a.date_to), before):
        row = _rows(db, sql, b=book_id, **{"from": start, "to": end})[0]
        both.append((row, {"from": start, "to": end, "spent": money(row["spent"]), "income": money(row["income"]),
                           "income_minus_spent": money(row["saved"]),
                           "left_out_for_lack_of_a_rate": row["not_converted"]}))
    change = db.execute(text("select cast(:a as bigint) - cast(:b as bigint)"),
                        {"a": both[0][0]["spent"], "b": both[1][0]["spent"]}).scalar()
    return {"period": both[0][1], "period_before": both[1][1], "change_in_spending": money(change)}


BY = {
    "category": ("coalesce(case when p.id is null then c.name else p.name || ' > ' || c.name end, 'No category')",
                 "left join categories c on c.id = x.category_id left join categories p on p.id = c.parent_id",
                 "x.category_id, p.id, p.name, c.name"),
    "payee": ("coalesce(max(btrim(t.payee)), 'No payee')",
              "join transactions t on t.id = x.transaction_id",
              "lower(nullif(btrim(t.payee), ''))"),
}


def spending(db: Session, book_id: UUID, money: Money, a: Spending) -> dict:
    name, join, group = BY[a.by]
    rows = _rows(db, f"""
        with g as (
          select {name} as name, coalesce(-sum(x.base_amount), 0)::bigint as spent, count(*) as entries,
                 count(*) filter (where x.base_amount is null) as not_converted
            from book_txn_amounts x {join}
           where {IN_PERIOD} and x.type in ('expense', 'refund')
           group by {group}
        )
        select name, spent, entries, count(*) over () as groups, (sum(spent) over ())::bigint as total,
               (sum(not_converted) over ())::bigint as not_converted
          from g order by spent desc, name limit :n""",
        b=book_id, n=MAX_GROUPS, **{"from": a.date_from, "to": a.date_to})
    first = rows[0] if rows else {"total": 0, "not_converted": 0, "groups": 0}
    return {"from": a.date_from, "to": a.date_to, "by": a.by, "total_spent": money(first["total"]),
            "groups": [{a.by: r["name"], "spent": money(r["spent"]), "transactions": r["entries"]} for r in rows],
            "groups_not_listed": first["groups"] - len(rows),
            "left_out_for_lack_of_a_rate": first["not_converted"]}


# amount and currency: of the entry that left for a transfer, else of the transaction's one entry.
MATCHING = """
with m as (
  select t.id, t.occurred_on, t.occurred_time, t.created_at, t.type::text as type, t.counted_on, t.payee, t.note,
         c.name as category, a.name as account, ta.name as to_account, e.amount, a.currency,
         convert_minor(t.book_id, e.amount, a.currency, bk.base_currency, t.occurred_on) as base_amount
    from transactions t
    join books bk on bk.id = t.book_id
    join lateral (select * from entries x where x.transaction_id = t.id order by x.amount limit 1) e on true
    join accounts a on a.id = e.account_id
    left join lateral (select * from entries x where x.transaction_id = t.id and x.id <> e.id limit 1) o on true
    left join accounts ta on ta.id = o.account_id
    left join categories c on c.id = t.category_id
   where t.book_id = :b
     and (cast(:from as date) is null or t.occurred_on >= cast(:from as date))
     and (cast(:to as date) is null or t.occurred_on <= cast(:to as date))
     and (cast(:type as text) is null or t.type = cast(:type as txn_type))
     and (cast(:category as text) is null or t.category_id in (
          select ca.category_id from category_ancestors ca join categories n on n.id = ca.ancestor_id
           where n.book_id = :b and lower(n.name) = lower(cast(:category as text))))
     and (cast(:account as text) is null or exists (
          select 1 from entries x join accounts n on n.id = x.account_id
           where x.transaction_id = t.id and lower(n.name) = lower(cast(:account as text))))
     and (cast(:search as text) is null
          or position(lower(cast(:search as text)) in lower(coalesce(t.payee, '') || ' ' || coalesce(t.note, ''))) > 0)
)
"""


def transactions(db: Session, book_id: UUID, money: Money, a: Transactions) -> dict:
    params = {"b": book_id, "from": a.date_from, "to": a.date_to, "type": a.type, "category": a.category,
              "account": a.account, "search": a.search}
    sums = _rows(db, MATCHING + """
        select type, count(*) as number, coalesce(sum(abs(base_amount)), 0)::bigint as total,
               count(*) filter (where base_amount is null) as not_converted
          from m group by type order by type""", **params)
    order = "abs(base_amount) desc nulls last, " if a.order == "largest" else ""
    rows = _rows(db, MATCHING + f"""
        select * from m order by {order}occurred_on desc, occurred_time desc, created_at desc, id desc limit :n""",
        n=a.limit, **params)
    listed = []
    for r in rows:
        item = {"date": r["occurred_on"], "type": r["type"], "amount": money(r["amount"], r["currency"]),
                "account": r["account"], "to_account": r["to_account"], "category": r["category"],
                "payee": r["payee"], "note": r["note"],
                "counted_in_month": r["counted_on"] and r["counted_on"].strftime("%Y-%m")}
        listed.append({k: v for k, v in item.items() if v is not None})
    return {"matching": sum(s["number"] for s in sums),
            "totals_of_all_matching": [{"type": s["type"], "number": s["number"], "total": money(s["total"]),
                                        "left_out_for_lack_of_a_rate": s["not_converted"]} for s in sums],
            "transactions": listed}


def accounts(db: Session, book_id: UUID, money: Money, a: Nothing) -> dict:
    d = dashboard(db, book_id)
    return {
        "net_worth": money(d["net_worth"]), "assets": money(d["assets"]), "debts": money(d["debts"]),
        "accounts_left_out_for_lack_of_a_rate": d["net_worth_missing_rates"],
        "accounts": [{"name": x["name"], "kind": x["kind"], "balance": money(x["balance"], x["currency"]),
                      "in_book_currency": money(x["converted_balance"]), "counted_in_net_worth": x["in_net_worth"]}
                     for x in d["accounts"]],
    }


def budgets(db: Session, book_id: UUID, money: Money, a: Nothing) -> dict:
    rows = _rows(db, """
        select p.category, p.period, p.period_start, p.period_end, p.budget, p.spent, p.remaining, p.percent_used,
               p.not_converted,
               array(select c.name from categories c where c.id = any (p.excluded_category_ids) order by c.name) as left_out
          from budget_progress p where p.book_id = :b order by p.category_id is null desc, p.percent_used desc""",
        b=book_id)
    return {"budgets": [{
        "category": r["category"] or "All spending", "categories_left_out": r["left_out"], "period": r["period"],
        "from": r["period_start"], "to": r["period_end"], "budget": money(r["budget"]), "spent": money(r["spent"]),
        "remaining": money(r["remaining"]), "percent_used": float(r["percent_used"]),
        "left_out_for_lack_of_a_rate": r["not_converted"]} for r in rows]}


def upcoming(db: Session, book_id: UUID, money: Money, a: Upcoming) -> dict:
    due = book_upcoming(db, book_id, a.days)
    repeating = _rows(db, """
        select r.type::text as type, r.amount, ac.currency, coalesce(r.payee, c.name, ac.name) as name, r.every, r.unit,
               r.mode, r.paused_at is not null as paused, r.ends_on
          from recurring r join accounts ac on ac.id = r.account_id left join categories c on c.id = r.category_id
         where r.book_id = :b order by r.created_at, r.id""", b=book_id)
    return {
        "due": [{"name": i.name, "kind": i.kind, "type": i.type, "account": i.account,
                 "amount": money(i.amount, i.currency), "due_on": i.due_on, "overdue": i.overdue} for i in due],
        "recurring": [{"name": r["name"], "type": r["type"], "amount": money(r["amount"], r["currency"]),
                       "repeats_every": f"{r['every']} {r['unit']}", "recorded_automatically": r["mode"] == "auto",
                       "paused": r["paused"], "ends_on": r["ends_on"]} for r in repeating],
    }


def people(db: Session, book_id: UUID, money: Money, a: Nothing) -> dict:
    rows = _rows(db, "select name, currency, owed_to_you, you_owe from contact_balances"
                     " where book_id = :b and (owed_to_you <> 0 or you_owe <> 0) order by name, currency", b=book_id)
    return {"people": [{"name": r["name"], "owes_the_book": money(r["owed_to_you"], r["currency"]),
                        "is_owed_by_the_book": money(r["you_owe"], r["currency"])} for r in rows]}


TOOLS = {
    "totals": (Period, totals, "Spending and income over a period, beside the period just before it."),
    "spending": (Spending, spending, "Spending over a period grouped by category or by payee, the largest first."),
    "transactions": (Transactions, transactions,
                     "Transactions matching filters, with the totals of all that match, not only those listed."),
    "accounts": (Nothing, accounts, "Open accounts with their balances, and net worth."),
    "budgets": (Nothing, budgets, "Budgets running now and how much of each is used."),
    "upcoming": (Upcoming, upcoming, "What is due soon, and every recurring item."),
    "people": (Nothing, people, "People who owe the book money or are owed by it."),
}


def definitions() -> list[dict]:
    """The tools as an OpenAI-compatible request names them."""
    out = []
    for name, (arguments, _, description) in TOOLS.items():
        schema = arguments.model_json_schema(by_alias=True)
        schema.pop("title", None)
        out.append({"type": "function", "function": {"name": name, "description": description, "parameters": schema}})
    return out


def run(user_id: UUID, book_id: UUID, name: str, arguments: str) -> str:
    """The tool's answer as JSON. A mistake of the model's (no such tool, bad arguments) is an answer saying so."""
    if name not in TOOLS:
        return json.dumps({"error": "there is no such tool"})
    kind, tool, _ = TOOLS[name]
    try:
        given = kind.model_validate_json(arguments or "{}")
    except ValidationError as e:
        wrong = [f"{'.'.join(map(str, x['loc'])) or 'arguments'}: {x['msg']}" for x in e.errors(include_input=False)]
        return json.dumps({"error": "; ".join(wrong)})
    try:
        with user_session(user_id) as db:
            db.execute(text("set transaction read only"))
            book = db.execute(text("select base_currency, (now() at time zone timezone)::date from books where id = :b"),
                              {"b": book_id}).first()
            if book is None:
                return json.dumps({"error": "this book can't be read"})
            answer = {"today": book[1], "book_currency": book[0], **tool(db, book_id, Money(db, book[0]), given)}
    except DBAPIError:
        log.exception("the %s tool failed", name)
        return json.dumps({"error": "the query failed"})
    return json.dumps(answer, default=str, ensure_ascii=False)
