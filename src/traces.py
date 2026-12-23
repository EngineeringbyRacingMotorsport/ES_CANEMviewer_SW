"""Raw CAN frames for the Traces tab: live from an adapter, or from a CAN log,
kept apart from the JSON and its decoding."""

import can as python_can
import numpy as np
import threading
from collections import deque
from cantools.database.can import Database
from typing import *  # pyright: ignore[reportWildcardImportFromLibrary]

# Frame flags
EXTENDED: Final[int] = 1
REMOTE: Final[int] = 2
ERROR: Final[int] = 4

## Live frames kept in Cronològic; the oldest go first. Per ID counts every frame.
LIVE_LIMIT: Final[int] = 1_000_000

## Recording formats offered, .trc first: PCAN-View opens it
RECORD_TYPES: Final = [("PCAN-View", "*.trc"), ("Vector ASC", "*.asc"), ("Vector BLF", "*.blf")]


class IdRow(NamedTuple):
    """One row of Per ID"""

    key: int  # id, with EXTENDED in bit 29 and errors as ERROR_KEY
    id: int
    flags: int
    dlc: int
    data: bytes
    cycle_ms: float | None  # between the id's last two frames
    count: int


ERROR_KEY: Final[int] = 1 << 31  # every error frame shares one Per ID row


def key_of(frame_id: int, flags: int) -> int:
    if flags & ERROR:
        return ERROR_KEY
    return frame_id | (1 << 29 if flags & EXTENDED else 0)


def flags_of(msg: python_can.Message) -> int:
    return (
        (EXTENDED if msg.is_extended_id else 0)
        | (REMOTE if msg.is_remote_frame else 0)
        | (ERROR if msg.is_error_frame else 0)
    )


def id_text(frame_id: int, flags: int) -> str:
    if flags & ERROR:
        return "Error"
    return f"{frame_id:08X}" if flags & EXTENDED else f"{frame_id:03X}"


def data_text(flags: int, dlc: int, data: bytes) -> str:
    if flags & REMOTE:
        return "RTR"
    return " ".join(f"{b:02X}" for b in data[:dlc])


class Frames:
    """Frames in arrays, oldest first, times in s on the decoding's zero (the
    first frame). `add` may be called from any thread, e.g. the adapter's;
    `collect` moves what was added into the arrays, on the window's thread."""

    def __init__(self, live: bool) -> None:
        self.live = live
        self.n = 0
        self.start = 0  # frames dropped from the front so far: frame i is the (start + i)th
        self.t = np.empty(0, np.float64)
        self.id = np.empty(0, np.uint32)
        self.flags = np.empty(0, np.uint8)
        self.dlc = np.empty(0, np.uint8)
        self.data = np.empty((0, 8), np.uint8)
        self._incoming: deque[tuple[float, int, int, int, bytes]] = deque()
        # Live: every id seen since the start, as [count, last t, previous t, flags, dlc, data]
        self._ids: dict[int, list] = {}
        self._by_id: list[tuple[int, np.ndarray]] | None = None  # file: frame indices of each id
        self._lock = threading.Lock()
        self._writer: python_can.Listener | None = None
        self.recorded = 0
        self.record_error: str | None = None

    ## Any thread: a frame, `t` s after the first. CAN FD frames are left out.
    def add(self, msg: python_can.Message, t: float) -> None:
        if len(msg.data) > 8:
            return
        self._incoming.append((t, msg.arbitration_id, flags_of(msg), msg.dlc, bytes(msg.data)))
        if self._writer is not None:
            with self._lock:
                if self._writer is not None:
                    try:
                        self._writer.on_message_received(msg)
                        self.recorded += 1
                    except Exception as e:
                        # e.g. the disk is full: stop recording, keep receiving
                        self.record_error = str(e)
                        self._close_writer()

    ## Moves the added frames into the arrays, returning how many
    def collect(self) -> int:
        count = len(self._incoming)
        if not count:
            return 0
        batch = [self._incoming.popleft() for _ in range(count)]
        t, ids, flags, dlc, data = zip(*batch)
        self._grow(self.n + count)
        end = self.n + count
        self.t[self.n:end] = t
        self.id[self.n:end] = ids
        self.flags[self.n:end] = flags
        self.dlc[self.n:end] = dlc
        self.data[self.n:end] = np.frombuffer(b"".join(d.ljust(8, b"\0") for d in data), np.uint8).reshape(count, 8)
        self.n = end
        if self.live:
            for frame in batch:
                ft, frame_id, fflags, fdlc, fdata = frame
                row = self._ids.get(key := key_of(frame_id, fflags))
                if row is None:
                    self._ids[key] = [1, ft, None, fflags, fdlc, fdata]
                else:
                    row[0] += 1
                    row[1], row[2], row[3], row[4], row[5] = ft, row[1], fflags, fdlc, fdata
            # shortcut: drops in chunks of a tenth, so the list holds up to 10% more than the limit
            if self.n > LIVE_LIMIT * 1.1:
                self._keep(self.n - LIVE_LIMIT)
        else:
            self._by_id = None
        return count

    def _grow(self, size: int) -> None:
        if size <= len(self.t):
            return
        capacity = max(size, 2 * len(self.t), 1024)
        for name in ("t", "id", "flags", "dlc", "data"):
            old = getattr(self, name)
            new = np.empty((capacity, *old.shape[1:]), old.dtype)
            new[: self.n] = old[: self.n]
            setattr(self, name, new)

    def _keep(self, first: int) -> None:
        """Drops the frames before `first`"""
        for name in ("t", "id", "flags", "dlc", "data"):
            array = getattr(self, name)
            array[: self.n - first] = array[first : self.n]
        self.n -= first
        self.start += first

    def clear(self) -> None:
        """Neteja: empties the lists; the time zero stays"""
        self.collect()
        self.start += self.n
        self.n = 0
        self._ids.clear()

    ## Index of the last frame at or before `ms` (rounded as the decoding does),
    ## -1 if none
    def index_at(self, ms: int) -> int:
        return int(np.searchsorted(self.t[: self.n], (ms + 0.5) / 1000, "left")) - 1

    def end_ms(self) -> int:
        return round(self.t[self.n - 1] * 1000) if self.n else 0

    ## Per ID, sorted by id: live, every frame so far; a file, up to frame `last`
    def per_id(self, last: int | None = None) -> list[IdRow]:
        if self.live:
            rows = [
                IdRow(key, key & 0x1FFFFFFF, flags, dlc, data, None if prev is None else (t - prev) * 1000, count)
                for key, (count, t, prev, flags, dlc, data) in self._ids.items()
            ]
            return sorted(rows)
        if self._by_id is None:
            keys = np.where(
                self.flags[: self.n] & ERROR, ERROR_KEY,
                self.id[: self.n].astype(np.int64) | np.where(self.flags[: self.n] & EXTENDED, 1 << 29, 0),
            )
            unique, inverse = np.unique(keys, return_inverse=True)
            order = np.argsort(inverse, kind="stable")
            splits = np.cumsum(np.bincount(inverse, minlength=len(unique)))[:-1]
            self._by_id = list(zip(unique.tolist(), np.split(order, splits)))
        last = self.n - 1 if last is None else last
        rows = []
        for key, indices in self._by_id:
            count = int(np.searchsorted(indices, last, "right"))
            if count == 0:
                continue
            i = indices[count - 1]
            cycle = (self.t[i] - self.t[indices[count - 2]]) * 1000 if count > 1 else None
            rows.append(IdRow(key, int(self.id[i]), int(self.flags[i]), int(self.dlc[i]),
                              self.data[i].tobytes(), cycle, count))
        return rows

    ## Grava: every frame added from now on goes to `path` (.trc, .asc or .blf)
    def start_recording(self, path: str) -> None:
        writer = python_can.Logger(path)
        with self._lock:
            self._close_writer()
            self._writer, self.recorded, self.record_error = writer, 0, None

    def stop_recording(self) -> None:
        with self._lock:
            self._close_writer()

    @property
    def recording(self) -> bool:
        return self._writer is not None

    def _close_writer(self) -> None:
        writer, self._writer = self._writer, None
        if writer is not None:
            try:
                writer.stop()
            except Exception as e:
                self.record_error = self.record_error or str(e)


## The `.dbc` message of a frame, None if it has none
def dbc_message(db: Database | None, frame_id: int, flags: int):
    if db is None or flags & ERROR:
        return None
    try:
        message = db.get_message_by_frame_id(frame_id)
    except KeyError:
        return None
    return message if message.is_extended_frame == bool(flags & EXTENDED) else None


## A frame's signals as (name, "value unit"), or why it couldn't decode
def decode(db: Database | None, frame_id: int, flags: int, data: bytes) -> list[tuple[str, str]]:
    message = dbc_message(db, frame_id, flags)
    if message is None or flags & REMOTE:
        return []
    try:
        values = message.decode(data, decode_choices=True)
    except Exception as e:
        return [("No es pot descodificar", str(e))]
    texts = []
    for name, value in values.items():  # pyright: ignore[reportAttributeAccessIssue]
        unit = message.get_signal_by_name(name).unit or ""
        shown = value if not isinstance(value, float) else f"{value:.10g}"
        texts.append((name, f"{shown} {unit}".rstrip()))
    return texts
