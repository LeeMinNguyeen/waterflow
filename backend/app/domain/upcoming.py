"""What's due soon in a book: recurring items' days not recorded or skipped yet (a reminder's earlier unpaid ones
too, as overdue, at most a year back), and the credit card statements and loan installments with something left to
pay. Overdue first, then by day."""
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.domain.bills import bills_for

MAX_ROWS = 200

RECURRING = """
select 'recurring' as kind, r.id as recurring_id, r.mode, r.type::text as type, r.account_id, r.to_account_id,
       a.name as account, a.currency, r.amount, coalesce(r.payee, c.name, a.name) as name, d.due_on
  from recurring r
  join accounts a on a.id = r.account_id
  left join categories c on c.id = r.category_id
  cross join lateral recurring_dates(r.starts_on, r.every, r.unit, r.ends_on,
                                     case when r.mode = 'remind' then greatest(r.starts_on, cast(:today as date) - 366)
                                          else cast(:today as date) end,
                                     cast(:until as date)) as d (due_on)
 where r.book_id = :b and r.paused_at is null
   and not exists (select 1 from transactions t where t.book_id = r.book_id and t.recurring_id = r.id and t.due_on = d.due_on)
   and not exists (select 1 from recurring_skips s where s.recurring_id = r.id and s.due_on = d.due_on)
"""


def upcoming(db: Session, book_id: UUID, today: date, days: int, bill_accounts: list) -> list[dict]:
    """`bill_accounts`: the book's open cards and loans, as the accounts route reads them (bills_for needs their
    days and balance)."""
    until = today + timedelta(days=days)
    rows = [dict(r) for r in db.execute(text(RECURRING), {"b": book_id, "today": today, "until": until}).mappings()]
    for account in bill_accounts:
        for bill in bills_for(db, account, today):
            if not bill.statement_open and bill.remaining > 0 and bill.due_on <= until:
                rows.append({"kind": bill.kind, "account_id": account.id, "account": account.name,
                             "currency": account.currency, "amount": bill.remaining, "name": account.name,
                             "due_on": bill.due_on})
    for row in rows:
        row["overdue"] = row["due_on"] < today
    rows.sort(key=lambda r: (not r["overdue"], r["due_on"], r["name"]))
    return rows[:MAX_ROWS]
