"""
Conditions that give a signal its state in each phase, such as `> 60 and < 300`,
written in Configuració > Editar fitxers and kept in the signals JSON.

A condition compares the signal with numbers. It's typed with `i` and `o` or with
`and` and `or`, and saved with the latter.
"""

import math
import operator
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache


class RuleError(ValueError):
    """A condition that can't be read; the message is shown to the user"""


_COMPARE: dict[str, Callable[[float, float], bool]] = {
    "=": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
}
# Other ways of typing them
_SPELLINGS = {"==": "=", "≠": "!=", "<>": "!=", "≤": "<=", "≥": ">=", "i": "and", "&&": "and", "o": "or", "||": "or"}
_SHOWN = {"!=": "≠", "<=": "≤", ">=": "≥", "and": "i", "or": "o"}
_NUMBER = r"-?(?:\d+(?:[.,]\d+)?|[.,]\d+)"
_TOKEN = re.compile(rf"{_NUMBER}|[<>!=]=|<>|&&|\|\||[^\W\d_]+|\S")
OVERLAP = "Se solapa amb la fila"  # how problems() starts its message for it
DECIMALS = 9  # values are rounded to these to compare them, as 3 * 0.1 isn't 0.3


def number_text(value: float) -> str:
    text = f"{value:.{DECIMALS}f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _tokens(text: str) -> list[str]:
    tokens = []
    for token in _TOKEN.findall(text.replace("−", "-")):
        if re.fullmatch(_NUMBER, token):
            value = float(token.replace(",", "."))
            if not math.isfinite(value):
                raise RuleError("Hi ha un número massa gran")
            token = number_text(value)
        else:
            token = _SPELLINGS.get(token.lower(), token.lower())
        tokens.append(token)
    return tokens


def _is_number(token: str | None) -> bool:
    return token is not None and re.fullmatch(_NUMBER, token) is not None


def _joined(tokens: Iterable[str]) -> str:
    return " ".join(tokens).replace("( ", "(").replace(" )", ")")


def saved_text(text: str) -> str:
    """The condition as it's saved, whichever way it was typed"""
    return _joined(_tokens(text))


def shown_text(text: str) -> str:
    """The condition as the editor shows it"""
    return _joined(_SHOWN.get(token, token) for token in _tokens(text))


@dataclass(frozen=True)
class Condition:
    matches: Callable[[float], bool]
    numbers: tuple[float, ...]  # those it compares with


@lru_cache(maxsize=4096)  # states are worked out on every refresh
def parse(text: str) -> Condition:
    try:
        return _Parser(_tokens(text)).condition()
    except RecursionError:
        raise RuleError("Hi ha massa parèntesis") from None


class _Parser:
    def __init__(self, tokens: list[str]) -> None:
        self.tokens = tokens
        self.at = 0
        self.numbers: list[float] = []

    def next(self) -> str | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def condition(self) -> Condition:
        if not self.tokens:
            raise RuleError("Escriu una condició")
        test = self.either()
        if (left := self.next()) is not None:
            if left == ")":
                raise RuleError("Sobra un parèntesi")
            if left in _COMPARE or left == "(":
                raise RuleError(f"Falta «i» o «o» abans de {_SHOWN.get(left, left)}")
            raise RuleError(f"No s'entén «{left}» aquí")
        return Condition(lambda value: test(round(value, DECIMALS)), tuple(self.numbers))

    def either(self) -> Callable[[float], bool]:
        parts = [self.both()]
        while self.next() == "or":
            self.at += 1
            parts.append(self.both())
        return parts[0] if len(parts) == 1 else lambda value: any(part(value) for part in parts)

    def both(self) -> Callable[[float], bool]:
        parts = [self.comparison()]
        while self.next() == "and":
            self.at += 1
            parts.append(self.comparison())
        return parts[0] if len(parts) == 1 else lambda value: all(part(value) for part in parts)

    def comparison(self) -> Callable[[float], bool]:
        token = self.next()
        self.at += 1
        if token is None:
            raise RuleError("La condició està incompleta")
        if token == "(":
            test = self.either()
            if self.next() != ")":
                raise RuleError("Falta tancar un parèntesi")
            self.at += 1
            return test
        if token in _COMPARE:
            number = self.next()
            if not _is_number(number):
                raise RuleError(f"Falta un número després de {_SHOWN.get(token, token)}")
            self.at += 1
            compare, limit = _COMPARE[token], float(number)  # type: ignore[arg-type]
            self.numbers.append(limit)
            return lambda value: compare(value, limit)
        if _is_number(token):
            raise RuleError(f"Falta un operador abans de {token}")
        if token in ("and", "or", ")"):
            raise RuleError(f"Falta una comparació abans de «{_SHOWN.get(token, token)}»")
        raise RuleError(f"No s'entén «{token}»")


@dataclass(frozen=True)
class Domain:
    """The values a signal can take: raw * factor + offset for each raw value"""

    raw_min: int
    raw_max: int
    factor: float
    offset: float

    def value(self, raw: int) -> float:
        return round(raw * self.factor + self.offset, DECIMALS)

    def _around(self, number: float) -> range:
        raw = (number - self.offset) / self.factor if self.factor else 0.0
        return range(math.floor(raw) - 1, math.ceil(raw) + 2)

    def samples(self, numbers: Iterable[float]) -> list[float]:
        """Both ends and the values just around each number, in order. Whether a
        condition is met only changes at its numbers, so these stand for them all."""
        raws = {self.raw_min, self.raw_max}
        for number in numbers:
            raws.update(raw for raw in self._around(number) if self.raw_min <= raw <= self.raw_max)
        return sorted({self.value(raw) for raw in raws})

    def reaching(self, numbers: Iterable[float]) -> "Domain":
        """The same steps, going on past every number"""
        raws = [raw for number in numbers for raw in self._around(number)]
        return Domain(min([self.raw_min, *raws]), max([self.raw_max, *raws]), self.factor, self.offset)


def problems(texts: Sequence[str], domain: Domain) -> tuple[list[str | None], list[str]]:
    """What is wrong with each condition of a signal, if anything, and the values
    none of them covers, as conditions. The latter only once every condition can be met."""
    found: list[str | None] = [None] * len(texts)
    read: list[Condition | None] = []
    for i, text in enumerate(texts):
        try:
            read.append(parse(text))
        except RuleError as err:
            read.append(None)
            found[i] = str(err)
    numbers = sorted({number for condition in read if condition for number in condition.numbers})
    samples = domain.samples(numbers)
    for i, condition in enumerate(read):
        if condition is None:
            continue
        if not any(map(condition.matches, samples)):
            further = domain.reaching(condition.numbers).samples(condition.numbers)
            found[i] = ("Fora del rang del senyal" if any(map(condition.matches, further))
                        else "Impossible: cap valor ho compleix")
            continue
        for j, earlier in enumerate(read[:i]):
            if earlier is None or found[j]:
                continue
            both = next((value for value in samples if condition.matches(value) and earlier.matches(value)), None)
            if both is not None:
                found[i] = f"{OVERLAP} {j + 1} (p. ex. {number_text(both)})"
                break
    if not texts or any(why and not why.startswith(OVERLAP) for why in found):
        return found, []
    covered = [any(condition.matches(value) for condition in read if condition) for value in samples]
    missing = []
    start = 0
    while start < len(samples):
        end = start
        while end < len(samples) and covered[end] == covered[start]:
            end += 1
        if not covered[start]:
            missing.append(_range_text(samples, start, end - 1, numbers))
        start = end
    return found, missing


def _range_text(samples: list[float], first: int, last: int, numbers: list[float]) -> str:
    """Condition for the samples from `first` to `last`, with the numbers the other
    conditions use"""
    low, high = samples[first], samples[last]
    if low == high:
        return f"= {number_text(low)}"
    parts = []
    if first > 0:
        limit = next((n for n in numbers if samples[first - 1] <= n < low), None)
        parts.append(f"> {number_text(limit)}" if limit is not None else f">= {number_text(low)}")
    if last < len(samples) - 1:
        limit = next((n for n in numbers if high < n <= samples[last + 1]), None)
        parts.append(f"< {number_text(limit)}" if limit is not None else f"<= {number_text(high)}")
    return " and ".join(parts)


def state_of(value: float, limits: dict[str, str]) -> str | None:
    """State of the first condition the value meets, None if it meets none"""
    return next((state for text, state in limits.items() if parse(text).matches(value)), None)


def stretches(limits: dict[str, str], low: float, high: float) -> list[tuple[float, float, str | None]]:
    """State of the values from `low` to `high`, as (start, end, state). A single
    value whose state is neither that before nor that after has start = end, and
    comes after the rest."""
    cuts = sorted({n for text in limits for n in parse(text).numbers if low < n < high})
    edges = [low, *cuts, high]
    found = [(a, b, state_of((a + b) / 2, limits)) for a, b in zip(edges, edges[1:])]
    points = [(cut, cut, state_of(cut, limits)) for cut in cuts]
    return found + [p for p, before, after in zip(points, found, found[1:]) if p[2] not in (before[2], after[2])]
