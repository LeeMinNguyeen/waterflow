import json
import unicodedata
from decimal import Decimal as D

import pytest

PLACES = {"VND": 0, "USD": 2, "KWD": 3}


@pytest.fixture(scope="module", autouse=True)
def calculator(database):
    """Imported once the tests' database is named: the module chain reads DATABASE_URL."""
    global calc
    from app.domain import assistant_calc as calc


def typed(message):
    return calc.typed_figures(message)


@pytest.mark.parametrize("message, figures", [
    ("50000đ", {(50_000, "VND")}), ("50.000đ", {(50_000, "VND"), (50, "VND")}), ("50000VND", {(50_000, "VND")}),
    ("100usd", {(100, "USD")}), ("1500000đồng", {(1_500_000, "VND")}), ("50kđ", {(50_000, "VND")}),
    ("Ăn hết 50k, 1,5 triệu và 2tr", {(50_000, None), (1_500_000, None), (2_000_000, None)}),
    ("1tr5", {(1_500_000, None)}), ("2tr300", {(2_300_000, None)}), ("1 tỉ", {(10**9, None)}),
    ("2 triệu rưỡi", {(2_500_000, None)}), ("1 million", {(10**6, None)}), ("3 meals", {(3, None)}),
    (unicodedata.normalize("NFD", "2 triệu"), {(2_000_000, None)}),
    ("1.500", {(1500, None), (D("1.5"), None)}), ("12.5 usd", {(D("12.5"), "USD")}),
    ("1tr50k", {(1_050_000, None)}), ("20 trieu", {(20 * 10**6, None)}), ("1.5 millions", {(1_500_000, None)}),
    ("5 nghin", {(5000, None)}), ("5m2", {(5, None)}), ("2k5", {(2500, None)}), ("-500k", {(500_000, None), (-500_000, None)})])
def test_figures_as_typed(message, figures):
    assert typed(message) == {(D(v), u) for v, u in figures}


def test_a_spaced_number_is_read_both_ways():
    assert {(D(3_500_000), None), (D(500_000), None)} <= typed("mua 3 500k")


@pytest.mark.parametrize("message, meant", [("2 triệu 500, chi 1tr", 2_500_000), ("2 triệu 5", 2_500_000),
                                            ("1 tỷ 2", 1_200_000_000), ("1 triệu 50 nghìn", 1_050_000),
                                            ("iphone 15 100000đ", 100_000)])
def test_a_remainder_after_a_space_is_understood(message, meant):
    assert D(meant) in {v for v, _ in typed(message)}


def test_figures_returned():
    answer = json.dumps({"spent": "-1,500.25 USD", "records": 4, "note": "paid 9,000 VND back", "on": "2026-10-01",
                         "nested": [{"change": "7 VND"}], "saved": True})
    assert calc.answer_figures(answer) == {(D("-1500.25"), "USD"), (D(4), "count"), (D(7), "VND")}


KNOWN = [("100", "VND"), ("250", "VND"), ("1000000", "VND"), ("250", "USD"), ("50000", None), ("20000", None),
         ("26", "count"), ("-500", "VND"), ("0", "VND"), ("1.500", "KWD")]


def calculate(operation, *numbers, known=None):
    known = {(D(v), u) for v, u in KNOWN} if known is None else known
    return json.loads(calc.run(json.dumps({"operation": operation, "numbers": list(numbers)}), known, PLACES))


def test_each_operation():
    assert calculate("add", "100 VND", "250 VND") == {"result": "350 VND"}
    assert calculate("add", "100", "1,000,000") == {"result": "1,000,100 VND"}
    assert calculate("add", "50000", "20000") == {"result": "70,000"}
    assert calculate("subtract", "1,000,000 VND", "250 VND", "100 VND") == {"result": "999,650 VND"}
    assert calculate("add", "-500 VND", "100 VND") == {"result": "-400 VND"}
    assert calculate("multiply", "1,000,000 VND", "17%") == {"result": "170,000 VND"}
    assert calculate("multiply", "250 USD", "3") == {"result": "750.00 USD"}
    assert calculate("multiply", "1.500 KWD", "3") == {"result": "4.500 KWD"}
    assert calculate("divide", "1000000 VND", "7") == {"result": "142,857 VND"}
    assert calculate("divide", "250 VND", "100 VND") == {"result": "2.5"}
    assert calculate("percent", "100 VND", "250 VND") == {"result": "40%"}
    assert calculate("difference", "100 VND", "250 VND") == {"result": "150 VND", "percent_change": "150%"}
    assert calculate("multiply", "0 VND", "17%") == {"result": "0 VND"}


def test_refusals_say_what_is_wrong():
    for operation, numbers, part in (
            ("add", ("100", "999"), "not in the user's message"),
            ("add", ("100", "3"), "not in the user's message"),          # a count is only for multiply and divide
            ("divide", ("7", "100"), "not in the user's message"),       # and only as what divides
            ("multiply", ("100", "1001"), "not in the user's message"),
            ("multiply", ("987", "654"), "nothing to work out"),
            ("add", ("500 VND", "100 VND"), "not in the user's message"),        # the sign is part of the figure
            ("add", ("26 VND", "100 VND"), "not in the user's message"),         # a count isn't money
            ("add", ("26", "100 VND"), "count"),
            ("add", ("100", "15%"), "can only be multiplied"),
            ("multiply", ("100 VND", "123456789%"), "can only be multiplied"),
            ("add", ("100 VND", "250 USD"), "each currency"),
            ("add", ("100 VND", "250"), "which currency"),
            ("add", ("100 XXX", "250 XXX"), "no currency XXX"),
            ("add", ("50.000 VND", "20.000 VND"), "thousands separators"),
            ("divide", ("50.000", "2"), "thousands separators"),
            ("add", ("100", "2+2"), "isn't a number"),
            ("add", ("100", "1,5"), "isn't a number"),
            ("add", ("100", "1.000.000"), "isn't a number"),
            ("multiply", ("100 VND", "250 VND"), "multiplied"),
            ("percent", ("100 VND", "0 VND"), "divide by zero"),
            ("percent", ("100", "100", "100"), "two numbers")):
        got = calculate(operation, *numbers)
        assert part in got.get("error", ""), (operation, numbers, got)
    assert "thousands" in calculate("add", "50.000", "20000", known=typed("50.000 và 20000"))["error"]
    assert calculate("multiply", "1.125", "2", known={(D("1.125"), None)}) == {"result": "2.25"}
    assert "error" in json.loads(calc.run('{"operation": "power", "numbers": ["1", "1"]}', set(), PLACES))
    assert "error" in json.loads(calc.run("not json", set(), PLACES))


def test_a_result_made_from_a_count_stays_a_count():
    known = {(D(26), "count"), (D(100), "VND")}
    assert calculate("multiply", "26", "1", known=known) == {"result": "26"}
    assert "not in the user's message" in calculate("add", "26 VND", "100 VND", known=known)["error"]


def test_a_result_can_be_used_again():
    known = typed("100k and 250k")
    assert calculate("add", "100000", "250000", known=known) == {"result": "350,000"}
    assert calculate("divide", "350,000", "7", known=known) == {"result": "50,000"}
