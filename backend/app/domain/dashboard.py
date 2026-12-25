"""Runs in the user's session: row-level security limits every query to that user's books."""
from datetime import date
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def _month_start(d: date, months_back: int = 0) -> date:
    m = d.year * 12 + d.month - 1 - months_back
    return date(m // 12, m % 12 + 1, 1)


def dashboard(db: Session, book_id: UUID, today: date | None = None) -> dict:
    def rows(sql: str):
        return [dict(r) for r in db.execute(text(sql), p).mappings()]

    # One statement, so assets − debts = net worth even while a transaction commits in between.
    nw = db.execute(text(
        "select b.base_currency, coalesce(sum(bc.converted_balance), 0)::bigint as net_worth,"
        "       count(bc.account_id) filter (where bc.converted_balance is null) as missing_rates,"
        "       coalesce(sum(bc.converted_balance) filter (where bc.converted_balance > 0), 0)::bigint as assets,"
        "       coalesce(-sum(bc.converted_balance) filter (where bc.converted_balance < 0), 0)::bigint as debts,"
        "       (now() at time zone b.timezone)::date as today,"
        "       (select source from fx_rates order by as_of desc, fetched_at desc limit 1) as rates_source"
        "  from books b left join book_balances_converted bc on bc.book_id = b.id and bc.in_net_worth"
        " where b.id = :b group by b.base_currency, b.timezone"), {"b": book_id}).mappings().first()
    # The book's own date, as budgets use, not the server's.
    today = today or (nw and nw["today"]) or date.today()
    this_month, last_month, six_back = _month_start(today), _month_start(today, 1), _month_start(today, 5)
    p = {"b": book_id, "this": this_month, "last": last_month, "six": six_back}

    cashflow = rows("select month, spent, income, not_converted from book_monthly_cashflow"
                    " where book_id = :b and month between :six and :this order by month")
    by_month = {r["month"]: r for r in cashflow}
    return {
        "today": today if nw else None,         # the book's, for the caller; not part of the answer
        "currency": nw["base_currency"] if nw else None,
        "rates_source": nw["rates_source"] if nw else None,
        "net_worth": nw["net_worth"] if nw else 0,
        "net_worth_missing_rates": nw["missing_rates"] if nw else 0,
        "assets": nw["assets"] if nw else 0,
        "debts": nw["debts"] if nw else 0,
        "spent_this_month": by_month.get(this_month, {}).get("spent", 0),
        "spent_last_month": by_month.get(last_month, {}).get("spent", 0),
        "income_this_month": by_month.get(this_month, {}).get("income", 0),
        "cashflow_6_months": cashflow,
        "top_categories_this_month": rows(                              # all of them: the app rolls them up
            "select category_id, category, category_parent_id, spent, not_converted from book_monthly_category_spend"
            " where book_id = :b and month = :this and (spent > 0 or not_converted > 0) order by spent desc"),
        "budgets": rows(
            "select budget_id, category_id, category, excluded_category_ids, period, period_start, period_end, budget, spent,"
            "       remaining, percent_used, not_converted"
            "  from budget_progress where book_id = :b order by category_id is null desc, percent_used desc"),
        "accounts": rows(
            "select bc.account_id, bc.name, bc.kind, bc.currency, bc.balance, bc.converted_balance, bc.in_net_worth,"
            "       exists (select 1 from account_pins p where p.account_id = bc.account_id) as pinned"
            "  from book_balances_converted bc join accounts a on a.id = bc.account_id"
            " where bc.book_id = :b and a.archived_at is null order by bc.kind, bc.name"),
        "people": rows(
            "select contact_id, name, currency, owed_to_you, you_owe from contact_balances"
            " where book_id = :b and (owed_to_you <> 0 or you_owe <> 0) order by name"),
        "recent_transactions": rows(
            "select t.id, t.type::text as type, t.occurred_on, t.occurred_time, t.payee, c.name as category,"
            "       (select sum(e.amount) from entries e where e.transaction_id = t.id"
            "          and (t.type <> 'transfer' or e.amount < 0))::bigint as amount,"
            "       (select min(a.currency) from entries e join accounts a on a.id = e.account_id"
            "          where e.transaction_id = t.id and (t.type <> 'transfer' or e.amount < 0)) as currency"
            "  from transactions t left join categories c on c.id = t.category_id"
            " where t.book_id = :b order by t.occurred_on desc, t.occurred_time desc, t.created_at desc limit 10"),
    }
