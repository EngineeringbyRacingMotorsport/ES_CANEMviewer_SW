"""The filter boxes of the Traces tab. Each column's text becomes a test on
arrays of frames; a text that can't be understood raises ValueError."""

import numpy as np
import re
from .traces import ERROR, REMOTE, Frames, IdRow, keys_of, size_of
from typing import *  # pyright: ignore[reportWildcardImportFromLibrary]

HEX: Final = re.compile(r"[0-9a-fA-F]{1,8}")
NUMBER: Final = re.compile(r"\d+(\.\d+)?")

# Decimals each number is shown with, as a plain number matches what's shown
DECIMALS: Final[dict[str, int]] = {"time": 3, "dlc": 0, "cycle": 1, "min": 1, "max": 1, "count": 0}
FRAME_COLUMNS: Final = ("time", "id", "name", "dlc", "data")  # Cronològic
ROW_COLUMNS: Final = ("id", "name", "dlc", "data", "cycle", "min", "max", "count")  # Per ID


class Columns(NamedTuple):
    """What the tests look at"""

    id: np.ndarray
    flags: np.ndarray
    dlc: np.ndarray
    data: np.ndarray
    numbers: dict[str, np.ndarray]


Test = Callable[[Columns], np.ndarray]


def items_of(text: str) -> tuple[list[str], list[str]]:
    """The items to show and, with a "!" before, to hide"""
    show, hide = [], []
    for item in (part.strip() for part in text.split(",")):
        name = item.removeprefix("!").strip()
        if not name:
            raise ValueError(text)
        (hide if item.startswith("!") else show).append(name)
    return show, hide


def id_test(text: str) -> Test:
    def ranges(items: list[str]) -> tuple[list[tuple[int, int]], bool]:
        found, errors = [], False
        for item in items:
            if item.lower() == "error":
                errors = True
                continue
            ends = [end.strip() for end in item.split("-")]
            if len(ends) > 2 or not all(HEX.fullmatch(end) for end in ends):
                raise ValueError(item)
            found.append((int(ends[0], 16), int(ends[-1], 16)))
        return found, errors

    show, hide = map(ranges, items_of(text))

    def any_of(c: Columns, wanted: tuple[list[tuple[int, int]], bool]) -> np.ndarray:
        error = (c.flags & ERROR) != 0
        hit = np.zeros(len(c.id), bool)
        for low, high in wanted[0]:
            hit |= (c.id >= low) & (c.id <= high)
        return (hit & ~error) | (error & wanted[1])

    everything = show == ([], False)
    return lambda c: (everything | any_of(c, show)) & ~any_of(c, hide)


def name_test(text: str, name_of: Callable[[int, int], str]) -> Test:
    show, hide = ([item.lower() for item in items] for items in items_of(text))

    def fits(name: str) -> bool:
        name = name.lower()
        return (not show or any(s in name for s in show)) and not any(h in name for h in hide)

    known: dict[int, bool] = {}  # by id, as names only depend on it

    def test(c: Columns) -> np.ndarray:
        keys = keys_of(c.id, c.flags)
        unique, first, inverse = np.unique(keys, return_index=True, return_inverse=True)
        for key, i in zip(unique.tolist(), first.tolist()):
            if key not in known:
                known[key] = fits(name_of(int(c.id[i]), int(c.flags[i])))
        return np.array([known[key] for key in unique.tolist()], bool)[inverse] if len(unique) else np.zeros(0, bool)

    return test


def data_test(text: str) -> Test:
    if text.strip().lower() == "rtr":
        return lambda c: (c.flags & REMOTE) != 0
    digits = "".join(text.split())
    if len(digits) % 2 or any(len(part) % 2 for part in text.split()):
        raise ValueError(text)
    pairs = [digits[i : i + 2] for i in range(0, len(digits), 2)]
    if len(pairs) > 8 or not all(pair == "??" or HEX.fullmatch(pair) for pair in pairs):
        raise ValueError(text)
    wanted = [None if pair == "??" else int(pair, 16) for pair in pairs]

    def test(c: Columns) -> np.ndarray:
        size = np.where(c.flags & REMOTE, 0, c.dlc)
        hit = np.zeros(len(c.id), bool)
        for start in range(9 - len(wanted)):
            here = size >= start + len(wanted)
            for i, byte in enumerate(wanted):
                if byte is not None:
                    here = here & (c.data[:, start + i] == byte)
            hit |= here
        return hit

    return test


def number_test(column: str, text: str) -> Test:
    text = text.strip().replace(",", ".")  # the decimal comma
    sign = text[0] if text[0] in "<>" else ""
    ends = [end.strip() for end in text.removeprefix(sign).split("-")]
    if len(ends) > (1 if sign else 2) or not all(NUMBER.fullmatch(end) for end in ends):
        raise ValueError(text)
    low, high = float(ends[0]), float(ends[-1])

    def test(c: Columns) -> np.ndarray:
        shown = np.round(c.numbers[column], DECIMALS[column])  # NaN, where there's none, never fits
        if sign:
            return shown > low if sign == ">" else shown < low
        return (shown >= low) & (shown <= high)

    return test


class TraceFilter:
    """The boxes' texts by column. Those that can't be understood are in
    `wrong`, and are ignored."""

    def __init__(self, texts: dict[str, str], name_of: Callable[[int, int], str]) -> None:
        self.wrong: set[str] = set()
        self._tests: dict[str, Test] = {}
        for column, text in texts.items():
            if not text.strip():
                continue
            try:
                self._tests[column] = (
                    id_test(text) if column == "id"
                    else name_test(text, name_of) if column == "name"
                    else data_test(text) if column == "data"
                    else number_test(column, text)
                )
            except ValueError:
                self.wrong.add(column)

    def active(self, columns: Iterable[str]) -> bool:
        return any(column in self._tests for column in columns)

    def _test(self, c: Columns, columns: Iterable[str]) -> np.ndarray:
        hit = np.ones(len(c.id), bool)
        for column in columns:
            if column in self._tests:
                hit &= self._tests[column](c)
        return hit

    ## Which of the frames from `first` to `last` (not included) pass
    def frames(self, frames: Frames, first: int, last: int) -> np.ndarray:
        part = slice(first, last)
        dlc = frames.dlc[part]
        return self._test(
            Columns(frames.id[part], frames.flags[part], dlc, frames.data[part], {"time": frames.t[part], "dlc": dlc}),
            FRAME_COLUMNS,
        )

    def rows(self, rows: list[IdRow]) -> list[IdRow]:
        if not rows or not self.active(ROW_COLUMNS):
            return rows
        dlc = np.array([row.dlc for row in rows])
        number = lambda name: np.array([getattr(row, name) for row in rows], float)  # None becomes NaN
        columns = Columns(
            np.array([row.id for row in rows]), np.array([row.flags for row in rows]), dlc,
            np.array([list(row.data[: size_of(row.flags, row.dlc)].ljust(8, b"\0")) for row in rows]),
            {"dlc": dlc, "cycle": number("cycle_ms"), "min": number("min_ms"), "max": number("max_ms"), "count": number("count")},
        )
        return [row for row, hit in zip(rows, self._test(columns, ROW_COLUMNS)) if hit]


class FrameList:
    """The frames Cronològic lists, by position. Frames are numbered from the
    start (Frames.start), which stays the same when the oldest are dropped."""

    def __init__(self, frames: Frames, filter: TraceFilter) -> None:
        self.frames, self.filter = frames, filter
        self.filtered = filter.active(FRAME_COLUMNS)
        self._numbers = np.empty(0, np.int64)
        self._seen = 0  # frames looked at so far
        self.update()

    ## Looks only at the frames that came since the last time
    def update(self) -> None:
        if not self.filtered:
            return
        frames = self.frames
        end = frames.start + frames.n
        first = max(self._seen, frames.start)
        new = np.flatnonzero(self.filter.frames(frames, first - frames.start, frames.n)) + first if first < end else []
        kept = self._numbers[np.searchsorted(self._numbers, frames.start) :]
        if len(new) or len(kept) < len(self._numbers):
            self._numbers = np.concatenate([kept, np.asarray(new, np.int64)])
        self._seen = end

    def __len__(self) -> int:
        return len(self._numbers) if self.filtered else self.frames.n

    def number(self, position: int) -> int:
        return int(self._numbers[position]) if self.filtered else self.frames.start + position

    ## Position of the first frame listed from `number` on
    def position(self, number: int) -> int:
        if self.filtered:
            return int(np.searchsorted(self._numbers, number))
        return min(max(number - self.frames.start, 0), self.frames.n)
