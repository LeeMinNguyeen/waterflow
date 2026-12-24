import json

import pytest

PLACES = {"VND": 0, "USD": 2, "KWD": 3}


@pytest.fixture(scope="module", autouse=True)
def calculator(database):
    """Imported once the tests' database is named: the module chain reads DATABASE_URL."""
    global calc
    from app.domain import assistant_calc as calc


def calculate(operation, *numbers):
    return json.loads(calc.run(json.dumps({"operation": operation, "numbers": list(numbers)}), PLACES))


def test_each_operation():
    assert calculate("add", "100 VND", "250đ") == {"result": "350 VND"}
    assert calculate("add", "100", "1,000,000 VND") == {"result": "1,000,100 VND"}
    assert calculate("add", "50000", "20000") == {"result": "70,000"}
    assert calculate("subtract", "1,000,000 VND", "250 VND", "100 VND") == {"result": "999,650 VND"}
    assert calculate("add", "-500 VND", "100 VND") == {"result": "-400 VND"}
    assert calculate("multiply", "1,000,000 VND", "17%") == {"result": "170,000 VND"}
    assert calculate("multiply", "250 USD", "3") == {"result": "750.00 USD"}
    assert calculate("multiply", "1.500 KWD", "3") == {"result": "4.500 KWD"}
    assert calculate("multiply", "1.1250", "2") == {"result": "2.25"}
    assert calculate("multiply", "0 VND", "-17%") == {"result": "0 VND"}
    assert calculate("divide", "1000000 VND", "7") == {"result": "142,857 VND"}
    assert calculate("divide", "250 VND", "100 VND") == {"result": "2.5"}
    assert calculate("percent", "100 VND", "250 VND") == {"result": "40%"}
    assert calculate("difference", "100 VND", "250 VND") == {"result": "150 VND", "percent_change": "150%"}


def test_refusals_say_what_is_wrong():
    for operation, numbers, part in (
            ("add", ("100", "15%"), "can only be multiplied"),
            ("add", ("100 VND", "250 USD"), "each currency"),
            ("add", ("100 XXX", "250 XXX"), "no currency XXX"),
            ("add", ("50.000 VND", "20.000 VND"), "thousands separators"),
            ("divide", ("50.000", "2"), "thousands separators"),
            ("add", ("100", "2+2"), "isn't a number"),
            ("add", ("100", "1,5"), "isn't a number"),
            ("multiply", ("1,125%", "100 VND"), "isn't a number"),
            ("multiply", ("0,125", "100"), "isn't a number"),
            ("add", ("0,500 KWD", "1.000 KWD"), "isn't a number"),
            ("add", ("100", "1.000.000"), "isn't a number"),
            ("add", ("1" * 31, "1"), "isn't a number"),
            ("multiply", ("100 VND", "250 VND"), "multiplied"),
            ("divide", ("100", "0"), "divide by zero"),
            ("percent", ("100", "100", "100"), "two numbers"),
            ("multiply", ("9" * 30,) * 100, "too large")):
        got = calculate(operation, *numbers)
        assert part in got.get("error", ""), (operation, numbers, got)
    assert "error" in json.loads(calc.run('{"operation": "power", "numbers": ["1", "1"]}', PLACES))
    assert "error" in json.loads(calc.run("not json", PLACES))
