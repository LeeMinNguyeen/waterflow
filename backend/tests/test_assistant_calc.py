import json
from decimal import Decimal as D

import pytest

PLACES = {"VND": 0, "USD": 2}


@pytest.fixture(scope="module", autouse=True)
def calculator(database):
    """Imported once the tests' database is named: the module chain reads DATABASE_URL."""
    global calc
    from app.domain import assistant_calc as calc


def test_figures_typed_and_returned():
    assert calc.typed_figures("Ăn hết 50k, 1,5 triệu và 2tr") == {D(50_000), D(1_500_000), D(2_000_000)}
    assert calc.typed_figures("1.500.000 or 1 250,50") >= {D(1_500_000), D("1250.50")}
    assert calc.typed_figures("1.500") == {D(1500), D("1.500")}
    assert calc.typed_figures("12.5 usd, 3 meals") == {D("12.5"), D(3)}
    answer = json.dumps({"spent": "-1,500.25 USD", "records": 4, "note": "paid 9,000 VND back", "on": "2026-10-01",
                         "nested": [{"change": "7 VND"}], "saved": True})
    assert calc.answer_figures(answer) == {D("1500.25"), D(4), D(7)}


def calculate(operation, *numbers, known=("100", "250", "1000000", "0")):
    return json.loads(calc.run(json.dumps({"operation": operation, "numbers": list(numbers)}), set(map(D, known)), PLACES))


def test_each_operation():
    assert calculate("add", "100 VND", "250 VND") == {"result": "350 VND"}
    assert calculate("subtract", "1,000,000 VND", "250 VND", "100 VND") == {"result": "999,650 VND"}
    assert calculate("multiply", "1,000,000 VND", "17%") == {"result": "170,000 VND"}
    assert calculate("multiply", "250 USD", "3") == {"result": "750.00 USD"}
    assert calculate("divide", "1000000 VND", "7") == {"result": "142,857 VND"}
    assert calculate("divide", "250 VND", "100 VND") == {"result": "2.5"}
    assert calculate("percent", "100 VND", "250 VND") == {"result": "40%"}
    assert calculate("difference", "100 VND", "250 VND") == {"result": "150 VND", "percent_change": "150%"}
    assert calculate("add", "100", "250") == {"result": "350"}


def test_refusals_say_what_is_wrong():
    for operation, numbers, part in (
            ("add", ("100", "999"), "not in the user's message"),
            ("add", ("100", "3"), "not in the user's message"),          # a count is only for multiply and divide
            ("divide", ("7", "100"), "not in the user's message"),       # and only as what divides
            ("multiply", ("100", "1001"), "not in the user's message"),
            ("add", ("100", "15%"), "percent can only"),
            ("add", ("100 VND", "250 USD"), "each currency"),
            ("add", ("100 XXX", "250 XXX"), "no currency XXX"),
            ("add", ("100", "2+2"), "isn't a number"),
            ("add", ("100", "1.000.000"), "isn't a number"),
            ("multiply", ("100 VND", "250 VND"), "multiplied"),
            ("percent", ("100", "0"), "divide by zero"),
            ("percent", ("100", "100", "100"), "two numbers")):
        assert part in calculate(operation, *numbers)["error"], (operation, numbers)
    assert "error" in json.loads(calc.run('{"operation": "power", "numbers": ["1", "1"]}', set(), PLACES))
    assert "error" in json.loads(calc.run("not json", set(), PLACES))


def test_a_result_can_be_used_again():
    known = {D(100), D(250)}
    first = calc.run('{"operation": "add", "numbers": ["100", "250"]}', known, PLACES)
    known |= calc.answer_figures(json.dumps({"result": "350 VND"}))
    assert calculate("multiply", "350 VND", "2", known=known) == {"result": "700 VND"}
    assert json.loads(first) == {"result": "350"}
