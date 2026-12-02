"""
Formulas plotted on the Gràfics page, such as `sqrt(iVout^2 + iIout^2)`.

The text is read with Python's own parser and only plain math is let through:
numbers, names, + - * / ^, and the functions below. It is never run as code.
"""

import ast
import math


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
