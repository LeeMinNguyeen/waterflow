import json
import uuid

import pytest
from api_helpers import auth, new_book_with_accounts, signed_up
from sqlalchemy import text

PATHS = {"transaction": "transactions", "account": "accounts", "contact": "contacts", "category": "categories"}


@pytest.fixture(scope="module")
def book(client):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    for name, kind in (("Food", "expense"), ("Salary", "income")):
        client.post(f"/v1/books/{bid}/categories", headers=auth(u),
                    json={"id": str(uuid.uuid4()), "name": name, "kind": kind, "color": "#2563EB"})
    return u, bid


def draft(u, bid, tool, **arguments):
    from app.domain.assistant_drafts import run
    answer, steps = run(u, uuid.UUID(bid), tool, json.dumps(arguments))
    return json.loads(answer), steps


def save(client, u, bid, steps):
    for step in steps:
        if "create" in step:
            r = client.post(f"/v1/books/{bid}/{PATHS[step['create']]}", headers=auth(u), json=step["body"])
            assert r.status_code == 201, r.text
        else:
            send = client.put if step["update"] == "transaction" else client.patch
            r = send(f"/v1/books/{bid}/{PATHS[step['update']]}/{step['id']}", headers=auth(u), json=step["body"])
            assert r.status_code == 200, r.text


def balances(client, u, bid):
    return {a["name"]: a["balance"] for a in client.get(f"/v1/books/{bid}/accounts", headers=auth(u)).json()}


def test_drafting_saves_nothing_and_each_draft_saves_as_it_is(client, book):
    u, bid = book
    before = balances(client, u, bid)
    _, spent = draft(u, bid, "draft_transaction", type="expense", amount="45000", account="cash", category="Food",
                     payee="Pho")
    _, paid = draft(u, bid, "draft_transaction", type="income", amount="1000", account="Bank", category="Salary")
    _, moved = draft(u, bid, "draft_transfer", amount="200000", from_account="Bank", to_account="Cash")
    _, card = draft(u, bid, "draft_account", name="Visa", kind="credit_card", balance="300000")
    _, lent = draft(u, bid, "draft_lending", what="i_lent", person="An", amount="70000", account="Cash")
    assert [s["create"] for s in lent] == ["contact", "transaction"]
    assert [s["create"] for s in card] == ["account", "transaction"]
    assert balances(client, u, bid) == before

    for steps in (spent, paid, moved, card, lent, lent):              # a draft sent twice is saved once
        save(client, u, bid, steps)
    assert balances(client, u, bid) == {"Cash": before["Cash"] - 45_000 + 200_000 - 70_000,
                                        "Bank": before["Bank"] + 1_000 - 200_000, "Visa": -300_000, "An": 70_000}

    _, back = draft(u, bid, "draft_lending", what="they_repaid_me", person="an", amount="20000", account="Cash")
    _, borrowed = draft(u, bid, "draft_lending", what="i_borrowed", person="Binh", amount="5000", account="Cash")
    save(client, u, bid, back + borrowed)
    after = balances(client, u, bid)
    assert (after["An"], after["Binh"]) == (50_000, -5_000)


@pytest.mark.parametrize("tool, arguments, says", [
    ("draft_transaction", {"type": "expense", "amount": "45.000", "account": "Cash"}, "decimals"),
    ("draft_transaction", {"type": "expense", "amount": "45,000", "account": "Cash"}, "amount"),
    ("draft_transaction", {"type": "expense", "amount": "0", "account": "Cash"}, "above zero"),
    ("draft_transaction", {"type": "expense", "amount": "9999999999999999", "account": "Cash"}, "above zero"),
    ("draft_transaction", {"type": "expense", "amount": "-5", "account": "Cash"}, "amount"),
    ("draft_transaction", {"type": "expense", "amount": "5", "account": "Wallet"}, "there is no account"),
    ("draft_transfer", {"amount": "5", "from_account": "Cash", "to_account": "Cash"}, "two different"),
    ("draft_transfer", {"amount": "5", "from_account": "Cash", "to_account": "Bank", "received": "6"}, "one amount"),
    ("draft_lending", {"what": "they_repaid_me", "person": "Nobody", "amount": "5", "account": "Cash"}, "nobody"),
    ("draft_account", {"name": "Bank", "kind": "cash"}, "already one"),
    ("draft_account", {"name": "BANK", "kind": "cash"}, "already one"),
    ("draft_transaction", {"type": "expense", "amount": "5", "account": "Cash", "payee": "a\u202eb"}, "control"),
    ("draft_person", {"name": "Chi", "currency": "ZZZ"}, "no currency"),
    ("add_transaction", {}, "no such tool"),
])
def test_a_wrong_request_drafts_nothing(book, tool, arguments, says):
    answer, steps = draft(*book, tool, **arguments)
    assert steps == [] and says in answer["error"]


def test_an_unknown_category_is_refused_with_the_list_and_how_to_make_one(book):
    answer, steps = draft(*book, "draft_transaction", type="income", amount="5", account="Cash", category="Food")
    assert steps == [] and "Salary" in answer["error"] and "new_category" in answer["error"]


def test_a_new_category_is_drafted_with_its_record_and_saved_once(client, book):
    u, bid = book
    vet = {"type": "expense", "amount": "5", "account": "Cash", "new_category": "Thú cưng",
           "new_category_under": "food", "payee": "Vet"}
    answer, steps = draft(u, bid, "draft_transaction", **vet)
    assert [s["create"] for s in steps] == ["category", "transaction"]
    assert steps[0]["shows"] == {"name": "Thú cưng", "under": "Food", "kind": "expense"}
    assert steps[1]["shows"]["category"] == "Food > Thú cưng"
    assert steps[1]["body"]["category_id"] == steps[0]["body"]["id"]
    _, twin = draft(u, bid, "draft_transaction", **(vet | {"payee": "Vet again"}))
    assert twin[0]["body"]["id"] == steps[0]["body"]["id"]
    save(client, u, bid, steps + twin)
    names = [c["name"] for c in client.get(f"/v1/books/{bid}/categories", headers=auth(u)).json()]
    assert names.count("Thú cưng") == 1

    for same in ("THÚ CƯNG", "thu cung"):
        _, again = draft(u, bid, "draft_transaction", **(vet | {"new_category": same, "new_category_under": None}))
        assert [s["create"] for s in again] == ["transaction"] and again[0]["body"]["category_id"] == steps[0]["body"]["id"]


def test_blank_category_fields_count_as_left_out(book):
    _, steps = draft(*book, "draft_transaction", type="expense", amount="5", account="Cash", category="",
                     new_category="", new_category_under="")
    assert [s["create"] for s in steps] == ["transaction"]


def test_a_new_category_never_takes_a_name_that_could_not_be_saved(client, book):
    u, bid = book
    made = str(uuid.uuid4())
    path = f"/v1/books/{bid}/categories"
    client.post(path, headers=auth(u), json={"id": made, "name": "Bò", "kind": "expense"})
    _, butter = draft(u, bid, "draft_transaction", type="expense", amount="5", account="Cash", new_category="Bơ")
    assert [s["create"] for s in butter] == ["category", "transaction"]
    answer, steps = draft(u, bid, "draft_transaction", type="income", amount="5", account="Cash", new_category="Bò")
    assert steps == [] and "another type" in answer["error"]
    assert client.patch(f"{path}/{made}", headers=auth(u), json={"version": 1, "archived": True}).status_code == 200
    answer, steps = draft(u, bid, "draft_transaction", type="expense", amount="5", account="Cash", new_category="bò")
    assert steps == [] and "archived" in answer["error"]


@pytest.mark.parametrize("arguments, says", [
    ({"new_category": "Pets", "new_category_under": "Nowhere"}, "there is no expense category"),
    ({"new_category": "Pets", "category": "Food"}, "not both"),
])
def test_a_new_category_that_makes_no_sense_is_refused(book, arguments, says):
    answer, steps = draft(*book, "draft_transaction", type="expense", amount="5", account="Cash", **arguments)
    assert steps == [] and says in answer["error"]


def test_a_blank_new_value_still_clears_in_an_edit():
    from app.domain.assistant_drafts import Transaction
    from app.domain.assistant_edits import TransactionEdit
    edit = TransactionEdit(date="2026-01-01", amount="5", new_note="", account="")
    assert edit.new_note == "" and edit.account is None
    assert Transaction(type="expense", amount="5", account="Cash", category="", date="").category is None


def test_two_currencies_take_both_amounts(client, book):
    u, bid = book
    _, usd = draft(u, bid, "draft_account", name="Dollars", kind="cash", currency="USD", balance="100.50")
    save(client, u, bid, usd)
    assert balances(client, u, bid)["Dollars"] == 10_050
    answer, _ = draft(u, bid, "draft_transfer", amount="10", from_account="Dollars", to_account="Cash")
    assert "say what arrives in VND" in answer["error"]
    _, steps = draft(u, bid, "draft_transfer", amount="10.25", from_account="Dollars", to_account="Cash",
                     received="260000")
    assert [e["amount"] for e in steps[0]["body"]["entries"]] == [-1025, 260_000]
    save(client, u, bid, steps)


def test_only_someone_who_can_write_the_book_gets_a_draft(client, database, book):
    u, bid = book
    stranger = signed_up(client)
    arguments = {"type": "expense", "amount": "5", "account": "Cash"}
    answer, steps = draft(stranger, bid, "draft_transaction", **arguments)
    assert steps == [] and answer["error"] == "this book can't be read"
    with database.connect() as c:
        c.execute(text("insert into book_members (book_id, user_id, role, accepted_at)"
                       " values (:b, :u, 'viewer', now())"), {"b": bid, "u": stranger})
    answer, steps = draft(stranger, bid, "draft_transaction", **arguments)
    assert steps == [] and "only read" in answer["error"]


def test_the_definitions_name_every_tool():
    from app.domain.assistant_drafts import TOOLS, definitions
    assert [d["function"]["name"] for d in definitions()] == list(TOOLS)


def test_two_drafts_for_one_new_person_both_save(client, book):
    u, bid = book
    _, lunch = draft(u, bid, "draft_lending", what="i_lent", person="Dung", amount="70000", account="Cash")
    _, taxi = draft(u, bid, "draft_lending", what="i_lent", person="dung", amount="30000", account="Cash")
    save(client, u, bid, lunch + taxi)
    assert balances(client, u, bid)["Dung"] == 100_000
    r = client.get(f"/v1/books/{bid}/contacts", headers=auth(u)).json()
    person = next(c for c in r if c["name"] == "Dung")
    client.patch(f"/v1/books/{bid}/contacts/{person['id']}", headers=auth(u),
                 json={"version": person["version"], "name": "Dung B"})
    _, again = draft(u, bid, "draft_lending", what="i_lent", person="Dung", amount="1", account="Cash")
    _, more = draft(u, bid, "draft_lending", what="i_lent", person="Dung", amount="2", account="Cash")
    assert again[0]["body"]["id"] == more[0]["body"]["id"] != person["id"]
    save(client, u, bid, again + more)
    assert (balances(client, u, bid)["Dung"], balances(client, u, bid)["Dung B"]) == (3, 100_000)


def test_the_card_shows_what_will_be_saved(client, book):
    u, bid = book
    food = next(c for c in client.get(f"/v1/books/{bid}/categories", headers=auth(u)).json() if c["name"] == "Food")
    r = client.post(f"/v1/books/{bid}/categories", headers=auth(u), json={
        "id": str(uuid.uuid4()), "name": "Coffee", "kind": "expense", "parent_id": food["id"], "color": "#2563EB"})
    assert r.status_code == 201, r.text
    before = balances(client, u, bid)["Cash"]
    _, steps = draft(u, bid, "draft_transaction", type="refund", amount="9", account="Cash", category="coffee")
    assert steps[0]["shows"]["category"] == "Food > Coffee"
    save(client, u, bid, steps)
    assert balances(client, u, bid)["Cash"] == before + 9


@pytest.mark.parametrize("what, cash, theirs", [
    ("i_lent", -260_000, 1000), ("i_borrowed", 260_000, -1000),
    ("they_repaid_me", 260_000, -1000), ("i_repaid_them", -260_000, 1000),
])
def test_lending_to_someone_in_another_currency(client, what, cash, theirs):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    _, who = draft(u, bid, "draft_person", name="Sam", currency="USD")
    save(client, u, bid, who)
    before = balances(client, u, bid)["Cash"]
    _, steps = draft(u, bid, "draft_lending", what=what, person="Sam", amount="260000", account="Cash",
                     in_their_currency="10")
    save(client, u, bid, steps)
    after = balances(client, u, bid)
    assert (after["Cash"] - before, after["Sam"]) == (cash, theirs)


def listed(client, u, bid):
    return client.get(f"/v1/books/{bid}/transactions", headers=auth(u)).json()["items"]


def test_an_edit_changes_what_it_names(client):
    u = signed_up(client, name="edna")
    bid, _ = new_book_with_accounts(client, u)
    _, steps = draft(u, bid, "draft_transaction", type="expense", amount="45000", account="Cash", payee="Pho",
                     note="lunch", date="2026-10-05")
    save(client, u, bid, steps)
    found = {"date": "2026-10-05", "amount": "45000"}

    _, edit = draft(u, bid, "draft_transaction_edit", **found, new_amount="50000", new_account="Bank")
    assert edit[0]["shows"]["was"]["amount"] == "45,000 VND" and edit[0]["shows"]["now"]["amount"] == "50,000 VND"
    assert listed(client, u, bid)[-1]["version"] == 1                      # nothing is saved yet
    save(client, u, bid, edit)
    saved = next(t for t in listed(client, u, bid) if t["payee"] == "Pho")
    assert saved["note"] == "lunch"
    assert (saved["payee"], saved["entries"][0]["amount"], saved["occurred_on"]) == ("Pho", -50_000, "2026-10-05")
    assert balances(client, u, bid) == {"Cash": 1_000_000, "Bank": 4_950_000}

    _, again = draft(u, bid, "draft_transaction_edit", date="2026-10-05", amount="50000", new_note="dinner")
    assert again[0]["body"]["note"] == "dinner"
    r = client.put(f"/v1/books/{bid}/transactions/{edit[0]['id']}", headers=auth(u), json=edit[0]["body"])
    assert r.status_code == 409                                            # an older version

    for tool, arguments in (("draft_account_edit", {"account": "Cash", "new_name": "Wallet"}),
                            ("draft_person", {"name": "Tom"})):
        _, steps = draft(u, bid, tool, **arguments)
        save(client, u, bid, steps)
    _, steps = draft(u, bid, "draft_person_edit", person="tom", new_name="Thomas")
    save(client, u, bid, steps)
    people = client.get(f"/v1/books/{bid}/contacts", headers=auth(u)).json()
    assert [(p["name"], p["note"]) for p in people] == [("Thomas", None)]
    accounts = client.get(f"/v1/books/{bid}/accounts", headers=auth(u)).json()
    assert next(a for a in accounts if a["name"] == "Wallet")["note"] is None


@pytest.mark.parametrize("arguments, says", [
    ({"amount": "7", "new_payee": "x"}, "there is no transaction"),
    ({"amount": "300", "new_note": None}, "what to change"),
    ({"amount": "300.000", "new_amount": "5"}, "there is no transaction"),
])
def test_an_edit_that_cannot_be_prepared(client, arguments, says):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    _, steps = draft(u, bid, "draft_transaction", type="expense", amount="300", account="Cash", date="2026-10-06")
    save(client, u, bid, steps)
    answer, steps = draft(u, bid, "draft_transaction_edit",
                          **{"date": "2026-10-06", "new_payee": None, **arguments})
    assert steps == [] and says in answer["error"]


def test_two_that_look_alike_are_not_guessed_between(client):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    for account in ("Cash", "Bank"):
        _, steps = draft(u, bid, "draft_transaction", type="expense", amount="20", account=account, date="2026-10-07")
        save(client, u, bid, steps)
    which = {"date": "2026-10-07", "amount": "20", "new_payee": "Kem"}
    answer, steps = draft(u, bid, "draft_transaction_edit", **which)
    assert steps == [] and "several transactions match" in answer["error"]
    _, steps = draft(u, bid, "draft_transaction_edit", account="bank", **which)
    assert steps[0]["body"]["entries"][0]["amount"] == -20


def test_an_account_with_a_balance_saves_twice_over(client):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    _, steps = draft(u, bid, "draft_account", name="Visa", kind="credit_card", balance="300")
    assert [s["create"] for s in steps] == ["account", "transaction"]
    save(client, u, bid, steps + steps)
    opening = next(t for t in listed(client, u, bid) if t["entries"][0]["amount"] == -300)
    assert (opening["type"], opening["note"], opening["ai_added_for"]) == ("opening_balance", None, None)


def test_an_account_is_found_by_its_type_when_only_one_has_it(client):
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    path = f"/v1/books/{bid}/accounts"
    for name, kind in (("Ví", "savings"), ("Tiền mặt", "other_asset")):
        client.post(path, headers=auth(u), json={"id": str(uuid.uuid4()), "name": name, "kind": kind, "currency": "VND"})
    _, moved = draft(u, bid, "draft_transfer", amount="5", from_account="Bank", to_account="savings")
    assert moved[0]["shows"]["to_account"] == "Ví"
    client.post(path, headers=auth(u), json={"id": str(uuid.uuid4()), "name": "Két", "kind": "savings", "currency": "VND"})
    answer, steps = draft(u, bid, "draft_transfer", amount="5", from_account="Bank", to_account="savings")
    assert steps == [] and "Két" in answer["error"]
    _, spent = draft(u, bid, "draft_transaction", type="expense", amount="5", account="tiền mặt")
    assert spent[0]["shows"]["account"] == "Tiền mặt"       # a name wins over a type
