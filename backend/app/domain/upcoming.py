"""What's due soon in a book: recurring items' days not recorded or skipped yet (a reminder's last three unpaid ones
too, as overdue, at most a year back), at most 200 unless asked for more, and the credit card statements and loan
installments with something left to pay. Overdue first, then by day. Items on an archived account or in an archived
book aren't due."""
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.domain.bills import bills_for_all

MAX_ROWS = 200
OVERDUE_PER_ITEM = 3

RECURRING = """
with items as (
  select r.*, a.name as account, a.currency, coalesce(r.payee, c.name, a.name) as name,
         greatest(coalesce(added.through + 1, r.starts_on),
                  case when r.mode = 'remind' then cast(:today as date) - 366 else cast(:today as date) end) as from_day
    from recurring r
    join books b on b.id = r.book_id and b.archived_at is null
    join accounts a on a.id = r.account_id and a.archived_at is null
    left join accounts ta on ta.id = r.to_account_id
    left join categories c on c.id = r.category_id
    left join recurring_added added on added.recurring_id = r.id
   where r.book_id = :b and r.paused_at is null and (ta.id is null or ta.archived_at is null)
), due as (
  select i.id as recurring_id, i.mode, i.type::text as type, i.account_id, i.to_account_id, i.account, i.currency,
         i.amount, i.name, d.due_on, d.due_on < :today as overdue,
         row_number() over (partition by i.id, d.due_on < :today order by d.due_on desc) as back
    from items i
   cross join lateral recurring_dates(i.starts_on, i.every, i.unit, i.ends_on, i.from_day, cast(:until as date)) as d (due_on)
   where not exists (select 1 from transactions t where t.book_id = i.book_id and t.recurring_id = i.id and t.due_on = d.due_on)
     and not exists (select 1 from recurring_skips s where s.recurring_id = i.id and s.due_on = d.due_on)
)
select 'recurring' as kind, recurring_id, mode, type, account_id, to_account_id, account, currency, amount, name, due_on,
       overdue
  from due
 where not overdue or back <= :per_item
 order by overdue desc, due_on, name
 limit :max
"""


def upcoming(db: Session, book_id: UUID, today: date, days: int, bill_accounts: list, max_rows: int = MAX_ROWS) -> list[dict]:
    """`bill_accounts`: the book's open cards and loans, as the accounts route reads them (bills_for needs their
    days and balance)."""
    until = today + timedelta(days=days)
    rows = [dict(r) for r in db.execute(text(RECURRING), {"b": book_id, "today": today, "until": until,
                                                          "per_item": OVERDUE_PER_ITEM, "max": max_rows}).mappings()]
    for account, bills in zip(bill_accounts, bills_for_all(db, bill_accounts, today)):
        for bill in bills:
            if not bill.statement_open and bill.remaining > 0 and bill.due_on <= until:
                rows.append({"kind": bill.kind, "account_id": account.id, "account": account.name,
                             "currency": account.currency, "amount": bill.remaining, "name": account.name,
                             "due_on": bill.due_on, "overdue": bill.due_on < today})
    return sorted(rows, key=lambda r: (not r["overdue"], r["due_on"], r["name"]))
