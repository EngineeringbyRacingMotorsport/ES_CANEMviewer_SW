"""
Checks how derived signals are saved for each user.

Run from the project root: python -m tests.test_derived
"""

import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch
from src.derived import Derived, DerivedStore, default_path
from src.formula import FormulaError
from src.schema import get_schema
from src.utils import unwrap

SCHEMA = unwrap(get_schema("EMXCAN.json"))


def expect_error(fn: Callable[[], object], word: str) -> str:
    try:
        fn()
    except FormulaError as err:
        assert word in str(err), (word, str(err))
        return str(err)
    raise AssertionError(f"no error mentioning {word!r}")


def test_missing_file_is_empty(path: Path, store: DerivedStore):
    assert store.load() is None and store.items() == []


def test_save_and_reload(path: Path, store: DerivedStore):
    store.load()
    store.save(Derived("Pbat", "iVout * iIout", "W"))
    again = DerivedStore(path, SCHEMA)
    assert again.load() is None
    assert again.items() == [Derived("Pbat", "iVout * iIout", "W")]
    assert json.loads(path.read_text())["version"] == 1


def test_save_rereads_file(path: Path, store: DerivedStore):
    other = DerivedStore(path, SCHEMA)
    other.load()
    store.load()
    other.save(Derived("A", "iVout"))
    store.save(Derived("B", "iIout"))
    fresh = DerivedStore(path, SCHEMA)
    fresh.load()
    assert [d.name for d in fresh.items()] == ["A", "B"]


def test_corrupt_file_moved_aside(path: Path, store: DerivedStore):
    path.write_text("{not json")
    assert "derivats.json.bak" in unwrap(store.load())
    assert store.items() == [] and path.with_name("derivats.json.bak").read_text() == "{not json"


def test_refusals(path: Path, store: DerivedStore):
    store.load()
    store.save(Derived("Pbat", "iVout * iIout"))
    store.save(Derived("Pkw", "Pbat / 1000"))
    expect_error(lambda: store.save(Derived("iVout", "1")), "iVout")  # a real signal
    expect_error(lambda: store.save(Derived("Pkw", "2")), "Pkw")  # taken
    expect_error(lambda: store.save(Derived("X", "nope")), "nope")  # doesn't resolve
    expect_error(lambda: store.save(Derived("Pbat", "Pkw"), "Pbat"), "→")  # a loop
    expect_error(lambda: store.save(Derived("P2", "iVout"), "Pbat"), "Pkw")  # rename with dependents
    expect_error(lambda: store.delete("Pbat"), "Pkw")  # delete with dependents
    store.save(Derived("Pbat", "iVout * iIout * 2"), "Pbat")  # editing in place is fine
    assert unwrap(store.get("Pbat")).formula == "iVout * iIout * 2"


def test_unmovable_bad_file_never_overwritten(path: Path, store: DerivedStore):
    path.write_text('{"version": 1, "derived": [{"name": "Keep", "formula": "iVout"')
    path.with_name("derivats.json.bak").mkdir()  # so the bad file can't be moved aside
    assert store.load() is not None and store.items() == []
    try:
        store.save(Derived("New", "iIout"))
        raise AssertionError("saved over a file it couldn't read")
    except OSError:
        pass
    assert "Keep" in path.read_text()


def test_moved_aside_during_save_warns(path: Path, store: DerivedStore):
    store.load()
    store.save(Derived("A", "iVout"))
    path.write_text("{bad")  # another copy, or a person, broke it meanwhile
    warning = store.save(Derived("B", "iIout"))
    assert warning and "derivats.json.bak" in warning
    assert [d.name for d in store.items()] == ["A", "B"]


def test_failed_write_leaves_no_temp_file(path: Path, store: DerivedStore):
    store.load()
    try:
        with patch("src.derived.os.replace", side_effect=PermissionError("locked")):  # as on Windows
            store.save(Derived("A", "iVout"))
        raise AssertionError("no error")
    except OSError:
        pass
    assert list(path.parent.iterdir()) == []


def test_broken_definition_kept(path: Path, store: DerivedStore):
    path.write_text(json.dumps({"version": 1, "derived": [{"name": "Old", "formula": "gone", "unit": ""}]}))
    store.load()
    assert store.get("Old") is not None and "gone" in unwrap(store.error("Old"))


def test_listeners(path: Path, store: DerivedStore):
    store.load()
    calls = []
    store.listeners.append(lambda a, b: calls.append((a, b)))
    store.save(Derived("A", "iVout"))
    store.save(Derived("B", "iVout"), "A")
    store.delete("B")
    assert calls == [(None, "A"), ("A", "B"), ("B", None)]


def test_default_path():
    os.environ.pop("CANEM_DERIVATS", None)
    with patch.object(sys, "platform", "win32"), patch.dict(os.environ, {"APPDATA": r"C:\A"}):
        assert default_path() == Path(r"C:\A") / "CANEMviewer" / "derivats.json"
    with patch.object(sys, "platform", "darwin"), patch.dict(os.environ, {}):
        assert default_path() == Path.home() / "Library" / "Application Support" / "CANEMviewer" / "derivats.json"
    with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x"}):
        assert default_path() == Path("/x/canemviewer/derivats.json")
    with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {}):
        os.environ.pop("XDG_CONFIG_HOME", None)
        assert default_path() == Path.home() / ".config" / "canemviewer" / "derivats.json"
    with patch.dict(os.environ, {"CANEM_DERIVATS": "/tmp/d.json"}):
        assert default_path() == Path("/tmp/d.json")


def main() -> None:
    for name, test in list(globals().items()):
        if not (name.startswith("test_") and callable(test)):
            continue
        if test.__code__.co_argcount == 0:
            test()
            continue
        # Each test gets its own folder and a store on it
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "derivats.json"
            test(path, DerivedStore(path, SCHEMA))
    print("OK")


if __name__ == "__main__":
    main()
