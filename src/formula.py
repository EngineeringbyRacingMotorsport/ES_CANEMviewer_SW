"""
Formulas plotted on the Gràfics page, such as `sqrt(iVout^2 + iIout^2)`.

The text is read with Python's own parser and only plain math is let through:
numbers, names, + - * / ^, and the functions below. It is never run as code.
"""

import ast
import keyword
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from .schema import Schema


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


## The formula's expression, once checked to be plain math. `^` is power.
def parse(text: str) -> ast.expr:
    if not text.strip():
        raise FormulaError("La fórmula és buida")
    try:
        tree = ast.parse(text.strip().replace("^", "**"), mode="eval")
    except SyntaxError:
        raise FormulaError("Fórmula incompleta o mal escrita") from None
    _check(tree.body)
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
    tree = _expand(parse(text), _signal_messages(schema), definitions, inputs, [])
    return Formula(text, tree, inputs)


## Refuses a name that can't be given to a derived signal
def check_name(name: str, schema: Schema, taken: Iterable[str]) -> None:
    if not name.isidentifier() or keyword.iskeyword(name):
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
            pass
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
