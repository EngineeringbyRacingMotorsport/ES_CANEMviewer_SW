"""Run from the project root: python -m tests.test_rules"""

import json
import os
import random
import tempfile
from collections.abc import Callable
from pathlib import Path

from src.schema import ModeLimits, Schema, Signal, get_all, get_connection, save_limits
from src.state import Phase, State, _state_of, get_latest_state, get_state_at
from src.rules import Domain, RuleError, parse, problems, saved_text, shown_text, state_of, stretches

VOLTS = Domain(0, 65535, 0.05, -1606.4)
BYTE = Domain(0, 255, 1, 0)


def fails(text: str) -> str:
    try:
        parse(text)
    except RuleError as err:
        return str(err)
    raise AssertionError(f"{text!r} was accepted")


def test_parse() -> None:
    def met(text: str, *values: float) -> bool:
        return all(parse(text).matches(v) for v in values)

    for spellings, yes, no in (
        (("= 5", "==5", "=5"), 5, 4),
        (("!= 5", "≠5", "<> 5"), 4, 5),
        (("<= 5", "≤ 5"), 5, 6),
        ((">= 5", "≥5"), 5, 4),
        (("> 1 and < 5", "> 1 i < 5", "> 1 && < 5", ">1 AND <5"), 3, 5),
        (("< 1 or > 5", "< 1 o > 5", "< 1 || > 5"), 6, 3),
    ):
        for text in spellings:
            assert met(text, yes) and not met(text, no), text
    # `i` before `o`, unless in parentheses
    assert met("= 1 o > 5 i < 9", 1, 6) and not met("= 1 o > 5 i < 9", 9)
    assert not met("(= 1 o > 5) i > 3", 1) and met("(= 1 o > 5) i > 3", 6)
    assert met("> -2,5 i < -1.5", -2) and met("> −3", -2) and met("< .5", 0.4)
    assert met("= 0.3", 3 * 0.1)
    assert parse("> 60 i < 300").numbers == (60, 300)


def test_mistakes() -> None:
    assert fails("  ") == "Escriu una condició"
    assert fails("> 400 i") == "La condició està incompleta"
    assert fails("> i < 300") == "Falta un número després de >"
    assert fails(">= x") == "Falta un número després de ≥"
    assert fails("300") == "Falta un operador abans de 300"
    assert fails("> 3 < 5") == "Falta «i» o «o» abans de <"
    assert fails("(> 3") == "Falta tancar un parèntesi"
    assert fails("> 3)") == "Sobra un parèntesi"
    assert fails("i > 3") == "Falta una comparació abans de «i»"
    assert "«hola»" in fails("hola") and "«4»" in fails("> 3 4")
    assert fails("(" * 5000) == "Hi ha massa parèntesis"
    assert fails("> " + "9" * 400) == "Hi ha un número massa gran"


def test_texts() -> None:
    assert saved_text(">60 I <300,5") == "> 60 and < 300.5"
    assert saved_text("( ≠ 3 o ≥ -7 )") == "(!= 3 or >= -7)"
    assert shown_text("(!= 3 or >= -7) and <= 9") == "(≠ 3 o ≥ -7) i ≤ 9"
    assert saved_text(shown_text("> 60 and < 300")) == "> 60 and < 300"


def test_problems() -> None:
    whole = ["<= 60", "> 60 and < 300", ">= 300 and <= 400", "> 400"]
    assert problems(whole, VOLTS) == ([None] * 4, [])
    assert problems([], VOLTS) == ([], [])
    assert problems(["<= 300", "> 400"], VOLTS)[1] == ["> 300 and <= 400"]
    assert problems(["< 300", ">= 400"], VOLTS)[1] == [">= 300 and < 400"]
    assert problems(["!= 0"], VOLTS)[1] == ["= 0"]
    assert problems(["> 0"], VOLTS)[1] == ["<= 0"]
    assert problems(["= 0"], BYTE)[1] == ["> 0"]

    def message(*texts: str, domain: Domain = VOLTS) -> str | None:
        return problems(texts, domain)[0][-1]

    impossible = "Impossible: cap valor ho compleix"
    assert message("> 500 i < 300") == impossible
    assert message("> 60 i < 60.05") == impossible  # between two steps
    assert message("> 60 i < 60.1") is None
    assert message("= 0.5", domain=BYTE) == impossible
    assert message("> 5000") == message("< -2000") == "Fora del rang del senyal"
    assert message("<= 400", "> 300") == "Se solapa amb la fila 1 (p. ex. 300.05)"
    # Only the wrong row is reported, and no missing values until it can be met
    assert problems(["> x", "> 3"], BYTE) == (["Falta un número després de >", None], [])


def test_against_every_value() -> None:
    """The few values problems() looks at give the same answers as all of them"""
    rng = random.Random(1)
    for _ in range(1500):
        domain = Domain(*rng.choice([(0, 255), (-128, 127)]), rng.choice([1, 0.1, 0.5, -0.25, 0.392157]), rng.choice([0, -40, 7.3]))
        values = [domain.value(raw) for raw in range(domain.raw_min, domain.raw_max + 1)]

        def part() -> str:
            number = rng.choice(values) if rng.random() < 0.7 else rng.uniform(min(values) - 5, max(values) + 5)
            return f"{rng.choice(['=', '!=', '<', '<=', '>', '>='])} {number:.3f}"

        texts = [f" {rng.choice(['and', 'or'])} ".join(part() for _ in range(rng.randint(1, 3))) for _ in range(rng.randint(1, 3))]
        met = [{v for v in values if parse(text).matches(v)} for text in texts]
        found, missing = problems(texts, domain)
        for i, message in enumerate(found):
            overlap = any(met[i] & met[j] for j in range(i) if not (found[j]))
            assert (message is None) == (bool(met[i]) and not overlap), (texts, domain, found)
        if not any(found):
            left = set(values) - set().union(*met)
            assert {v for v in values if any(parse(m).matches(v) for m in missing)} == left, (texts, domain, missing)
            assert problems([*texts, *missing], domain) == ([None] * (len(texts) + len(missing)), [])


def test_states() -> None:
    limits = {"<= 60": "ok", "> 60 and < 300": "error", ">= 300": "warning"}
    assert [state_of(v, limits) for v in (60, 61, 300)] == ["ok", "error", "warning"]
    assert state_of(5, {"> 9": "ok"}) is None
    assert stretches(limits, 0, 400) == [(0, 60, "ok"), (60, 300, "error"), (300, 400, "warning")]
    assert stretches({"= 5": "error", "!= 5": "ok"}, 0, 10) == [(0, 5, "ok"), (5, 10, "ok"), (5, 5, "error")]


VOLTAGE = {"<= 60": "ok", "> 60 and < 300": "error", ">= 300": "warning"}
LIMITS = ModeLimits.model_validate({"i": VOLTAGE, "p": VOLTAGE, "t": {**VOLTAGE, "> 60 and < 300": "ok"}, "r": VOLTAGE})
KEY = ("IMD_Info_Voltage", "imdHVsystvolt")


def refused(make: Callable[[], object]) -> str:
    try:
        make()
    except ValueError as err:
        return str(err)
    raise AssertionError("accepted")


def test_schema() -> None:
    def signal(i: dict, **other: dict) -> Signal:
        return Signal.model_validate({"StartBit": 0, "Length": 8, "Viewer": {"Limits": {"i": i, "p": i, "t": i, "r": i, **other}}})

    assert signal({"<= 9": "ok", "> 9": "error"}).Viewer.Limits is not None
    signal({"<= 9": "ok", "> 8": "error"})  # overlaps: the first one counts
    assert "no state for > 9" in refused(lambda: signal({"<= 9": "ok"}))
    assert "no state for > 9" in refused(lambda: signal({"<= 9": "ok", "< 5": "ok"}))
    assert "same conditions" in refused(lambda: signal({"<= 9": "ok", "> 9": "ok"}, r={"> 9": "ok", "<= 9": "ok"}))
    assert "Fora del rang" in refused(lambda: signal({"<= 300": "ok", "> 300": "error"}))
    refused(lambda: signal({">": "ok"}))
    refused(lambda: signal({}))
    refused(lambda: signal({">= 0": "critical"}))


def without_rules(name: str) -> str:
    """The signals file as it would be with no rules, as the team changes them"""
    data = json.loads(Path(name).read_text(encoding="utf-8"))
    for message in data["Messages"].values():
        for signal in message["Signals"].values():
            signal.pop("Viewer", None)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def test_save() -> None:
    with tempfile.TemporaryDirectory() as folder:
        for name in ("EMXCAN.json", "EM06CAN.json"):
            path = Path(folder) / name
            original = without_rules(name)
            path.write_text(original, encoding="utf-8")
            save_limits(str(path), {KEY: LIMITS})
            data = json.loads(path.read_text(encoding="utf-8"))
            assert data["Messages"][KEY[0]]["Signals"][KEY[1]].pop("Viewer") == {"Limits": LIMITS.model_dump()}
            assert data == json.loads(original)

            # Anything wrong leaves the file as it was
            saved = path.read_bytes()
            half = {"<= 60": "ok"}
            unfinished = ModeLimits.model_validate(dict.fromkeys("iptr", half))
            refused(lambda: save_limits(str(path), {("IMD_Info_Voltage", "gone"): LIMITS}))
            refused(lambda: save_limits(str(path), {KEY: unfinished}))
            assert path.read_bytes() == saved and os.listdir(folder) == [name]

            save_limits(str(path), {KEY: None})
            assert path.read_text(encoding="utf-8") == original
            os.remove(path)

        # The rest of Viewer stays
        path = Path(folder) / "category.json"
        data = json.loads(without_rules("EMXCAN.json"))
        data["Messages"][KEY[0]]["Signals"][KEY[1]]["Viewer"] = {"Category": ["HV"]}
        path.write_text(json.dumps(data), encoding="utf-8")
        save_limits(str(path), {KEY: LIMITS})
        save_limits(str(path), {KEY: None})
        assert json.loads(path.read_text(encoding="utf-8")) == data


def test_state_in_each_phase() -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "signals.json")
        Path(path).write_text(without_rules("EMXCAN.json"), encoding="utf-8")
        save_limits(path, {KEY: LIMITS})
        get_all(path)
        conn = get_connection()
        assert conn is not None
        for ms, value in ((1, 0.0), (2, 100.0), (3, 300.0)):
            conn.execute(f'INSERT INTO "{KEY[0]}" VALUES (?, ?, 0, 0)', (ms, value))
            for phase in Phase:
                expected = {1: State.OK, 2: State.OK if phase is Phase.T else State.CRITICAL, 3: State.WARNING}[ms]
                assert get_latest_state(phase, KEY[0])[KEY[1]] == (value, expected)
                assert get_state_at(phase, KEY[0], ms)[KEY[1]] == (value, expected)
        assert get_latest_state(Phase.I, KEY[0])["imdHVposearth"][1] is State.OK  # no limits
        assert _state_of(2, {"= 0": "ok", "= 1": "ok"}) is State.CRITICAL  # not a value of the signal


def test_dbc_keeps_limits() -> None:
    from tools.dbc_to_json import main

    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "signals.json")
        main("EMXCAN.dbc", path)
        save_limits(path, {KEY: LIMITS})
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        main("EMXCAN.dbc", path)
        assert json.loads(Path(path).read_text(encoding="utf-8")) == saved
        assert Schema.model_validate(saved).Messages[KEY[0]].Signals[KEY[1]].Viewer.Limits == LIMITS

        # With a signal of another range, or a file that can't be read, nothing is written
        dbc = Path("EMXCAN.dbc").read_text(encoding="cp1252")
        line = next(text for text in dbc.splitlines() if "SG_ imdHVsystvolt " in text)
        other = str(Path(folder) / "other.dbc")
        Path(other).write_text(dbc.replace(line, line.replace("(0.05,", "(0.001,")), encoding="cp1252")
        before = Path(path).read_bytes()
        assert "imdHVsystvolt" in refused(lambda: main(other, path)) and Path(path).read_bytes() == before
        Path(path).write_text("{", encoding="utf-8")
        refused(lambda: main("EMXCAN.dbc", path))
        assert Path(path).read_text(encoding="utf-8") == "{"


if __name__ == "__main__":
    test_parse()
    test_mistakes()
    test_texts()
    test_problems()
    test_against_every_value()
    test_states()
    test_schema()
    test_save()
    test_state_in_each_phase()
    test_dbc_keeps_limits()
    print("OK")
