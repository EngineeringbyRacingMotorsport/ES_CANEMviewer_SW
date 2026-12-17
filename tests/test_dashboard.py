"""
Checks where dashboard tiles may go, and how dashboards are saved for each user.

Run from the project root: python -m tests.test_dashboard
"""

import tempfile
from pathlib import Path
from src.dashboard import (
    DashboardStore, Dashboard, DerivedLine, FormulaLine, Place, RawLine, Tile,
    default_dashboard, fits, from_json, moved, resized, span, to_json,
)


def test_places() -> None:
    assert Place(0, 0, 5, 5).inside() and Place(4, 0, 1, 5).inside() and Place(0, 4, 5, 1).inside()
    assert not Place(4, 4, 1, 2).inside() and not Place(-1, 0).inside() and not Place(0, 0, 0, 1).inside()
    gauge = Place(0, 0, 2, 2)
    assert fits(Place(0, 2, 2, 2), [gauge]) and fits(Place(2, 0, 1, 4), [gauge])
    assert not fits(Place(1, 1, 1, 1), [gauge])  # on the gauge
    assert not fits(Place(1, 2, 1, 4), [gauge])  # off the grid
    assert span((3, 2), (1, 0)) == Place(1, 0, 3, 3)  # any two opposite corners
    assert moved(Place(0, 0, 2, 1), 2, 3) == Place(2, 3, 2, 1)
    assert resized(Place(1, 1, 1, 1), (3, 2)) == Place(1, 1, 3, 2)
    assert resized(Place(2, 2, 2, 2), (0, 0)) == Place(2, 2, 1, 1)  # never below 1×1


def test_json_round_trip() -> None:
    dash = Dashboard("Boxes", 30, [
        Tile("Temps", Place(0, 0, 1, 4), [RawLine("InverterTX", "iRPM"), FormulaLine("iVout * 2")]),
        Tile("X–Y", Place(1, 0, 3, 2), [RawLine("InverterTX", "iRPM")], DerivedLine("Pbat"), {"dots": True}),
        Tile("Rellotge", Place(1, 2, 2, 2), [RawLine("FrontECU_M2", "FpDIGvel")], options={"min": 0, "max": 120}),
    ])
    assert from_json(to_json(dash)) == dash
    full = {cell for tile in default_dashboard().tiles for cell in tile.place.cells()}
    assert len(full) == 25 and from_json(to_json(default_dashboard())) == default_dashboard()  # fills the grid, no overlap
    for bad in (
        {**to_json(dash), "tiles": to_json(dash)["tiles"] + [to_json(dash)["tiles"][0]]},  # overlapping
        {**to_json(dash), "name": " "},
        {**to_json(dash), "tiles": [{**to_json(dash)["tiles"][0], "kind": "Pastís"}]},
    ):
        try:
            from_json(bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


def test_store(folder: Path) -> None:
    path = folder / "dashboards.json"
    store = DashboardStore(path)
    assert store.load() is None and store.names() == [] and store.last() is None
    store.save(Dashboard("Frens", tiles=[Tile("Barra", Place(0, 0), [RawLine("FrontECU_M1", "FpANLbrake")])]))
    store.save(Dashboard("boxes"))
    assert store.names() == ["boxes", "Frens"] and store.last() == "boxes"  # the one saved last is open

    again = DashboardStore(path)  # as when the app reopens
    assert again.load() is None and again.names() == ["boxes", "Frens"] and again.last() == "boxes"
    copy = again.get("Frens")
    copy.tiles.clear()  # changing a copy doesn't change what's saved
    assert len(again.get("Frens").tiles) == 1
    again.set_last("Frens")
    again.delete("Frens")
    assert again.names() == ["boxes"] and again.last() is None

    path.write_text("{not json")
    fresh = DashboardStore(path)
    assert "dashboards.json.bak" in (fresh.load() or "") and fresh.names() == []
    assert path.with_name("dashboards.json.bak").read_text() == "{not json"


def test_unmovable_bad_file_never_overwritten(folder: Path) -> None:
    path = folder / "dashboards.json"
    path.write_text('{"version": 1, "dashboards": [{"name": "Keep"')
    path.with_name("dashboards.json.bak").mkdir()  # so the bad file can't be moved aside
    store = DashboardStore(path)
    assert store.load() is not None and store.names() == []
    try:
        store.save(Dashboard("New"))
        raise AssertionError("saved over a file it couldn't read")
    except OSError:
        pass
    assert "Keep" in path.read_text()


def main() -> None:
    test_places()
    test_json_round_trip()
    for test in (test_store, test_unmovable_bad_file_never_overwritten):
        with tempfile.TemporaryDirectory() as folder:
            test(Path(folder))
    print("OK")


if __name__ == "__main__":
    main()
