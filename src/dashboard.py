"""
Dashboards of the Gràfics page: tiles (graphs and gauges) placed on a 5×5
grid, each covering a rectangle of cells. Each user saves their own by name, in
a file in their app-data folder.
"""

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from .userfile import app_data_dir, read_json, write_json

GRID = 5  # cells per side
FILE_VERSION = 1
DEFAULT_NAME = "Per defecte"
DEFAULT_WINDOW = 10  # s shown by graphs

# Tile types: graphs of many lines, and gauges of a single input
GRAPH_KINDS = ("Temps", "X–Y")
SINGLE_KINDS = ("Rellotge", "Volant", "Barra", "Número")
KINDS = GRAPH_KINDS + SINGLE_KINDS


@dataclass(frozen=True)
class RawLine:
    """A signal as received"""

    message: str
    signal: str


@dataclass(frozen=True)
class DerivedLine:
    """A saved derived signal, by name"""

    name: str


@dataclass(frozen=True)
class FormulaLine:
    """A formula typed on the graph"""

    text: str


GraphLine = RawLine | DerivedLine | FormulaLine


@dataclass(frozen=True)
class Place:
    """Cells a tile covers: from (row, col), `rows` high and `cols` wide"""

    row: int
    col: int
    rows: int = 1
    cols: int = 1

    def inside(self) -> bool:
        return (0 <= self.row and 0 <= self.col and self.rows >= 1 and self.cols >= 1
                and self.row + self.rows <= GRID and self.col + self.cols <= GRID)

    def overlaps(self, other: "Place") -> bool:
        return (self.row < other.row + other.rows and other.row < self.row + self.rows
                and self.col < other.col + other.cols and other.col < self.col + self.cols)

    def cells(self) -> set[tuple[int, int]]:
        return {(r, c) for r in range(self.row, self.row + self.rows) for c in range(self.col, self.col + self.cols)}


def fits(place: Place, others: list[Place]) -> bool:
    """Whether a tile can go at `place`: inside the grid and on no other tile"""
    return place.inside() and not any(place.overlaps(other) for other in others)


def span(a: tuple[int, int], b: tuple[int, int]) -> Place:
    """The rectangle with cells `a` and `b` (row, col) at opposite corners"""
    return Place(min(a[0], b[0]), min(a[1], b[1]), abs(a[0] - b[0]) + 1, abs(a[1] - b[1]) + 1)


def moved(place: Place, row: int, col: int) -> Place:
    return replace(place, row=row, col=col)


def resized(place: Place, last: tuple[int, int]) -> Place:
    """`place` with its bottom-right cell at `last`; never smaller than 1×1"""
    return replace(place, rows=max(1, last[0] - place.row + 1), cols=max(1, last[1] - place.col + 1))


@dataclass
class Tile:
    kind: str
    place: Place
    inputs: list[GraphLine] = field(default_factory=list)  # Y lines of X–Y; one for single-input tiles
    x: GraphLine | None = None  # X–Y only
    options: dict[str, Any] = field(default_factory=dict)  # min, max, range, dots, vertical


@dataclass
class Dashboard:
    name: str
    window: int = DEFAULT_WINDOW
    tiles: list[Tile] = field(default_factory=list)


def default_dashboard() -> Dashboard:
    """Four time graphs filling the grid, two by two; 5 cells don't split in
    halves, so the first row and column get 3 and the others 2"""
    return Dashboard(DEFAULT_NAME, DEFAULT_WINDOW, [
        Tile("Temps", Place(r, c, rows, cols)) for r, rows in ((0, 3), (3, 2)) for c, cols in ((0, 3), (3, 2))
    ])


## The user's dashboards file. CANEM_DASHBOARDS points elsewhere, e.g. to try the
## app without touching the real one.
def default_path() -> Path:
    if override := os.environ.get("CANEM_DASHBOARDS"):
        return Path(override)
    return app_data_dir() / "dashboards.json"


def line_to_json(line: GraphLine) -> dict[str, Any]:
    match line:
        case RawLine(message, signal):
            return {"raw": [message, signal]}
        case DerivedLine(name):
            return {"derived": name}
        case FormulaLine(text):
            return {"formula": text}


def line_from_json(data: dict[str, Any]) -> GraphLine:
    if "raw" in data:
        message, signal = data["raw"]
        line: GraphLine = RawLine(message, signal)
        texts = (message, signal)
    elif "derived" in data:
        line = DerivedLine(data["derived"])
        texts = (line.name,)
    else:
        line = FormulaLine(data["formula"])
        texts = (line.text,)
    if not all(isinstance(t, str) for t in texts):
        raise ValueError("not text")
    return line


def to_json(dashboard: Dashboard) -> dict[str, Any]:
    return {
        "name": dashboard.name,
        "window": dashboard.window,
        "tiles": [{
            "kind": tile.kind,
            "place": [tile.place.row, tile.place.col, tile.place.rows, tile.place.cols],
            "inputs": [line_to_json(line) for line in tile.inputs],
            **({"x": line_to_json(tile.x)} if tile.x is not None else {}),
            "options": tile.options,
        } for tile in dashboard.tiles],
    }


def from_json(data: dict[str, Any]) -> Dashboard:
    """Raises ValueError, KeyError or TypeError for a dashboard it can't use"""
    tiles: list[Tile] = []
    for entry in data["tiles"]:
        place = Place(*(int(n) for n in entry["place"]))
        if entry["kind"] not in KINDS or not fits(place, [t.place for t in tiles]):
            raise ValueError("bad tile")
        if not isinstance(entry.get("options", {}), dict):
            raise ValueError("bad options")
        tiles.append(Tile(entry["kind"], place, [line_from_json(i) for i in entry["inputs"]],
                          line_from_json(entry["x"]) if "x" in entry else None, dict(entry.get("options", {}))))
    if not isinstance(data["name"], str) or not data["name"].strip():
        raise ValueError("bad name")
    return Dashboard(data["name"], max(1, int(data["window"])), tiles)


class DashboardStore:
    """The user's saved dashboards, kept in step with their file"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._items: dict[str, dict[str, Any]] = {}  # name -> dashboard as JSON
        self._last: str | None = None

    def load(self) -> str | None:
        """Reads the file. Returns a warning to show the user if it couldn't be
        read: it's then moved aside, never overwritten. If it can't even be moved
        aside, nothing is saved until it can be read."""
        try:
            data, warning = read_json(self.path, _parse, ({}, None), "els taulers")
        except OSError as err:
            self._items, self._last = {}, None
            return f"{err} No es desarà cap tauler fins que es pugui llegir."
        self._items, self._last = data if data is not None else ({}, None)
        return warning

    def names(self) -> list[str]:
        return sorted(self._items, key=str.lower)

    def get(self, name: str) -> Dashboard | None:
        """A copy of the saved dashboard, to change freely"""
        return from_json(self._items[name]) if name in self._items else None

    def last(self) -> str | None:
        """The dashboard open when the app last closed, if it's still saved"""
        return self._last if self._last in self._items else None

    def save(self, dashboard: Dashboard) -> str | None:
        """Saves it under its name, replacing one with that name. Raises OSError
        if the file can't be read or written. Returns a warning to show, if the
        file had to be moved aside first."""
        items, last, warning = self._latest()
        items[dashboard.name] = to_json(dashboard)
        self._write(items, dashboard.name)
        return warning

    def delete(self, name: str) -> str | None:
        """Like save()"""
        items, last, warning = self._latest()
        items.pop(name, None)
        self._write(items, None if last == name else last)
        return warning

    def set_last(self, name: str | None) -> None:
        """Remembers the dashboard open now, to reopen it next time. Raises OSError
        like save()."""
        items, last, _ = self._latest()
        if last != name:
            self._write(items, name)

    def _latest(self) -> tuple[dict[str, dict[str, Any]], str | None, str | None]:
        """What the file holds now, as another copy of the app may have changed
        it; or, if it had to be moved aside, what this copy holds, with the
        warning. Raises OSError if it can't be read nor moved aside."""
        data, warning = read_json(self.path, _parse, ({}, None), "els taulers")
        items, last = data if data is not None else (self._items, self._last)
        return dict(items), last, warning

    def _write(self, items: dict[str, dict[str, Any]], last: str | None) -> None:
        write_json(self.path, {"version": FILE_VERSION, "last": last,
                               "dashboards": [items[name] for name in sorted(items, key=str.lower)]})
        self._items, self._last = items, last


def _parse(data: Any) -> tuple[dict[str, dict[str, Any]], str | None]:
    if not isinstance(data, dict) or data.get("version") != FILE_VERSION:
        raise ValueError("unknown format")
    # Each one is checked now, so a bad file is moved aside at once
    items = {from_json(entry).name: entry for entry in data["dashboards"]}
    last = data.get("last")
    return items, last if isinstance(last, str) else None
