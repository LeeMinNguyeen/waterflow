"""Monthly bills, worked out from the transactions whenever they're asked for.

A credit card's bill is its statement balance, as a bank counts it: what the card owed at the end of its last
statement date (that day's transactions included; a month without that day uses its last day), earlier unpaid
amounts included, minus all the money in since. It's due on the first repayment day after the statement date.
Next to it is the next statement so far, with only what's new in it: what it would ask for if it closed today, less
what the last one still asks for. Once the last one is paid off, or had nothing to pay, only the next one shows.

A purchase marked for the next statement (the bank posted it after its statement closed) counts from the first day
of that one; what the card owes counts it from its own date.

A purchase on a card paid in installments stays one expense for its full amount; the bill leaves out the part of
it no statement has billed yet. Each statement bills one installment per plan (the last takes what's left, and a plan
ended early bills everything left on the next statement), with the plan's fee all on the first installment's bill or
split into each. A fee no Pay has recorded yet stays on the bill.

A loan's bill is its monthly installment, due on its next payment day (today included); payments since the previous
payment day count. An installment fee is added once, to the first payment. With an interest rate, the month's
interest (what was owed before this period's payments, times the rate, over 12) is the part of the installment
recorded as an expense on the loan, so the loan goes down by the principal only. A missed installment isn't carried
over.
"""
import calendar
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

FEE = uuid.UUID("9a1f4c2e-5b7d-4e8a-b3c6-2d0e8f1a7c45")
INTEREST = uuid.UUID("3c7e9d1a-8f2b-4a6c-9e5d-1b4f7a2c8e60")
INSTALLMENT_FEE = uuid.UUID("6e2b8f4a-1c9d-4b7e-a5f3-8d0c2e6a9b14")


def fee_transaction_id(account_id: UUID) -> UUID:
    """The id of a loan's installment fee: charged once, so paying again can't add it twice."""
    return uuid.uuid5(FEE, str(account_id))


def interest_transaction_id(account_id: UUID, due_on: date) -> UUID:
    """The id of a loan's interest for the installment due that day: one per month, even when it's paid in parts."""
    return uuid.uuid5(INTEREST, f"{account_id}:{due_on.isoformat()}")


def installment_fee_transaction_id(plan_id: UUID, number: int) -> UUID:
    """The id of a plan's fee (number 1 when charged at once) or of the part billed with that installment."""
    return uuid.uuid5(INSTALLMENT_FEE, f"{plan_id}:{number}")


def recorded_id(derived: UUID, book_id: UUID) -> UUID:
    """The id a book records a fee or interest under."""
    return uuid.uuid5(derived, str(book_id))


def _on(year: int, month: int, day: int) -> date:
    """That day of the month, or the month's last day when it has fewer."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _month_before(d: date, day: int) -> date:
    return _on(d.year - (d.month == 1), 12 if d.month == 1 else d.month - 1, day)


def _month_after(d: date, day: int) -> date:
    return _on(d.year + (d.month == 12), 1 if d.month == 12 else d.month + 1, day)


def last_statement(today: date, statement_day: int) -> date:
    """The last statement date that has closed: strictly before today (the statement day itself is still open)."""
    at = _on(today.year, today.month, statement_day)
    return at if at < today else _month_before(today, statement_day)


def first_after(d: date, day: int) -> date:
    """The first date after d that falls on that day of the month."""
    at = _on(d.year, d.month, day)
    return at if at > d else _month_after(d, day)


def next_on_or_after(d: date, day: int) -> date:
    at = _on(d.year, d.month, day)
    return at if at >= d else _month_after(d, day)


def parts(total: int, n: int) -> list[int]:
    """total in n equal parts of whole minor units; the last takes the remainder."""
    each = total // n
    return [each] * (n - 1) + [total - each * (n - 1)]


def statement_date(first_statement: date, number: int, statement_day: int) -> date:
    m = first_statement.month - 1 + number - 1
    return _on(first_statement.year + m // 12, m % 12 + 1, statement_day)


def billed(plan, statement_day: int, closed: date) -> int:
    """How many installments the statements up to `closed` have billed."""
    if plan.ended_on and plan.ended_on <= closed:
        return plan.months
    return sum(statement_date(plan.first_statement, k, statement_day) <= closed for k in range(1, plan.months + 1))


PLANS = """
select p.id, p.account_id, p.transaction_id, t.payee, t.occurred_on, -e.amount as amount, p.months, p.converted_on,
       p.first_statement, p.fee, p.fee_split, coalesce(p.fee_key, p.id) as fee_key, p.counts_toward_limit, p.ended_on, p.version, a.statement_day
  from installment_plans p join transactions t on t.id = p.transaction_id
  join entries e on e.transaction_id = t.id join accounts a on a.id = p.account_id"""


def installment_plans(db: Session, book_id: UUID, today: date) -> list[dict]:
    """A book's plans with what's billed so far, as of the last statement before `today`."""
    out = []
    # A card without a statement day has no statements to bill on.
    for p in db.execute(text(PLANS + " where p.book_id = :b and a.statement_day is not null"
                                     " order by t.occurred_on, t.created_at"), {"b": book_id}).mappings():
        shares = parts(p["amount"], p["months"])
        done = billed(SimpleNamespace(**p), p["statement_day"], last_statement(today, p["statement_day"]))
        out.append({k: v for k, v in p.items() if k != "statement_day"} | {
            "installment": shares[0], "billed": done, "left_to_bill": p["amount"] - sum(shares[:done])})
    return out


def monthly_interest(owed: int, rate_bp: int) -> int:
    """A month of a yearly rate in hundredths of a percent, in whole minor units, half up."""
    return (owed * rate_bp + 60_000) // 120_000


@dataclass
class Bill:
    kind: str                  # card or loan
    period_start: date         # card: the statement's first day; loan: the day after the previous payment day
    period_end: date           # card: the statement date; loan: the payment day
    due_on: date
    amount: int                # what the bill asks for, positive
    paid: int                  # money in since the period started (card: since the statement date)
    remaining: int
    owed_now: int
    interest: int              # loan: the part of the installment that's interest, to record as an expense (0 once recorded)
    interest_transaction_id: UUID | None
    fee: int                   # loan: the installment fee added to this payment (0 once charged)
    fee_transaction_id: UUID | None
    pay_from: UUID | None      # the account the last payment came from
    installments: list[dict] = field(default_factory=list)   # card: this statement's, {plan_id, transaction_id, payee, number, months, amount}
    fees: list[dict] = field(default_factory=list)           # card: installment fees to record, {plan_id, transaction_id, payee, amount}
    limit_used: int | None = None                            # card: owed now, less what plans that don't count haven't billed
    statement_open: bool = False                             # card: the next statement so far


# A purchase the bank posted after its statement closed is billed from that day; one paid in installments, by its plan.
BILLED_ON = """case when t.posted_on is null or exists (select 1 from installment_plans p where p.transaction_id = t.id)
                    then t.occurred_on else t.posted_on end"""


# One row per (account, kind, day) asked for. 'in' is the money in after that day, and brings who paid last.
SUMS = """
select r.a, r.k, r.d, (select book_id from accounts where id = r.a) as book,
       (select coalesce(sum(e.amount), 0) from entries e join transactions t on t.id = e.transaction_id
         where e.account_id = r.a
           and case r.k when 'billed' then """ + BILLED_ON + """ <= r.d
                        when 'in' then e.amount > 0 and t.occurred_on > r.d
                        else e.amount < 0 and t.type = 'expense' and t.occurred_on > r.d end) as total,
       case when r.k = 'in' then
         (select o.account_id from entries e join transactions t on t.id = e.transaction_id
            join entries o on o.transaction_id = t.id and o.account_id <> e.account_id
           where e.account_id = r.a and e.amount > 0 and t.type = 'transfer'
           order by t.occurred_on desc, t.occurred_time desc, t.created_at desc limit 1) end as payer
  from unnest(cast(:a as uuid[]), cast(:k as text[]), cast(:d as date[])) as r (a, k, d)
"""


RECORDED = """
select book_id, id, false as deleted from transactions where id = any(:i)
 union all
select book_id, transaction_id, true from transaction_history
 where transaction_id = any(:bare) and book_id = any(:b) and action = 'deleted'"""


@dataclass
class _Read:
    """What the bills need from the database, read for all the accounts at once."""
    sums: dict[tuple, int]
    payers: dict[UUID, UUID | None]
    plans: dict[UUID, list]
    books: dict[UUID, UUID]                    # each account's
    recorded: set[tuple[UUID, UUID]]           # (book, transaction)
    deleted: set[tuple[UUID, UUID]]            # the same, of bare derived ids

    def to_record(self, account_id: UUID, derived: UUID) -> UUID | None:
        """The id to record it under, None once its book has it. A deleted bare id is offered again, so that restoring
        the old record stays refused."""
        book = self.books[account_id]
        made = recorded_id(derived, book)
        if (book, made) in self.recorded or (book, derived) in self.recorded:
            return None
        free = all(i != derived for _, i in self.recorded)
        return derived if free and (book, derived) in self.deleted else made


def _is_card(account) -> bool:
    return bool(account.kind == "credit_card" and account.statement_day and account.payment_due_day)


def _is_loan(account) -> bool:
    return bool(account.kind == "loan" and account.installment and account.payment_due_day)


def _read(db: Session, accounts: list, today: date) -> _Read:
    wanted, cards, ids = [], [], []
    for account in accounts:
        a = account.id
        if _is_card(account):
            closed = last_statement(today, account.statement_day)
            cards.append(a)
            wanted += [(a, "billed", closed), (a, "billed", first_after(closed, account.statement_day)), (a, "in", closed)]
        elif _is_loan(account):
            due = next_on_or_after(today, account.payment_due_day)
            before = _month_before(due, account.payment_due_day)
            ids += [fee_transaction_id(a), interest_transaction_id(a, due)]
            wanted += [(a, "in", before), (a, "spent", before)]
    out = _Read({}, {}, {}, {}, set(), set())
    if not wanted:
        return out
    for r in db.execute(text(SUMS), dict(zip("akd", map(list, zip(*wanted))))):
        out.books[r.a] = r.book
        out.sums[r.a, r.k, r.d] = int(r.total)
        if r.k == "in":
            out.payers[r.a] = r.payer
    if cards:
        for p in db.execute(text(PLANS + " where p.account_id = any(:a) order by t.occurred_on, t.created_at"),
                            {"a": cards}).mappings():
            out.plans.setdefault(p["account_id"], []).append(SimpleNamespace(**p))
            if p["fee"]:
                ids += [installment_fee_transaction_id(p["fee_key"], n) for n in range(1, (p["months"] if p["fee_split"] else 1) + 1)]
    if ids:
        books = set(out.books.values())
        for r in db.execute(text(RECORDED), {"i": ids + [recorded_id(i, b) for i in ids for b in books], "bare": ids,
                                             "b": list(books)}):
            (out.deleted if r.deleted else out.recorded).add((r.book_id, r.id))
    return out


@dataclass
class _Statement:
    amount: int
    fee: int
    installments: list[dict]
    fees: list[dict]
    not_counted: int


def _card_statement(read: _Read, a: UUID, day: int, closes: date, today: date) -> _Statement:
    """The statement that closes on `closes`, the one before it having closed a month earlier."""
    before = last_statement(closes, day)
    owed = max(0, -read.sums[a, "billed", closes])
    unbilled = not_counted = 0
    lines, fees = [], []
    for plan in read.plans.get(a, []):
        if plan.occurred_on > closes:
            if not plan.counts_toward_limit and plan.occurred_on <= today:
                not_counted += plan.amount
            continue
        shares = parts(plan.amount, plan.months)
        done, done_before = billed(plan, day, closes), billed(plan, day, before)
        left = plan.amount - sum(shares[:done])
        unbilled += left
        if not plan.counts_toward_limit:
            not_counted += left
        if done > done_before:
            lines.append({"plan_id": plan.id, "transaction_id": plan.transaction_id, "payee": plan.payee,
                          "number": done, "months": plan.months, "amount": sum(shares[done_before:done])})
        if plan.fee:
            fee_parts = parts(plan.fee, plan.months) if plan.fee_split else [plan.fee]
            for number in range(1, min(done, len(fee_parts)) + 1):
                fee_id = read.to_record(a, installment_fee_transaction_id(plan.fee_key, number))
                if fee_id:
                    fees.append({"plan_id": plan.id, "transaction_id": fee_id, "payee": plan.payee, "amount": fee_parts[number - 1]})
    fee = sum(f["amount"] for f in fees)
    return _Statement(max(0, owed - unbilled) + fee, fee, lines, fees, not_counted)


def bill_for(db: Session, account, today: date) -> Bill | None:
    """The first of `bills_for`, the one due now; None when there's none."""
    bills = bills_for(db, account, today)
    return bills[0] if bills else None


def bills_for(db: Session, account, today: date) -> list[Bill]:
    """`today` is the book's date. A card's last statement while it has something to pay, then the next one so far;
    a loan's installment. Empty when the account has no bill: not a card or a loan, or missing a card's statement and
    repayment days or a loan's installment and payment day."""
    return bills_for_all(db, [account], today)[0]


def bills_for_all(db: Session, accounts: list, today: date) -> list[list[Bill]]:
    """Each account's bills, in the accounts' order."""
    read = _read(db, accounts, today)
    return [_bills(read, account, today) for account in accounts]


def _bills(read: _Read, account, today: date) -> list[Bill]:
    a = account.id
    owed_now = max(0, -account.balance)
    if _is_card(account):
        day = account.statement_day
        closed = last_statement(today, day)
        s = _card_statement(read, a, day, closed, today)
        paid = read.sums[a, "in", closed]
        left = max(0, s.amount - paid)
        common = {"kind": "card", "owed_now": owed_now, "interest": 0, "interest_transaction_id": None, "fee_transaction_id": None,
                  "pay_from": read.payers[a], "limit_used": max(0, owed_now - s.not_counted)}
        upcoming = first_after(closed, day)
        n = _card_statement(read, a, day, upcoming, today)
        listed = {f["transaction_id"] for f in s.fees} if left else set()
        fees = [f for f in n.fees if f["transaction_id"] not in listed]
        amount = max(0, n.amount - left)
        nxt = Bill(period_start=closed + timedelta(days=1), period_end=upcoming, due_on=first_after(upcoming, account.payment_due_day),
                   amount=amount, paid=0, remaining=amount, fee=min(amount, sum(f["amount"] for f in fees)),
                   installments=n.installments, fees=fees, statement_open=True, **common)
        if not left:
            return [nxt]
        return [Bill(period_start=last_statement(closed, day) + timedelta(days=1), period_end=closed,
                     due_on=first_after(closed, account.payment_due_day), amount=s.amount, paid=paid, remaining=left,
                     fee=s.fee, installments=s.installments, fees=s.fees, **common), nxt]
    if _is_loan(account):
        due = next_on_or_after(today, account.payment_due_day)
        before = _month_before(due, account.payment_due_day)
        paid = read.sums[a, "in", before]
        charged = -read.sums[a, "spent", before]
        owed_before = max(0, owed_now + paid - charged)        # before this period's payments and charges
        interest = monthly_interest(owed_before, account.interest_rate_bp or 0)
        installment = min(account.installment, owed_before + interest)
        fee_id = read.to_record(a, fee_transaction_id(a))
        interest_id = read.to_record(a, interest_transaction_id(a, due))
        fee = (account.installment_fee or 0) if owed_before and fee_id else 0
        to_record = min(interest, installment) if interest_id else 0
        amount = installment + fee
        return [Bill(kind="loan", period_start=before + timedelta(days=1), period_end=due, due_on=due, amount=amount,
                     paid=paid, remaining=max(0, amount - paid), owed_now=owed_now, interest=to_record,
                     interest_transaction_id=interest_id if to_record else None, fee=fee,
                     fee_transaction_id=fee_id if fee else None, pay_from=read.payers[a])]
    return []
