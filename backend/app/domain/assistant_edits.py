"""Edits the Assistant may prepare. Nothing is deleted or closed, and what a model doesn't name stays as it is.

The model has no ids: a transaction is found by its date and amount, and must be the only one. Each body carries the
version read, so an edit saved after someone else's is refused."""
from pydantic import Field

from app.domain.assistant_book import Amount, Arguments, Book, Day, Longer, Refused, Words, draft, entry

LISTED = 10


class TransactionEdit(Arguments):
    date: Day = Field(description="The transaction's date now")
    amount: Amount = Field(description="Its amount now, without a sign")
    account: Words | None = Field(None, description="One of its accounts, to tell matches apart")
    payee: Words | None = Field(None, description="Its payee now, to tell matches apart")
    new_amount: Amount | None = Field(None, description="Only if the amount changes")
    new_date: Day | None = Field(None, description="Only if the date changes")
    new_account: Words | None = Field(None, description="Only if the account changes")
    new_category: Words | None = Field(None, description="Only if the category changes")
    new_payee: Longer | None = Field(None, description="Only if the payee changes")
    new_note: Longer | None = Field(None, description="Only if the note changes")


class AccountEdit(Arguments):
    account: Words
    new_name: Words | None = None
    new_note: Longer | None = None


class PersonEdit(Arguments):
    person: Words
    new_name: Words | None = None
    new_note: Longer | None = None


FIND = """
select t.id, t.type::text as type, t.occurred_on, t.occurred_time, t.posted_on, t.counted_on, t.category_id, t.payee,
       t.note, t.version, case when up.id is null then c.name else up.name || ' > ' || c.name end as category,
       exists (select 1 from installment_plans p where p.transaction_id = t.id) as installments,
       (select jsonb_agg(jsonb_build_object('account_id', e.account_id, 'amount', e.amount, 'account', a.name,
                                            'currency', a.currency) order by e.amount)
          from entries e join accounts a on a.id = e.account_id where e.transaction_id = t.id) as entries
  from transactions t left join categories c on c.id = t.category_id left join categories up on up.id = c.parent_id
 where t.book_id = :b and t.occurred_on = :d and t.type in ('expense', 'income', 'refund', 'transfer')
   and exists (select 1 from entries e join accounts a on a.id = e.account_id join currencies u on u.code = a.currency
                where e.transaction_id = t.id and u.minor_unit >= :decimals
                  and abs(e.amount) = cast(:amount as numeric) * power(10::numeric, u.minor_unit))
   and (cast(:account as text) is null or exists (select 1 from entries e join accounts a on a.id = e.account_id
                where e.transaction_id = t.id and lower(a.name) = lower(cast(:account as text))))
   and (cast(:payee as text) is null or lower(btrim(t.payee)) = lower(cast(:payee as text)))
 order by t.occurred_time, t.created_at
 limit :n"""


def _shown(book: Book, type_: str, on, entries: list, category, payee, note) -> dict:
    out, into = entries[0], entries[-1]
    transfer = type_ == "transfer"
    received = transfer and out["currency"] != into["currency"]
    return {k: v for k, v in {
        "type": type_, "date": on, "amount": book.money(abs(out["amount"]), out["currency"]), "account": out["account"],
        "to_account": into["account"] if transfer else None,
        "amount_received": book.money(into["amount"], into["currency"]) if received else None,
        "category": category, "payee": payee, "note": note}.items() if v not in (None, "")}


def _find(book: Book, a: TransactionEdit):
    rows = book.rows(FIND, d=a.date, amount=a.amount, decimals=len(a.amount.partition(".")[2]), account=a.account,
                     payee=a.payee, n=LISTED)
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise Refused("there is no transaction of that amount on that date")
    listed = "; ".join(str(_shown(book, r.type, r.occurred_on.isoformat(), r.entries, r.category, r.payee, r.note))
                       for r in rows)
    raise Refused(f"several transactions match, say which account or payee, or edit it in the app: {listed}")


def transaction(book: Book, a: TransactionEdit) -> list[dict]:
    changes = (a.new_amount, a.new_date, a.new_account, a.new_category, a.new_payee, a.new_note)
    if all(c is None for c in changes):
        raise Refused("say what to change")
    t = _find(book, a)
    transfer = t.type == "transfer"
    if t.installments and (a.new_amount or a.new_date or a.new_account):
        raise Refused("this purchase is paid in installments: change its amount, date or account in the app")
    if a.new_date and (t.posted_on or t.counted_on):
        raise Refused("this one is billed or counted in another month: change its date in the app")
    entries = [dict(e) for e in t.entries]
    if a.new_account:
        if transfer or t.posted_on:
            raise Refused("change this one's account in the app")
        account = book.account(a.new_account)
        if account.currency != entries[0]["currency"]:
            raise Refused("the new account has another currency: change it in the app")
        entries[0] |= {"account_id": str(account.id), "account": account.name}
    if a.new_amount:
        if entries[0]["currency"] != entries[-1]["currency"]:
            raise Refused("a transfer between currencies has two amounts: change it in the app")
        amount = book.minor(a.new_amount, entries[0]["currency"])
        for e in entries:
            e["amount"] = amount if e["amount"] > 0 else -amount
    category_id, category = t.category_id, t.category
    if a.new_category:
        if transfer:
            raise Refused("change a transfer's label in the app")
        found = book.category(a.new_category, "income" if t.type == "income" else "expense")
        category_id, category = found.id, found.name
    on = (a.new_date or t.occurred_on).isoformat()
    payee = t.payee if a.new_payee is None else a.new_payee
    note = t.note if a.new_note is None else a.new_note or None
    body = {"version": t.version, "type": t.type, "occurred_on": on,
            "occurred_time": t.occurred_time.isoformat(),
            "posted_on": t.posted_on and t.posted_on.isoformat(),
            "counted_on": t.counted_on and t.counted_on.isoformat(),
            "category_id": category_id and str(category_id), "payee": payee or None, "note": note,
            "entries": [entry(e["account_id"], e["amount"]) for e in entries]}
    shows = {"was": _shown(book, t.type, t.occurred_on.isoformat(), t.entries, t.category, t.payee, t.note),
             "now": _shown(book, t.type, on, entries, category, payee, note)}
    return [draft("transaction", body, shows, edit_of=str(t.id))]


def _renamed(kind: str, book: Book, row, a, among: str) -> list[dict]:
    if a.new_name is None and a.new_note is None:
        raise Refused("say what to change")
    if a.new_name and a.new_name != row.name:
        book.name_is_free(a.new_name, among, but=row.id)
    note = row.note if a.new_note is None else a.new_note
    body = {"version": row.version, "name": a.new_name or row.name, "note": note}
    shows = {"was": {"name": row.name, "note": row.note or ""}, "now": {"name": body["name"], "note": note or ""}}
    return [draft(kind, body, shows, edit_of=str(row.id))]


def account(book: Book, a: AccountEdit) -> list[dict]:
    found = book.account(a.account)
    row = book.rows("select id, name, note, version from accounts where book_id = :b and id = :i", i=found.id)[0]
    return _renamed("account", book, row, a, "accounts")


def person(book: Book, a: PersonEdit) -> list[dict]:
    found = book.person(a.person)
    if not found:
        raise Refused(f"there is nobody called {a.person!r} in this book")
    row = book.rows("select id, name, note, version from contacts where book_id = :b and id = :i", i=found.id)[0]
    return _renamed("contact", book, row, a, "contacts")


TOOLS = {
    "draft_transaction_edit": (TransactionEdit, transaction,
                               "Prepare a change to ONE record that exists, only when the user asks. It is found by the"
                               " date and amount it has now; give only the new_ values that change."),
    "draft_account_edit": (AccountEdit, account,
                           "Prepare a new name or note for an account, only when the user asks. Not its balance."),
    "draft_person_edit": (PersonEdit, person, "Prepare a new name or note for a person, only when the user asks."),
}
