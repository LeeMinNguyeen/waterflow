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
from app.domain.bills import first_after, installment_plans, statement_date
from app.domain.dashboard import dashboard

log = logging.getLogger(__name__)

MAX_TRANSACTIONS = 200
MAX_GROUPS = 50
TIME_LIMIT = "10s"

Day = Annotated[date, Field(ge=date(1900, 1, 1), le=date(2200, 1, 1))]
Words = Annotated[str, Field(min_length=1, max_length=100)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def blank_is_left_out(cls, given):
        """Models send "" or null for what they mean to leave out."""
        return {k: v for k, v in given.items() if v not in ("", None)} if isinstance(given, dict) else given


class Period(Arguments):
    date_from: Day = Field(alias="from", description="First day, YYYY-MM-DD")
    date_to: Day = Field(alias="to", description="Last day, YYYY-MM-DD")

    @model_validator(mode="after")
    def in_order(self):
        if self.date_to < self.date_from:
            raise ValueError("'to' is before 'from'")
        return self


class Spending(Period):
    by: Literal["category", "payee"] = Field(description="'category', or 'payee' when asked about shops or people paid")


class Transactions(Arguments):
    date_from: Day | None = Field(None, alias="from", description="First day, YYYY-MM-DD")
    date_to: Day | None = Field(None, alias="to", description="Last day, YYYY-MM-DD")
    type: Literal["expense", "income", "refund", "transfer"] | None = Field(None, description="Leave out for every type")
    category: Words | None = Field(None, description="'Parent > Child' as other tools name it, a name alone, or 'No category';"
                                              " sub-categories are included")
    account: Words | None = Field(None, description="An account's name")
    search: Words | None = Field(None, description="Text in the payee, note or category name")
    order: Literal["newest", "largest"] = Field("newest", description="'largest' only when asked for the biggest")
    limit: int = Field(50, ge=1, le=MAX_TRANSACTIONS, description="Most records listed; the totals cover all that match")


class Upcoming(Arguments):
    days: int = Field(30, ge=1, le=400, description="How many days ahead of today")


class Nothing(Arguments):
    pass


class Monthly(Arguments):
    months: int = Field(12, ge=1, le=60, description="How many months, up to and including this one")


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


# Months count as on the Overview: a transaction counted in the next month belongs there, and it is at most 31 days
# after its date, which lets the index on occurred_on narrow the read.
IN_PERIOD = """
     (cast(:from as date) is null or (t.occurred_on >= cast(:from as date) - 31
                                      and coalesce(t.counted_on, t.occurred_on) >= cast(:from as date)))
 and (cast(:to as date) is null or (t.occurred_on <= cast(:to as date)
                                    and coalesce(t.counted_on, t.occurred_on) <= cast(:to as date)))"""


def valued(where: str) -> str:
    """A CTE `v`: the entries of the matching transactions, each with its amount in the book's currency at its date's
    rate, as convert_minor has it but with the rate looked up once per currency and day."""
    return f"""
with x as materialized (
  select t.id, t.type::text as type, t.occurred_on, t.occurred_time, t.created_at, t.counted_on, t.category_id,
         t.payee, t.note, e.account_id, e.amount, a.currency, bk.base_currency
    from transactions t
    join books bk on bk.id = t.book_id
    join entries e on e.transaction_id = t.id
    join accounts a on a.id = e.account_id
   where t.book_id = :b and {where}
), rates as materialized (
  select d.currency, d.occurred_on,
         book_rate(:b, d.currency, d.base_currency, d.occurred_on)
           * power(10::numeric, ct.minor_unit - cf.minor_unit) as factor
    from (select distinct currency, base_currency, occurred_on from x where currency <> base_currency) d
    join currencies cf on cf.code = d.currency join currencies ct on ct.code = d.base_currency
), v as (
  select x.*, case when x.currency = x.base_currency then x.amount
                   else round(x.amount * r.factor)::bigint end as base_amount
    from x left join rates r on r.currency = x.currency and r.occurred_on = x.occurred_on
)"""


SPENT_OR_EARNED = valued(IN_PERIOD + " and t.type in ('expense', 'refund', 'income')")


def totals(db: Session, book_id: UUID, money: Money, a: Period) -> dict:
    before = _previous(a.date_from, a.date_to)
    sql = (SPENT_OR_EARNED +
           " select coalesce(-sum(base_amount) filter (where type in ('expense', 'refund')), 0)::bigint as spent,"
           " coalesce(sum(base_amount) filter (where type = 'income'), 0)::bigint as income,"
           " coalesce(sum(base_amount), 0)::bigint as saved,"
           " count(*) filter (where base_amount is null) as not_converted, count(*) as records from v")
    both = []
    for start, end in ((a.date_from, a.date_to), before):
        row = _rows(db, sql, b=book_id, **{"from": start, "to": end})[0]
        both.append((row, {"from": start, "to": end, "spent": money(row["spent"]), "income": money(row["income"]),
                           "income_minus_spent": money(row["saved"]),
                           "left_out_for_lack_of_a_rate": row["not_converted"]}))
    (now, shown), (earlier, shown_before) = both
    if not earlier["records"]:
        start, end = before
        return {"period": shown, "period_before": {"from": start, "to": end,
                                                   "records": "none, so there is nothing to compare with"}}
    change = db.execute(text("select cast(:a as bigint) - cast(:b as bigint)"),
                        {"a": now["spent"], "b": earlier["spent"]}).scalar()
    return {"period": shown, "period_before": shown_before, "change_in_spending": money(change)}


CATEGORY = "case when p.id is null then c.name else p.name || ' > ' || c.name end"
CATEGORIES = "categories c left join categories p on p.id = c.parent_id"

BY = {
    "category": (f"coalesce({CATEGORY}, 'No category')",
                 "left join categories c on c.id = v.category_id left join categories p on p.id = c.parent_id",
                 "v.category_id, p.id, p.name, c.name"),
    "payee": ("coalesce(max(btrim(v.payee)), 'No payee')", "", "lower(nullif(btrim(v.payee), ''))"),
}


def spending(db: Session, book_id: UUID, money: Money, a: Spending) -> dict:
    name, join, group = BY[a.by]
    rows = _rows(db, SPENT_OR_EARNED + f""", g as (
          select {name} as name, coalesce(-sum(v.base_amount), 0)::bigint as spent, count(*) as entries,
                 count(*) filter (where v.base_amount is null) as not_converted
            from v {join}
           where v.type in ('expense', 'refund')
           group by {group}
        )
        select name, spent, entries, count(*) over () as groups, (sum(spent) over ())::bigint as total,
               (sum(not_converted) over ())::bigint as not_converted
          from g order by spent desc, name limit :n""",
        b=book_id, n=MAX_GROUPS, **{"from": a.date_from, "to": a.date_to})
    first = rows[0] if rows else {"total": 0, "not_converted": 0, "groups": 0}
    return {"from": a.date_from, "to": a.date_to, "by": a.by, "total_spent_in_all_groups": money(first["total"]),
            "groups": [{a.by: r["name"], "spent": money(r["spent"]), "transactions": r["entries"]} for r in rows],
            "groups_not_listed": first["groups"] - len(rows),
            "left_out_for_lack_of_a_rate": first["not_converted"]}


class Unknown(Exception):
    """A name that matches nothing, or more than one thing: said to the model, so it doesn't read it as "none"."""


def _categories(db: Session, book_id: UUID, name: str, kind: str | None) -> list[UUID] | None:
    """The ids a category's name stands for, sub-categories included; None for "No category"."""
    rows = _rows(db, f"select c.id, c.name, c.kind::text as kind, {CATEGORY} as path from {CATEGORIES}"
                     " where c.book_id = :b", b=book_id)
    wanted = name.strip().casefold()
    found = [r for r in rows if r["path"].casefold() == wanted] or [r for r in rows if r["name"].casefold() == wanted]
    if not found and wanted == "no category":
        return None
    if kind in ("expense", "income"):
        found = [r for r in found if r["kind"] == kind] or found
    if not found:
        raise Unknown("there is no category of that name")
    paths = sorted({r["path"] for r in found})
    if len(paths) > 1:
        raise Unknown(f"several categories have that name, say which: {', '.join(paths)}")
    return [r["id"] for r in _rows(db, "select category_id as id from category_ancestors where ancestor_id = any (:ids)",
                                   ids=[r["id"] for r in found])]


def _account(db: Session, book_id: UUID, name: str) -> UUID:
    rows = _rows(db, "select id, name from accounts where book_id = :b and lower(name) = lower(:n)",
                 b=book_id, n=name.strip())
    rows = [r for r in rows if r["name"] == name.strip()] or rows
    if len(rows) != 1:
        raise Unknown("there is no account of that name" if not rows else "several accounts have that name")
    return rows[0]["id"]


def transactions(db: Session, book_id: UUID, money: Money, a: Transactions) -> dict:
    params = {"b": book_id, "from": a.date_from, "to": a.date_to, "type": a.type, "search": a.search,
              "account": None, "categories": None}
    where = [IN_PERIOD, "(cast(:type as text) is null or t.type = cast(:type as txn_type))",
             "(cast(:search as text) is null or position(lower(cast(:search as text))"
             " in lower(coalesce(t.payee, '') || ' ' || coalesce(t.note, ''))) > 0 or t.category_id in"
             f" (select c.id from {CATEGORIES} where c.book_id = :b"
             f" and position(lower(cast(:search as text)) in lower({CATEGORY})) > 0))"]
    if a.account:
        params["account"] = _account(db, book_id, a.account)
        where.append("exists (select 1 from entries y where y.transaction_id = t.id and y.account_id = :account)")
    if a.category:
        ids = _categories(db, book_id, a.category, a.type)
        if ids is None:
            where.append("t.category_id is null and t.type in ('expense', 'refund', 'income')")
        else:
            params["categories"] = ids
            where.append("t.category_id = any (:categories)")
    # One row a transaction: the entry that left (or its only one), the other of a transfer, and the asked account's.
    # Grouped, not joined to itself: the planner can't size these CTEs, and a nested loop over them takes minutes.
    matching = valued(" and ".join(where)) + """, m as (
  select id, type, occurred_on, occurred_time, created_at, counted_on, category_id, payee, note,
         (array_agg(account_id order by amount))[1] as account_id,
         (array_agg(account_id order by amount))[2] as to_account_id,
         (array_agg(amount order by amount))[1] as amount,
         (array_agg(amount order by amount))[2] as to_amount,
         (array_agg(currency order by amount))[1] as currency,
         (array_agg(currency order by amount))[2] as to_currency,
         (array_agg(base_amount order by amount))[1] as base_amount,
         max(amount) filter (where account_id = cast(:account as uuid)) as own_amount,
         max(currency) filter (where account_id = cast(:account as uuid)) as own_currency,
         max(base_amount) filter (where account_id = cast(:account as uuid)) as own_base
    from v
   group by id, type, occurred_on, occurred_time, created_at, counted_on, category_id, payee, note
)"""
    sums = _rows(db, matching + """
        select type, count(*) as number,
               coalesce(sum(case when type in ('adjustment', 'opening_balance') then base_amount
                                 else abs(base_amount) end), 0)::bigint as total,
               coalesce(sum(own_base) filter (where own_base > 0), 0)::bigint as money_in,
               coalesce(-sum(own_base) filter (where own_base < 0), 0)::bigint as money_out,
               count(*) filter (where case when type = 'transfer' and cast(:account as uuid) is not null
                                           then own_base is null else base_amount is null end) as not_converted
          from m group by type order by type""", **params)
    order = "abs(m.base_amount) desc nulls last, " if a.order == "largest" else ""
    rows = _rows(db, matching + f"""
        select m.*, ac.name as account, ta.name as to_account, {CATEGORY} as category
          from m join accounts ac on ac.id = m.account_id
          left join accounts ta on ta.id = m.to_account_id
          left join categories c on c.id = m.category_id left join categories p on p.id = c.parent_id
         order by {order}m.occurred_on desc, m.occurred_time desc, m.created_at desc, m.id desc limit :n""",
        n=a.limit, **params)
    listed = []
    for r in rows:
        transfer = r["type"] == "transfer"
        item = {"date": r["occurred_on"], "type": r["type"], "amount": money(r["amount"], r["currency"]),
                "account": r["account"], "to_account": r["to_account"],
                "amount_received": money(r["to_amount"], r["to_currency"])
                                   if transfer and r["to_currency"] != r["currency"] else None,
                "change_to_the_asked_account": money(r["own_amount"], r["own_currency"]) if transfer else None,
                "category": r["category"], "payee": r["payee"], "note": r["note"],
                "counted_in_month": r["counted_on"] and r["counted_on"].strftime("%Y-%m")}
        listed.append({k: v for k, v in item.items() if v is not None})
    summed = []
    for s in sums:
        total = {"type": s["type"], "number": s["number"], "left_out_for_lack_of_a_rate": s["not_converted"]}
        if s["type"] == "transfer" and a.account:
            total |= {"into_the_account": money(s["money_in"]), "out_of_the_account": money(s["money_out"])}
        else:
            total["total"] = money(s["total"])
        summed.append(total)
    out = {"matching": sum(s["number"] for s in sums), "totals_of_all_matching": summed, "transactions": listed}
    if a.search and not listed:
        names = _rows(db, f"select {CATEGORY} as path from {CATEGORIES} where c.book_id = :b and c.archived_at is null"
                          " order by 1 limit :n", b=book_id, n=MAX_GROUPS)
        out["not_proof_there_is_none"] = {"the_words_may_differ_try_a_category": [r["path"] for r in names]}
    return out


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
          left join accounts ta on ta.id = r.to_account_id
         where r.book_id = :b and ac.archived_at is null and ta.archived_at is null
         order by r.created_at, r.id""", b=book_id)
    return {
        "due": [{"name": i.name, "kind": i.kind, "type": i.type, "account": i.account,
                 "amount": money(i.amount, i.currency), "due_on": i.due_on, "overdue": i.overdue} for i in due],
        "recurring": [{"name": r["name"], "type": r["type"], "amount": money(r["amount"], r["currency"]),
                       "repeats_every": f"{r['every']} {r['unit']}", "recorded_automatically": r["mode"] == "auto",
                       "paused": r["paused"], "ends_on": r["ends_on"]} for r in repeating],
    }


def monthly(db: Session, book_id: UUID, money: Money, a: Monthly) -> dict:
    today = db.execute(text("select (now() at time zone timezone)::date from books where id = :b"), {"b": book_id}).scalar()
    this = today.year * 12 + today.month - 1
    start, after = (date(m // 12, m % 12 + 1, 1) for m in (this - a.months + 1, this + 1))
    # The period goes in as dates, not read from a join, so the index on occurred_on narrows what is converted.
    rows = _rows(db, SPENT_OR_EARNED + """, g as (
          select date_trunc('month', coalesce(counted_on, occurred_on))::date as month,
                 coalesce(-sum(base_amount) filter (where type in ('expense', 'refund')), 0)::bigint as spent,
                 coalesce(sum(base_amount) filter (where type = 'income'), 0)::bigint as income,
                 count(*) filter (where base_amount is null) as not_converted
            from v group by 1
        )
        select to_char(s, 'YYYY-MM') as month, coalesce(g.spent, 0) as spent, coalesce(g.income, 0) as income,
               coalesce(g.not_converted, 0) as not_converted
          from generate_series(cast(:from as timestamp), cast(:to as timestamp), interval '1 month') s
          left join g on g.month = s::date order by s""",
        b=book_id, **{"from": start, "to": after - timedelta(days=1)})
    most = max(rows, key=lambda r: r["spent"])
    return {"month_with_the_most_spending": {"month": most["month"], "spent": money(most["spent"])}
                                            if most["spent"] > 0 else None,
            "total_spent": money(sum(r["spent"] for r in rows)), "total_income": money(sum(r["income"] for r in rows)),
            "left_out_of_the_totals_for_lack_of_a_rate": sum(r["not_converted"] for r in rows),
            "months": [{"month": r["month"], "spent": money(r["spent"]), "income": money(r["income"])}
                       | ({"left_out_for_lack_of_a_rate": r["not_converted"]} if r["not_converted"] else {})
                       for r in rows]}


def loans(db: Session, book_id: UUID, money: Money, a: Nothing) -> dict:
    rows = _rows(db, """
        select a.name, a.kind::text as kind, a.currency, b.balance, a.interest_rate_bp, a.installment, a.installment_fee,
               a.statement_day, a.payment_due_day, a.credit_limit
          from accounts a join account_balances b on b.account_id = a.id
         where a.book_id = :b and a.archived_at is null and a.kind in ('loan', 'lent', 'credit_card')
         order by a.kind, a.name""", b=book_id)
    amounts = ("balance", "installment", "installment_fee", "credit_limit")
    out = []
    for r in rows:
        item = {"name": r["name"], "kind": r["kind"], **{k: money(r[k], r["currency"]) for k in amounts},
                "yearly_interest_percent": None if r["interest_rate_bp"] is None else r["interest_rate_bp"] / 100,
                "statement_day": r["statement_day"], "payment_day": r["payment_due_day"]}
        out.append({k: v for k, v in item.items() if v is not None})
    return {"loans_and_cards": out}


def card_installments(db: Session, book_id: UUID, money: Money, a: Nothing) -> dict:
    today = db.execute(text("select (now() at time zone timezone)::date from books where id = :b"), {"b": book_id}).scalar()
    cards = {r["id"]: r for r in _rows(db, "select id, name, currency, statement_day, payment_due_day from accounts"
                                           " where book_id = :b", b=book_id)}
    out = []
    for p in installment_plans(db, book_id, today):
        card = cards[p["account_id"]]
        end = {}
        if not p["ended_on"]:
            last = statement_date(p["first_statement"], p["months"], card["statement_day"])
            if p["billed"] < p["months"]:
                end = {"months_left_to_bill": p["months"] - p["billed"], "last_statement_on": last}
            due = card["payment_due_day"] and first_after(last, card["payment_due_day"])
            if due and due >= today:
                end["last_payment_due_on"] = due
        out.append(end | {"card": card["name"], "payee": p["payee"], "bought_on": p["occurred_on"],
                    "amount": money(p["amount"], card["currency"]), "months": p["months"],
                    "each_month": money(p["installment"], card["currency"]), "months_billed": p["billed"],
                    "left_to_bill": money(p["left_to_bill"], card["currency"]), "ended_on": p["ended_on"]})
    return {"installment_plans": out}


def people(db: Session, book_id: UUID, money: Money, a: Nothing) -> dict:
    rows = _rows(db, "select name, currency, owed_to_you, you_owe from contact_balances"
                     " where book_id = :b and (owed_to_you <> 0 or you_owe <> 0) order by name, currency", b=book_id)
    def owing(side: str) -> list[dict]:
        return [{"name": r["name"], "amount": money(r[side], r["currency"])} for r in rows if r[side]]

    def in_all(side: str) -> list[str]:
        sums = {}
        for r in rows:
            if r[side]:
                sums[r["currency"]] = sums.get(r["currency"], 0) + r[side]
        return [money(amount, currency) for currency, amount in sums.items()]

    return {"people_who_owe_the_user": owing("owed_to_you"), "owed_to_the_user_in_all": in_all("owed_to_you"),
            "people_the_user_owes": owing("you_owe"), "the_user_owes_in_all": in_all("you_owe")}


TOOLS = {
    "totals": (Period, totals,
               "Total spending and income of ONE period, compared with the period just before it. For 'how much did I"
               " spend or earn' and overviews. To compare months, or to find which month, use monthly."),
    "monthly": (Monthly, monthly,
                "Spending and income of every month, oldest first, and the month with the most spending. For 'which"
                " month', month by month and trends."),
    "spending": (Spending, spending,
                 "Spending of one period (expenses less refunds) split by category or payee, the largest first. For"
                 " 'where did the money go'. For how much on ONE category use transactions with that category. Not for"
                 " comparing months: use monthly."),
    "transactions": (Transactions, transactions,
                     "Single records with date, amount, account, category, payee and note, newest first, and the totals"
                     " of all that match. For 'show me', 'latest', 'biggest' and 'how much on a category'. Leave 'from' and 'to' out for the"
                     " latest records of any date. For spending records set type to 'expense'. Dates select by the"
                     " month a record counts in."),
    "accounts": (Nothing, accounts,
                 "The balance now of each open account, and net worth. For 'how much money is in' an account or in all."),
    "budgets": (Nothing, budgets, "The budgets of the current period: limit, spent and remaining."),
    "upcoming": (Upcoming, upcoming, "Payments due from today on, and the repeating ones. For 'what do I have to pay'."),
    "people": (Nothing, people, "Who owes the user money, and whom the user owes, now."),
    "loans": (Nothing, loans, "Loans, money lent and credit cards now: balance owed, yearly interest rate, monthly"
                              " installment and payment days."),
    "card_installments": (Nothing, card_installments,
                          "Purchases on a credit card being paid off monthly: the amount each month, what is left, the"
                          " number of months and when it was bought."),
}


UNSENT = {"title", "additionalProperties", "pattern", "minLength", "maxLength"}


def compact(schema):
    """A schema without what a model doesn't need: the tool's class checks the arguments, and a local model's context
    is small."""
    if isinstance(schema, list):
        return [compact(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    options = [x for x in schema.get("anyOf", []) if x != {"type": "null"}]
    if len(options) == 1:
        said = " ".join(x["description"] + "." for x in (schema, options[0]) if "description" in x)
        schema = {**{k: v for k, v in schema.items() if k != "anyOf"}, **options[0],
                  **({"description": said.replace("..", ".")} if said else {})}
    out = {k: compact(v) for k, v in schema.items()
           if not (k in UNSENT and not isinstance(v, dict)) and not (k == "default" and v is None)}
    # Some providers check a call against the schema and refuse a null it doesn't allow.
    for name, field in out.get("properties", {}).items():
        if name not in out.get("required", ()) and "type" in field:
            field["type"] = [field["type"], "null"]
            if "enum" in field:
                field["enum"] = [*field["enum"], None]
    return out


def definitions() -> list[dict]:
    """The tools as an OpenAI-compatible request names them."""
    out = []
    for name, (arguments, _, description) in TOOLS.items():
        schema = compact(arguments.model_json_schema(by_alias=True))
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
            db.execute(text(f"set local statement_timeout = '{TIME_LIMIT}'"))
            book = db.execute(text("select base_currency, (now() at time zone timezone)::date from books where id = :b"),
                              {"b": book_id}).first()
            if book is None:
                return json.dumps({"error": "this book can't be read"})
            answer = {"today": book[1], "book_currency": book[0], **tool(db, book_id, Money(db, book[0]), given)}
    except Unknown as e:
        return json.dumps({"error": str(e)})
    except DBAPIError:
        log.exception("the %s tool failed", name)
        return json.dumps({"error": "the query failed"})
    return json.dumps(answer, default=str, ensure_ascii=False)
