"""The Assistant's calculator: exact arithmetic, only on figures the chat already has.

An amount must be in the user's words, a read tool's answer or an earlier result, so a model can't get an exact result
from a figure it made up. A count to multiply or divide by, and a percent to multiply by, need not be.

A known figure is (value, unit): a currency code, None for a number without one, or COUNT for a tool's plain number."""
import json
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import Field, ValidationError

from app.domain.assistant_tools import Arguments, compact

COUNT = "count"
MAX_COUNT = 1000
MAX_PERCENT = 1000
MAX_DIGITS = 30
SIGNS = {"đ": "VND", "₫": "VND", "đồng": "VND"}
# An amount as a read tool writes it.
TOOL_FIGURE = re.compile(r"(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?) ([A-Z]{3})")
# An argument of the model's: commas only between thousands, so a decimal comma is never dropped.
GIVEN = re.compile(r"(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?) ?([A-Z]{3}|%|đ|₫)?")
SCALE = {w: power for power, words in {3: "k nghìn ngàn nghin ngan thousand thousands",
                                       6: "tr triệu trieu million millions m", 9: "tỷ tỉ ty billion billions"}.items()
         for w in words.split()}
CURRENCY = r"(?:đồng|đ|₫|vnd|usd|eur|gbp|jpy)"
# A number as a person types one. It is atomic, so a match never stops inside it.
NUMBER = r"(?>(\d+(?:[.,{gap}]\d{{3}}(?!\d))*(?:[.,]\d+)?))"
REST = r"(\d{1,3})(?![.,]?\d)(?:\s*(k|nghìn|ngàn|nghin|ngan)(?![^\W\d]))?"      # "1tr50k": 50 thousand more
TAIL = (r"(?:\s*(" + "|".join(sorted(SCALE, key=len, reverse=True)) + r")(?=" + CURRENCY + r"?(?![^\W\d])|\d)"
        r"(?:" + REST + r"|(\s+)(?:" + REST + r"|(rưỡi|ruoi)))?)?(?:\s*(" + CURRENCY + r")(?![^\W\d]))?")
# Twice: "3 500k" is 3,500,000 to one reader and three of 500,000 to another.
TYPED = [re.compile(r"((?<![\w.,])-)?" + NUMBER.format(gap=gap) + TAIL) for gap in (" \u00a0\u202f", "\u00a0\u202f")]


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


def typed_figures(message: str) -> set[tuple[Decimal, str | None]]:
    """Every value the numbers in a person's message can mean: "1.500" is 1500 to some and 1.5 to others."""
    found = set()
    message = unicodedata.normalize("NFC", message).lower()
    for pattern in TYPED:
        for minus, number, word, glued, gk, gap, spaced, sk, half, sign in pattern.findall(message):
            digits = re.sub("\\s", "", number)
            readings = [re.sub("[.,]", "", digits)] if re.fullmatch(r"\d+(?:([.,])\d{3})(?:\1\d{3})*", digits) else []
            whole, mark, part = digits.rpartition("," if digits.rfind(",") > digits.rfind(".") else ".")
            readings.append(f"{re.sub('[.,]', '', whole)}.{part}" if mark else digits)
            if word == "m" and glued:                       # "5m2" is an area
                word = glued = ""
            power = SCALE.get(word, 0)
            rest, thousands = (glued, gk) if glued else (spaced, sk)
            more = [Decimal(0)]
            if rest and (thousands or power > 3 or not gap):
                extra = Decimal(rest).scaleb(3) if thousands else Decimal(rest).scaleb(power - len(rest))
                # A number after a space may belong to the next thing said, so both are kept.
                more = [extra, Decimal(0)] if gap else [extra]
            elif half:
                more = [Decimal("0.5").scaleb(power)]
            unit = SIGNS.get(sign, sign.upper()) or None
            for reading in readings:
                for extra in more:
                    value = Decimal(reading).scaleb(power) + extra
                    found.add((value, unit))
                    if minus:
                        found.add((-value, unit))
            if rest and gap:
                found.add((Decimal(rest).scaleb(3 if thousands else 0), unit))
    return found


def answer_figures(answer: str) -> set[tuple[Decimal, str]]:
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
                found.add((Decimal(figure[1].replace(",", "")), figure[2]))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            found.add((Decimal(str(value)), COUNT))

    walk(json.loads(answer))
    return found


def _read(a: Calculation, known: set, places: dict[str, int]) -> tuple[list[Decimal], list[str | None]]:
    values, units, grounded, counted = [], [], False, False
    for place, written in enumerate(a.numbers):
        shown = repr(written[:40])
        given = GIVEN.fullmatch(written.strip())
        if not given or len(given[1]) > MAX_DIGITS:
            raise Refused(f"{shown} isn't a number: write it as the tool did, such as '1,200.50 USD', or as digits")
        digits, unit = given[1].replace(",", ""), SIGNS.get(given[2], given[2])
        value = Decimal(digits)
        factor = a.operation == "multiply" or a.operation == "divide" and place == 1
        if unit == "%":
            if a.operation != "multiply" or not 0 <= value <= MAX_PERCENT:
                raise Refused(f"a percent, up to {MAX_PERCENT}, can only be multiplied by; for what percent one amount"
                              " is of another use percent")
            values.append(value / 100)
            units.append(None)
            continue
        if unit and unit not in places:
            raise Refused(f"there is no currency {unit}")
        decimals = len(digits.partition(".")[2])
        have = {u for v, u in known if v == value}
        # "45.000" is forty-five thousand to the person who typed it, not forty-five.
        dotted = not unit and re.fullmatch(r"-?[1-9]\d{0,2}\.\d{3}", digits)
        if unit and decimals > places[unit] or \
                dotted and (not have or any(v == value * 1000 for v, _ in known)):
            raise Refused(f"write {shown} again without thousands separators")
        if factor and unit is None and not decimals and 0 < value <= MAX_COUNT:
            grounded = grounded or bool(have)
            counted = counted or have == {COUNT}
        elif unit:
            if unit not in have and None not in have:
                raise Refused(_unknown(shown))
            grounded = True
        else:
            if not have:
                raise Refused(_unknown(shown))
            grounded = True
            currencies = have - {None, COUNT}
            if None not in have:
                if len(currencies) > 1:
                    raise Refused(f"say which currency {shown} is in")
                unit = next(iter(currencies), None)
                counted = counted or not currencies
        values.append(value)
        units.append(unit)
    if not grounded:
        raise Refused("none of these is a figure from the user or a tool: there is nothing to work out")
    if counted and any(units) and a.operation in ("add", "subtract", "difference", "percent"):
        raise Refused("a count and an amount of money can't be added or compared")
    return values, units, counted


def _unknown(shown: str) -> str:
    return (f"{shown} is not in the user's message or any tool result here: read it with a book tool first, then give"
            " the figure as the tool wrote it, with its sign and currency")


def _rounded(value: Decimal, decimals: int) -> Decimal:
    value = value.quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    return value if value else abs(value)                       # never "-0"


def _calculate(a: Calculation, known: set, places: dict[str, int]) -> tuple[dict, Decimal, str | None]:
    """The answer, and the figure and unit a later step may use."""
    values, units, counted = _read(a, known, places)
    currencies = {u for u in units if u}
    if len(currencies) > 1:
        raise Refused(f"these are in {' and '.join(sorted(currencies))}: calculate each currency on its own")
    currency = next(iter(currencies), None)
    if a.operation in ("divide", "percent", "difference") and len(values) != 2:
        raise Refused(f"{a.operation} takes two numbers")

    def money(value: Decimal, unit: str | None) -> tuple[str, Decimal, str | None]:
        if unit is None:
            value = _rounded(value, 4)
            return f"{value.normalize():,f}", value, COUNT if counted else None
        value = _rounded(value, places[unit])
        return f"{value:,.{places[unit]}f} {unit}", value, unit

    def percent(part: Decimal, whole: Decimal) -> str:
        return f"{_rounded(part * 100 / whole, 2).normalize():f}%"

    if a.operation == "add":
        shown, value, unit = money(sum(values), currency)
    elif a.operation == "subtract":
        shown, value, unit = money(values[0] - sum(values[1:]), currency)
    elif a.operation == "multiply":
        if sum(u is not None for u in units) > 1:
            raise Refused("two amounts can't be multiplied together")
        product = Decimal(1)
        for factor in values:
            product *= factor
        shown, value, unit = money(product, currency)
    else:
        first, second = values
        if a.operation == "difference":
            shown, value, unit = money(second - first, currency)
            change = {"percent_change": percent(second - first, abs(first))} if first else {}
            return {"result": shown} | change, value, unit
        if second == 0:
            raise Refused("can't divide by zero")
        if a.operation == "percent":
            return {"result": percent(first, second)}, _rounded(first * 100 / second, 2), None
        # An amount over an amount is how many times, not money.
        shown, value, unit = money(first / second, currency if units[1] is None else None)
    return {"result": shown}, value, unit


def run(arguments: str, known: set, places: dict[str, int]) -> str:
    """The result as JSON, its figure added to `known`; `places` is each currency's decimals. A mistake of the model's
    is an answer saying so."""
    try:
        answer, value, unit = _calculate(Calculation.model_validate_json(arguments or "{}"), known, places)
    except ValidationError as e:
        return json.dumps({"error": "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                                              for x in e.errors(include_input=False))})
    except (Refused, ArithmeticError) as e:
        return json.dumps({"error": str(e) if isinstance(e, Refused) else "the numbers are too large"}, ensure_ascii=False)
    known.add((value, unit))
    return json.dumps(answer, ensure_ascii=False)
