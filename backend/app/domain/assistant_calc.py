"""The Assistant's calculator: exact arithmetic, only on figures the chat already has.

An amount must be in the user's words or in a read tool's answer, so a model can't get an exact result from a figure it
made up. A count to multiply or divide by, and a percent to multiply by, need not be."""
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import Field, ValidationError

from app.domain.assistant_tools import Arguments, compact

MAX_COUNT = 1000
MAX_DIGITS = 30
# An amount as a tool writes it: "-1,500.25 USD", or "12.5%" from this tool.
TOOL_FIGURE = re.compile(r"(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?) ?([A-Z]{3}|%)")
GIVEN = re.compile(r"(-?\d+(?:\.\d+)?) ?([A-Z]{3}|%|đ|₫)?")
# A number as a person types one, with the word that scales it.
TYPED = re.compile(r"(\d+(?:[.,  ]\d{3})*(?:[.,]\d+)?)\s*(k|nghìn|ngàn|triệu|tr|tỷ|m)?(?![^\W\d])", re.IGNORECASE)
SCALE = {"k": 3, "nghìn": 3, "ngàn": 3, "tr": 6, "triệu": 6, "m": 6, "tỷ": 9}


class Refused(Exception):
    """Said to the model, with what to do next."""


class Calculation(Arguments):
    operation: Literal["add", "subtract", "multiply", "divide", "percent", "difference"] = Field(
        description="subtract: the first less the others. percent: what percent the first is of the second. "
                    "difference: how much the second is above the first")
    numbers: list[str] = Field(min_length=2, max_length=100, description=
                               "Amounts as a tool wrote them, such as '1,200.50 USD'. To multiply or divide also a count,"
                               " such as '12'; to multiply also a percent, such as '15%'")


def definitions() -> list[dict]:
    """The tool as an OpenAI-compatible request names it."""
    return [{"type": "function", "function": {
        "name": "calculate", "parameters": compact(Calculation.model_json_schema()),
        "description": "Exact arithmetic on figures from the user's message or from tools. Use it for every sum,"
                       " difference, share, average or percentage: never work one out yourself."}}]


def typed_figures(message: str) -> set[Decimal]:
    """Every value the numbers in a person's message can mean: "1.500" is 1500 to some and 1.5 to others."""
    found = set()
    for number, word in TYPED.findall(message):
        digits = re.sub("[  ]", "", number)
        readings = [re.sub("[.,]", "", digits)] if re.fullmatch(r"\d+(?:([.,])\d{3})(?:\1\d{3})*", digits) else []
        whole, mark, part = digits.rpartition("," if digits.rfind(",") > digits.rfind(".") else ".")
        readings.append(f"{re.sub('[.,]', '', whole)}.{part}" if mark else digits)
        for reading in readings:
            found.add(Decimal(reading).scaleb(SCALE.get(word.lower(), 0)))
    return found


def answer_figures(answer: str) -> set[Decimal]:
    """The amounts and counts in a tool's answer. Text a person typed counts only if all of it is an amount."""
    found = set()

    def walk(value):
        if isinstance(value, dict):
            for x in value.values():
                walk(x)
        elif isinstance(value, list):
            for x in value:
                walk(x)
        elif isinstance(value, str):
            figure = TOOL_FIGURE.fullmatch(value)
            if figure:
                found.add(abs(Decimal(figure[1].replace(",", ""))))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            found.add(abs(Decimal(str(value))))

    walk(json.loads(answer))
    return found


def _read(numbers: list[str], operation: str, known: set[Decimal]) -> tuple[list[Decimal], list[str | None]]:
    values, units = [], []
    for place, written in enumerate(numbers):
        given = GIVEN.fullmatch(written.strip().replace(",", ""))
        if not given or len(given[1]) > MAX_DIGITS:
            raise Refused(f"{written[:40]!r} isn't a number: write it as the tool did, such as '1,200.50 USD', or as digits")
        value, unit = Decimal(given[1]), {"đ": "VND", "₫": "VND"}.get(given[2], given[2])
        factor = operation == "multiply" or operation == "divide" and place == 1
        if unit == "%":
            if operation != "multiply":
                raise Refused("a percent can only be multiplied by; for what percent one amount is of another use percent")
            value = value / 100
        elif not (factor and unit is None and value == value.to_integral_value() and 0 < value <= MAX_COUNT):
            if abs(value) not in known:
                raise Refused(f"{written[:40]!r} is not in the user's message or any tool result here: read it with a"
                              " book tool first, then give the figure as the tool wrote it")
        values.append(value)
        units.append(None if unit == "%" else unit)
    return values, units


def _money(value: Decimal, currency: str | None, places: dict[str, int]) -> str:
    if currency is None:
        return f"{value.quantize(Decimal('0.0001'), ROUND_HALF_UP).normalize():,f}"
    unit = places[currency]
    return f"{value.quantize(Decimal(1).scaleb(-unit), ROUND_HALF_UP):,.{unit}f} {currency}"


def _percent(part: Decimal, whole: Decimal) -> str:
    return f"{(part * 100 / whole).quantize(Decimal('0.01'), ROUND_HALF_UP).normalize():f}%"


def _calculate(a: Calculation, known: set[Decimal], places: dict[str, int]) -> dict:
    values, units = _read(a.numbers, a.operation, known)
    currencies = {u for u in units if u}
    if len(currencies) > 1:
        raise Refused(f"these are in {' and '.join(sorted(currencies))}: calculate each currency on its own")
    currency = next(iter(currencies), None)
    if currency and currency not in places:
        raise Refused(f"there is no currency {currency}")
    if a.operation in ("divide", "percent", "difference") and len(values) != 2:
        raise Refused(f"{a.operation} takes two numbers")
    if a.operation == "add":
        return {"result": _money(sum(values), currency, places)}
    if a.operation == "subtract":
        return {"result": _money(values[0] - sum(values[1:]), currency, places)}
    if a.operation == "multiply":
        if sum(u is not None for u in units) > 1:
            raise Refused("two amounts can't be multiplied together")
        product = Decimal(1)
        for value in values:
            product *= value
        return {"result": _money(product, currency, places)}
    first, second = values
    if a.operation == "difference":
        out = {"result": _money(second - first, currency, places)}
        return out | ({"percent_change": _percent(second - first, abs(first))} if first else {})
    if second == 0:
        raise Refused("can't divide by zero")
    if a.operation == "percent":
        return {"result": _percent(first, second)}
    # An amount over an amount is how many times, not money.
    return {"result": _money(first / second, currency if units[1] is None else None, places)}


def run(arguments: str, known: set[Decimal], places: dict[str, int]) -> str:
    """The result as JSON; `places` is each currency's decimals. A mistake of the model's is an answer saying so."""
    try:
        return json.dumps(_calculate(Calculation.model_validate_json(arguments or "{}"), known, places),
                          ensure_ascii=False)
    except ValidationError as e:
        return json.dumps({"error": "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                                              for x in e.errors(include_input=False))})
    except (Refused, ArithmeticError) as e:
        return json.dumps({"error": str(e) if isinstance(e, Refused) else "the numbers are too large"}, ensure_ascii=False)
