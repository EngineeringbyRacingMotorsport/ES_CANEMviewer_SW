"""
Checks how plot formulas are read and checked.

Run from the project root: python -m tests.test_formula
"""

import ast
from collections.abc import Callable
from src.formula import FormulaError, check_name, names_used, parse, resolve
from src.schema import get_schema
from src.utils import unwrap


def expect_error(fn: Callable[[], object], word: str) -> str:
    """Runs `fn`, which must fail with a FormulaError mentioning `word`"""
    try:
        fn()
    except FormulaError as err:
        assert word in str(err), (word, str(err))
        return str(err)
    raise AssertionError(f"no error mentioning {word!r}")


def test_parse_power_precedence():
    assert ast.unparse(parse("-x^2")) == "-x ** 2"
    assert ast.unparse(parse("a + b^2")) == "a + b ** 2"
    parse("a ** 2")  # also accepted


def test_parse_allowed():
    for text in ["1e-3 * iVout", "sqrt(iVout^2 + iIout^2)", "max(a, b, c)", "atan2(y, x)", "+a - -b", "(a)/2", "pi * e"]:
        parse(text)


def test_parse_rejected():
    for text, word in [
        ("a.b", ""), ("a[0]", ""), ("a < b", ""), ("a % b", ""), ("a // b", ""), ("a & b", ""),
        ("'x'", ""), ("lambda: 1", ""), ("foo(a)", "foo"), ("sqrt(a, b)", "sqrt"), ("atan2(a)", "atan2"),
        ("max(a)", "max"), ("sqrt(x=a)", "sqrt"), ("max(*a)", "max"), ("True", ""), ("1j", ""), ("(a", ""),
    ]:
        try:
            parse(text)
        except FormulaError as err:
            assert word in str(err), (text, str(err))
        else:
            raise AssertionError(f"{text!r} was accepted")


def test_parse_empty():
    for text in ["", "   "]:
        expect_error(lambda text=text: parse(text), "")


def test_names_used():
    assert names_used("sqrt(Pbat) + max(iVout, pi)") == {"Pbat", "iVout", "pi"}


SCHEMA = unwrap(get_schema("EMXCAN.json"))


def test_resolve_signals():
    f = resolve("sqrt(iVout^2 + iIout^2)", SCHEMA, {})
    assert f.inputs == {"iVout": "InverterTX", "iIout": "InverterTX"}


def test_resolve_derived_and_constants():
    f = resolve("Pbat / 1000 + pi", SCHEMA, {"Pbat": "iVout * iIout"})
    assert f.inputs == {"iVout": "InverterTX", "iIout": "InverterTX"}
    assert "Pbat" not in ast.unparse(f.tree)


def test_resolve_unknown_name():
    expect_error(lambda: resolve("iVout * nope", SCHEMA, {}), "nope")


def test_resolve_loop():
    expect_error(lambda: resolve("A", SCHEMA, {"A": "B + 1", "B": "A * 2"}), "A → B → A")


def test_resolve_broken_definition_named():
    expect_error(lambda: resolve("Pbat", SCHEMA, {"Pbat": "gone * 2"}), "Pbat")


def test_resolve_ambiguous_signal():
    schema = SCHEMA.model_copy(deep=True)
    schema.Messages["HVDB"].Signals["iVout"] = schema.Messages["InverterTX"].Signals["iVout"]
    err = expect_error(lambda: resolve("iVout", schema, {}), "InverterTX")
    assert "HVDB" in err


def test_check_name():
    check_name("Pbat", SCHEMA, ["Other"])
    for bad in ["iVout", "sqrt", "pi", "Other", "2x", "a b", "for", ""]:
        expect_error(lambda bad=bad: check_name(bad, SCHEMA, ["Other"]), "")


def main() -> None:
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
    print("OK")


if __name__ == "__main__":
    main()
