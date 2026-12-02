"""
Formulas plotted on the Gràfics page, such as `sqrt(iVout^2 + iIout^2)`.

The text is read with Python's own parser and only plain math is let through:
numbers, names, + - * / ^, and the functions below. It is never run as code.
"""

import ast
import keyword
import math
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import reduce
import numpy as np
from .schema import Schema
from .state import get_samples_between


class FormulaError(ValueError):
    """A formula that can't be used; the message is shown to the user"""


## Functions a formula may call: name -> (fewest, most arguments; None for any)
FUNCTIONS: dict[str, tuple[int, int | None]] = {
    **{name: (1, 1) for name in (
        "abs", "sqrt", "exp", "log", "log10", "sin", "cos", "tan", "asin", "acos", "atan", "floor", "ceil", "round",
    )},
    "atan2": (2, 2),
    "min": (2, None),
    "max": (2, None),
}

CONSTANTS: dict[str, float] = {"pi": math.pi, "e": math.e}

_OPERATORS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)
_SIGNS = (ast.USub, ast.UAdd)
TOO_DEEP = "La fórmula és massa llarga o té massa nivells"
MAX_DEPTH = 200  # levels of a formula once derived signals are expanded; computing it recurses


## The formula's expression, once checked to be plain math. `^` is power.
def parse(text: str) -> ast.expr:
    if not text.strip():
        raise FormulaError("La fórmula és buida")
    try:
        tree = ast.parse(text.strip().replace("^", "**"), mode="eval")
        _check(tree.body)
    except SyntaxError:
        raise FormulaError("Fórmula incompleta o mal escrita") from None
    except (RecursionError, MemoryError):
        raise FormulaError(TOO_DEEP) from None
    return tree.body


## Names the formula uses as values (signals, derived signals, constants), not
## the functions it calls
def names_used(text: str) -> set[str]:
    tree = parse(text)
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and id(node) not in called}


@dataclass(frozen=True)
class Formula:
    """A formula with every name looked up"""

    text: str
    tree: ast.expr  # derived signals already replaced by their own formulas
    inputs: dict[str, str]  # each signal it reads -> its message


## Looks up every name of the formula: a signal, else a derived signal (given as
## name -> formula), else a constant
def resolve(text: str, schema: Schema, definitions: Mapping[str, str]) -> Formula:
    inputs: dict[str, str] = {}
    try:
        tree = _expand(parse(text), _signal_messages(schema), definitions, inputs, [])
    except (RecursionError, MemoryError):
        raise FormulaError(TOO_DEEP) from None
    if _depth(tree) > MAX_DEPTH:
        raise FormulaError(TOO_DEEP)
    return Formula(text, tree, inputs)


def _depth(tree: ast.expr) -> int:
    deepest, stack = 0, [(tree, 1)]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
    return deepest


## How long (ms) a signal's last value is held before it counts as missing:
## three missed cycles of its message, None if the message has no cycle time. A
## multiplexed signal comes round once per register, so it gets the cycles of
## all of them.
def expiry_ms(schema: Schema, message: str, signal: str) -> int | None:
    msg = schema.Messages[message]
    if not msg.CycleTime:
        return None
    cycles = 3
    if msg.Signals[signal].MultiplexerIds:
        cycles *= len({i for s in msg.Signals.values() for i in s.MultiplexerIds or ()})
    return cycles * msg.CycleTime


## Whether the formula only reads signals that hold states, so it's drawn in steps
def is_discrete(formula: Formula, schema: Schema) -> bool:
    return bool(formula.inputs) and all(
        schema.Messages[message].Signals[signal].discrete for signal, message in formula.inputs.items()
    )


## Times (ms) and values of the formula, from each input's samples (as (time in
## ms, value), oldest first) and how long each is held (None for ever). The
## formula gets a value whenever any input has a sample; the others give their
## last one, until it expires. Missing inputs and values with no answer are NaN.
## Where an input expires before its next sample, a NaN point is added just after
## it expires, so the line breaks there even if nothing else is sampled then.
## A formula without inputs gives its value at `start` and `end`.
def evaluate(
    formula: Formula,
    samples: Mapping[str, Sequence[tuple[int, int | float]]],
    expiry: Mapping[str, int | None],
    start: int,
    end: int,
) -> tuple[np.ndarray, np.ndarray]:
    inputs = {name: np.array(samples[name], dtype=float).reshape(-1, 2) for name in formula.inputs}
    if not inputs:
        times = np.array([start, end], dtype=float)
    else:
        parts = []
        for name, rows in inputs.items():
            parts.append(rows[:, 0])
            limit = expiry.get(name)
            if limit is not None and len(rows):
                expired = rows[:, 0] + limit + 1
                following = np.append(rows[1:, 0], np.inf)
                parts.append(expired[(expired < following) & (expired <= end)])
        times = np.unique(np.concatenate(parts))
    values: dict[str, np.ndarray] = {}
    for name, rows in inputs.items():
        if len(rows) == 0:
            values[name] = np.full(times.shape, np.nan)
            continue
        index = np.searchsorted(rows[:, 0], times, side="right") - 1
        held = np.maximum(index, 0)
        value = np.where(index >= 0, rows[held, 1], np.nan)
        limit = expiry.get(name)
        if limit is not None:
            value[times - rows[held, 0] > limit] = np.nan
        values[name] = value
    with np.errstate(all="ignore"):
        result = np.broadcast_to(np.asarray(_compute(formula.tree, values), dtype=float), times.shape).copy()
    result[~np.isfinite(result)] = np.nan
    return times, result


## The formula over the window `start` to `end` (ms) of the loaded data
def read_window(formula: Formula, schema: Schema, start: int, end: int) -> tuple[np.ndarray, np.ndarray]:
    samples = {name: get_samples_between(message, name, start, end) for name, message in formula.inputs.items()}
    expiry = {name: expiry_ms(schema, message, name) for name, message in formula.inputs.items()}
    return evaluate(formula, samples, expiry, start, end)


def _round(x):
    """Half away from zero, as people round"""
    return np.sign(x) * np.floor(np.abs(x) + 0.5)


_NUMPY_FUNCTIONS = {
    "abs": np.abs, "sqrt": np.sqrt, "exp": np.exp, "log": np.log, "log10": np.log10,
    "sin": np.sin, "cos": np.cos, "tan": np.tan, "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan,
    "floor": np.floor, "ceil": np.ceil, "round": _round, "atan2": np.arctan2,
    "min": lambda *args: reduce(np.minimum, args), "max": lambda *args: reduce(np.maximum, args),
}
_NUMPY_OPERATORS = {
    ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide, ast.Pow: np.power,
}


def _compute(node: ast.expr, values: Mapping[str, np.ndarray]):
    match node:
        case ast.Constant(value=value):
            return float(value)
        case ast.Name(id=name):
            return values[name] if name in values else CONSTANTS[name]
        case ast.BinOp(left=left, op=op, right=right):
            return _NUMPY_OPERATORS[type(op)](_compute(left, values), _compute(right, values))
        case ast.UnaryOp(op=op, operand=operand):
            value = _compute(operand, values)
            return -value if isinstance(op, ast.USub) else value
        case ast.Call(func=ast.Name(id=name), args=args):
            return _NUMPY_FUNCTIONS[name](*(_compute(arg, values) for arg in args))
    raise AssertionError(f"unchecked formula part: {ast.dump(node)}")


## Refuses a name that can't be given to a derived signal
def check_name(name: str, schema: Schema, taken: Iterable[str]) -> None:
    # Python reads some letters as others (µ as μ), so such a name couldn't be found
    if not name.isidentifier() or keyword.iskeyword(name) or unicodedata.normalize("NFKC", name) != name:
        raise FormulaError("El nom ha de ser una sola paraula, de lletres, números i _, sense començar per un número")
    if name in _signal_messages(schema):
        raise FormulaError(f"Ja hi ha un senyal anomenat {name}")
    if name in FUNCTIONS or name in CONSTANTS:
        raise FormulaError(f"{name} ja és una funció o una constant")
    if name in taken:
        raise FormulaError(f"Ja hi ha un derivat anomenat {name}")


def _signal_messages(schema: Schema) -> dict[str, list[str]]:
    res: dict[str, list[str]] = {}
    for message_name, message in schema.Messages.items():
        for signal_name in message.Signals:
            res.setdefault(signal_name, []).append(message_name)
    return res


## Replaces derived names in `tree` by their formulas, noting the signals read
## in `inputs`. `stack` holds the derived signals being expanded, outermost first.
def _expand(
    tree: ast.expr,
    signals: dict[str, list[str]],
    definitions: Mapping[str, str],
    inputs: dict[str, str],
    stack: list[str],
) -> ast.expr:
    def fail(message: str) -> FormulaError:
        return FormulaError(f"{stack[-1]}: {message}" if stack else message)

    class Expand(ast.NodeTransformer):
        def visit_Call(self, node: ast.Call) -> ast.expr:
            node.args = [self.visit(arg) for arg in node.args]  # not the function's name
            return node

        def visit_Name(self, node: ast.Name) -> ast.expr:
            name = node.id
            if name in signals:
                messages = signals[name]
                if len(messages) > 1:
                    raise fail(f"{name} és a més d'un missatge ({', '.join(messages)})")
                inputs[name] = messages[0]
                return node
            if name in definitions:
                if name in stack:
                    raise FormulaError("La fórmula es fa servir a si mateixa: "
                                       + " → ".join(stack[stack.index(name):] + [name]))
                try:
                    inner = parse(definitions[name])
                except FormulaError as err:
                    raise FormulaError(f"{name}: {err}") from None
                return _expand(inner, signals, definitions, inputs, stack + [name])
            if name in CONSTANTS:
                return node
            raise fail(f"Nom desconegut: {name}")

    return Expand().visit(tree)


def _check(node: ast.expr) -> None:
    match node:
        case ast.BinOp(left=left, op=op, right=right) if isinstance(op, _OPERATORS):
            _check(left)
            _check(right)
        case ast.UnaryOp(op=op, operand=operand) if isinstance(op, _SIGNS):
            _check(operand)
        case ast.Constant(value=value) if isinstance(value, int | float) and not isinstance(value, bool):
            try:
                float(value)
            except OverflowError:
                raise FormulaError("Hi ha un número massa gran") from None
        case ast.Name():
            pass
        case ast.Call(func=ast.Name(id=name), args=args, keywords=keywords):
            if name not in FUNCTIONS:
                raise FormulaError(f"Funció desconeguda: {name}")
            fewest, most = FUNCTIONS[name]
            if keywords or any(isinstance(arg, ast.Starred) for arg in args):
                raise FormulaError(f"{name}() només accepta valors separats per comes")
            if len(args) < fewest or (most is not None and len(args) > most):
                count = str(fewest) if fewest == most else f"{fewest} o més"
                raise FormulaError(f"{name}() necessita {count} valors, no {len(args)}")
            for arg in args:
                _check(arg)
        case _:
            raise FormulaError(f"No s'entén «{ast.unparse(node)}»: només hi ha números, senyals, + - * / ^ i funcions")
