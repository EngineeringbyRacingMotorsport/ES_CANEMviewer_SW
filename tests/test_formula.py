"""
Checks how plot formulas are read and checked.

Run from the project root: python -m tests.test_formula
"""

import ast
import math
import time
import numpy as np
from collections.abc import Callable
from src.formula import (
    FormulaError,
    check_name,
    evaluate,
    expiry_ms,
    is_discrete,
    names_used,
    parse,
    resolve,
)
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


def ev(text, samples, expiry=None, start=0, end=1000, defs={}):
    f = resolve(text, SCHEMA, defs)
    return evaluate(f, samples, expiry or {k: None for k in f.inputs}, start, end)


def test_align_hold_last():
    t, v = ev("FpDIGRpot + imdHVsystvolt", {"FpDIGRpot": [(0, 1), (20, 2), (40, 3)], "imdHVsystvolt": [(10, 100)]})
    assert list(t) == [0, 10, 20, 40]
    assert np.isnan(v[0]) and list(v[1:]) == [101, 102, 103]


def test_align_same_message_multiplexed():
    t, v = ev("iVout * iIout", {"iVout": [(0, 2), (700, 3)], "iIout": [(100, 10), (800, 20)]})
    assert list(t) == [0, 100, 700, 800]
    assert np.isnan(v[0]) and list(v[1:]) == [20, 30, 60]


def test_expiry_gap():
    expiry = {"FpDIGRpot": 60, "imdHVsystvolt": 3000}
    t, v = ev("FpDIGRpot + imdHVsystvolt",
              {"FpDIGRpot": [(0, 1), (100, 2)], "imdHVsystvolt": [(0, 10), (50, 10), (100, 10)]}, expiry)
    # At t=50 the age is 50 ≤ 60: held. FpDIGRpot's samples expire before the
    # next one (and before the window's end), so the line breaks at 61 and 161.
    assert list(t) == [0, 50, 61, 100, 161]
    assert v[0] == 11 and v[1] == 11 and np.isnan(v[2]) and v[3] == 12 and np.isnan(v[4])
    _, v = ev("FpDIGRpot + imdHVsystvolt", {"FpDIGRpot": [(0, 1)], "imdHVsystvolt": [(0, 10), (61, 10)]}, expiry)
    assert v[0] == 11 and np.isnan(v[1])  # age 61 > 60: expired


def test_expiry_gap_single_input():
    # Nothing else is sampled during the dropout: the line still breaks
    t, v = ev("iVout * 2", {"iVout": [(0, 1), (100, 1), (5100, 2)]}, {"iVout": 2100}, end=6000)
    assert list(t) == [0, 100, 2201, 5100]
    assert list(v[:2]) == [2, 2] and np.isnan(v[2]) and v[3] == 4


def test_expiry_before_window():
    # The sample before the window is too old: the line starts with a gap
    t, v = ev("iVout * 2", {"iVout": [(-10_000, 1), (3000, 2)]}, {"iVout": 2100}, start=0, end=6000)
    assert list(t) == [-10_000, -10_000 + 2101, 3000, 3000 + 2101]
    assert v[0] == 2 and np.isnan(v[1]) and v[2] == 4 and np.isnan(v[3])


def test_no_break_past_window_end():
    t, _ = ev("iVout", {"iVout": [(900, 1)]}, {"iVout": 2100}, end=1000)
    assert list(t) == [900]


def test_too_big_or_deep():
    expect_error(lambda: parse("1" + "0" * 400), "")
    expect_error(lambda: parse("-" * 5000 + "iVout"), "")
    deep = "-" * 300 + "iVout"
    expect_error(lambda: resolve("A", SCHEMA, {"A": deep + " + B", "B": deep + " + C", "C": deep}), "")


def test_check_name_normalised():
    expect_error(lambda: check_name("I\u00b5", SCHEMA, []), "")


def test_no_answer_is_gap():
    for text, x in [("log(iVout)", -1), ("log(iVout)", 0), ("1 / iVout", 0), ("sqrt(iVout)", -1), ("asin(iVout)", 5)]:
        _, v = ev(text, {"iVout": [(0, x), (10, 0.5)]})
        assert np.isnan(v[0]) and np.isfinite(v[1]), text


def test_functions():
    _, v = ev("round(iVout) + max(iVout, 0, -iVout) + atan2(iVout, 1) * 0", {"iVout": [(0, 2.5), (1, -2.5)]})
    assert list(v) == [3 + 2.5, -3 + 2.5]


def test_integer_inputs_negative_power():
    _, v = ev("iRPM ^ -1", {"iRPM": [(0, 4)]})
    assert v[0] == 0.25


def test_constant_formula():
    t, v = ev("2 * pi", {}, start=1000, end=5000)
    assert list(t) == [1000, 5000] and np.allclose(v, 2 * math.pi)


def test_derived_expanded():
    _, v = ev("Pbat / 10", {"iVout": [(0, 2)], "iIout": [(0, 5)]}, defs={"Pbat": "iVout * iIout"})
    assert v[0] == 1


def test_expiry_ms():
    assert expiry_ms(SCHEMA, "FrontECU_M1", "FpANLbrake") == 60
    assert expiry_ms(SCHEMA, "IMD_Info_Voltage", "imdHVsystvolt") == 3000
    assert expiry_ms(SCHEMA, "InverterTX", "iVout") == 2100
    assert expiry_ms(SCHEMA, "InverterTX", "RegID") == 300
    assert expiry_ms(SCHEMA, "Charger_Feedback", "CpDIGfv") is None


def test_is_discrete():
    assert is_discrete(resolve("BpTHRbrake + BpSDC", SCHEMA, {}), SCHEMA)
    assert not is_discrete(resolve("BpTHRbrake + BpSHU", SCHEMA, {}), SCHEMA)
    assert not is_discrete(resolve("1", SCHEMA, {}), SCHEMA)


def test_evaluate_is_vectorised():
    fast = [(t, t % 7) for t in range(0, 600_000, 20)]
    slow = [(t, 1) for t in range(0, 600_000, 1000)]
    began = time.perf_counter()
    ev("FpDIGRpot * imdHVsystvolt", {"FpDIGRpot": fast, "imdHVsystvolt": slow}, start=0, end=600_000)
    assert time.perf_counter() - began < 0.1, time.perf_counter() - began


def main() -> None:
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
    print("OK")


if __name__ == "__main__":
    main()
