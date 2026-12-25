"""The Assistant's calculator: exact arithmetic on the figures the model gives it."""
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import Field, ValidationError

from app.domain.assistant_tools import Arguments, compact

MAX_DIGITS = 30
SIGNS = {"đ": "VND", "₫": "VND", "đồng": "VND"}
# Commas only between thousands, so a decimal comma is never dropped.
GIVEN = re.compile(r"(-?(?:[1-9]\d{0,2}(?:,\d{3})+|\d+)(?:\.\d+)?) ?([A-Z]{3}|%|đ|₫|đồng)?")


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


def _read(a: Calculation, places: dict[str, int]) -> tuple[list[Decimal], list[str | None]]:
    values, units = [], []
    for written in a.numbers:
        shown = repr(written[:40])
        given = GIVEN.fullmatch(written.strip())
        # A percent has no thousands, so its comma is a decimal one.
        if not given or len(given[1]) > MAX_DIGITS or given[2] == "%" and "," in given[1]:
            raise Refused(f"{shown} isn't a number: write it as the tool did, such as '1,200.50 USD', or as digits")
        digits, unit = given[1].replace(",", ""), SIGNS.get(given[2], given[2])
        value = Decimal(digits)
        if unit == "%":
            if a.operation != "multiply":
                raise Refused("a percent can only be multiplied by; for what percent one amount is of another use percent")
            value, unit = value / 100, None
        elif unit and unit not in places:
            raise Refused(f"there is no currency {unit}")
        elif unit and len(digits.partition(".")[2]) > places[unit] or \
                not unit and re.fullmatch(r"-?[1-9]\d{0,2}\.\d{3}", digits):
            # "45.000" is forty-five thousand to many people, not forty-five.
            raise Refused(f"write {shown} without thousands separators; a decimal number with three places takes a"
                          " fourth, such as 1.1250")
        values.append(value)
        units.append(unit)
    return values, units


def _rounded(value: Decimal, decimals: int) -> Decimal:
    value = value.quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    return value if value else abs(value)                       # never "-0"


def _calculate(a: Calculation, places: dict[str, int]) -> dict:
    values, units = _read(a, places)
    currencies = {u for u in units if u}
    if len(currencies) > 1:
        raise Refused(f"these are in {' and '.join(sorted(currencies))}: calculate each currency on its own")
    currency = next(iter(currencies), None)
    if a.operation in ("divide", "percent", "difference") and len(values) != 2:
        raise Refused(f"{a.operation} takes two numbers")

    def money(value: Decimal, unit: str | None) -> str:
        if unit is None:
            return f"{_rounded(value, 4).normalize():,f}"
        return f"{_rounded(value, places[unit]):,.{places[unit]}f} {unit}"

    def percent(part: Decimal, whole: Decimal) -> str:
        return f"{_rounded(part * 100 / whole, 2).normalize():f}%"

    if a.operation == "add":
        return {"result": money(sum(values), currency)}
    if a.operation == "subtract":
        return {"result": money(values[0] - sum(values[1:]), currency)}
    if a.operation == "multiply":
        if sum(u is not None for u in units) > 1:
            raise Refused("two amounts can't be multiplied together")
        product = Decimal(1)
        for factor in values:
            product *= factor
        return {"result": money(product, currency)}
    first, second = values
    if a.operation == "difference":
        change = {"percent_change": percent(second - first, abs(first))} if first else {}
        return {"result": money(second - first, currency)} | change
    if second == 0:
        raise Refused("can't divide by zero")
    if a.operation == "percent":
        return {"result": percent(first, second)}
    # An amount over an amount is how many times, not money.
    return {"result": money(first / second, currency if units[1] is None else None)}


def run(arguments: str, places: dict[str, int]) -> str:
    """The result as JSON; `places` is each currency's decimals. A mistake of the model's is an answer saying so."""
    try:
        return json.dumps(_calculate(Calculation.model_validate_json(arguments or "{}"), places), ensure_ascii=False)
    except ValidationError as e:
        return json.dumps({"error": "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                                              for x in e.errors(include_input=False))})
    except (Refused, ArithmeticError) as e:
        return json.dumps({"error": str(e) if isinstance(e, Refused) else "the numbers are too large"}, ensure_ascii=False)
