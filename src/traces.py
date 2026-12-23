"""Raw CAN frames for the Traces tab: live from an adapter, or from a CAN log,
kept apart from the JSON and its decoding."""

import can as python_can
import numpy as np
import threading
import time
from collections import deque
from cantools.database.can import Database, Message
from typing import *  # pyright: ignore[reportWildcardImportFromLibrary]

# Frame flags
EXTENDED: Final[int] = 1
REMOTE: Final[int] = 2
ERROR: Final[int] = 4

## Live frames kept in Cronològic; the oldest go first. Per ID counts every frame.
LIVE_LIMIT: Final[int] = 1_000_000

## A changed byte or signal fades over this time (s)
FADE_S: Final[float] = 1.0
## Always changing: in 90 % of the last 20 comparisons, once there are 10
BUSY_OF: Final[int] = 20
BUSY_LEAST: Final[int] = 10
BUSY_SHARE: Final[float] = 0.9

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
    min_ms: float | None  # shortest and longest cycle so far
    max_ms: float | None
    count: int


class Stream(NamedTuple):
    """The newest frame of an id, or of one of its multiplexer values, and what
    changed before it"""

    t: float
    size: int  # bytes with data
    data: bytes
    changes: list[tuple[float, int]]  # newest first: time, and the bits that changed

    ## How lit some bits are at a time: 1 just changed to 0 faded, or None if
    ## they never stop changing
    def lit(self, bits: int, now: float) -> float | None:
        recent = self.changes[:BUSY_OF]
        if len(recent) >= BUSY_LEAST and sum(1 for _, x in recent if x & bits) >= BUSY_SHARE * len(recent):
            return None
        for t, x in self.changes:
            if now - t >= FADE_S:
                break
            if x & bits:
                return min(1.0, 1 - (now - t) / FADE_S)
        return 0.0


## Bits that changed between two frames; bytes that only one of them has count too
def changed_bits(old: int, old_size: int, new: int, new_size: int) -> int:
    low, high = sorted((old_size, new_size))
    return (old ^ new) | ((1 << 8 * high) - (1 << 8 * low))


def stream_of(recent: Sequence[tuple[float, int, int]]) -> Stream:
    """From (time, data as a little-endian number, size), oldest first"""
    t, value, size = recent[-1]
    changes = [
        (recent[i][0], changed_bits(recent[i - 1][1], recent[i - 1][2], recent[i][1], recent[i][2]))
        for i in range(len(recent) - 1, 0, -1)
    ]
    return Stream(t, size, value.to_bytes(8, "little"), changes)


def size_of(flags: int, dlc: int) -> int:
    return 0 if flags & REMOTE else min(dlc, 8)


FAILED: Final[str] = "No es pot descodificar"  # in place of the signal's name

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


def keys_of(ids: np.ndarray, flags: np.ndarray) -> np.ndarray:
    """key_of, for arrays"""
    return np.where(flags & ERROR, ERROR_KEY, ids.astype(np.int64) | np.where(flags & EXTENDED, 1 << 29, 0))


def split_by(group: np.ndarray, groups: int) -> list[np.ndarray]:
    """Positions of each group, in order"""
    order = np.argsort(group, kind="stable")
    return np.split(order, np.cumsum(np.bincount(group, minlength=groups))[:-1])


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
        # Live: every id seen since the start, as
        # [count, last t, previous t, flags, dlc, data, shortest gap, longest gap]
        self._ids: dict[int, list] = {}
        # Live: the frames `stream_of` needs, by id and multiplexer value
        self._recent: dict[int, dict[int, deque[tuple[float, int, int]]]] = {}
        self._mux: dict[int, int] = {}  # the multiplexer's bits, of the ids that have one
        self._collected = 0.0  # monotonic time of the last frames collected
        # File: frame indices of each id, with its shortest and longest gap up to each
        self._by_id: list[tuple[int, np.ndarray, np.ndarray, np.ndarray]] | None = None
        self._streams: dict[int, list[np.ndarray]] = {}  # file: frame indices by multiplexer value
        self._lock = threading.Lock()
        self._writer: python_can.Listener | None = None
        self.recorded = 0
        self.record_error: str | None = None
        # Time of the recording's first frame, which is 0 when it's opened
        self.record_zero: float | None = None
        self._skips = 0  # flags of the frames the writer leaves out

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
                        if self.record_zero is None and not flags_of(msg) & self._skips:
                            self.record_zero = t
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
                    self._ids[key] = [1, ft, None, fflags, fdlc, fdata, None, None]
                else:
                    gap = ft - row[1]
                    row[:] = (row[0] + 1, ft, row[1], fflags, fdlc, fdata,
                              gap if row[6] is None else min(row[6], gap), gap if row[7] is None else max(row[7], gap))
                self._remember(key, ft, int.from_bytes(fdata, "little"), size_of(fflags, fdlc))
            self._collected = time.monotonic()
            # shortcut: drops in chunks of a tenth, so the list holds up to 10% more than the limit
            if self.n > LIVE_LIMIT * 1.1:
                self._keep(self.n - LIVE_LIMIT)
        else:
            self._by_id = None
            self._streams.clear()
        return count

    def _remember(self, key: int, t: float, value: int, size: int) -> None:
        recent = self._recent.setdefault(key, {}).setdefault(value & self._mux.get(key, 0), deque())
        recent.append((t, value, size))
        # Enough for the last comparisons, and for every change still fading
        while len(recent) > BUSY_OF + 1 and recent[1][0] < t - FADE_S:
            recent.popleft()

    ## The multiplexer's bits by id (see mux_bits), so each value is compared with itself
    def set_mux(self, mux: dict[int, int]) -> None:
        if mux == self._mux:
            return
        self._mux = mux
        self._streams.clear()
        if self.live:
            self._recent.clear()
            # shortcut: from the last 100 000 frames; a multiplexer value not in them shows when it comes again
            for i in range(max(0, self.n - 100_000), self.n):
                flags = int(self.flags[i])
                self._remember(key_of(int(self.id[i]), flags), float(self.t[i]),
                               int.from_bytes(self.data[i].tobytes(), "little"), size_of(flags, int(self.dlc[i])))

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
        self._recent.clear()

    ## Index of the last frame at or before `ms` (rounded as the decoding does),
    ## -1 if none
    def index_at(self, ms: int) -> int:
        return int(np.searchsorted(self.t[: self.n], (ms + 0.5) / 1000, "left")) - 1

    def end_ms(self) -> int:
        return round(self.t[self.n - 1] * 1000) if self.n else 0

    ## Live: the bus time now, which goes on when no frames come
    def now(self) -> float:
        newest = max((row[1] for row in self._ids.values()), default=0.0)
        return newest + time.monotonic() - self._collected

    def _index(self) -> list[tuple[int, np.ndarray, np.ndarray, np.ndarray]]:
        """File: each id's frames"""
        if self._by_id is None:
            unique, inverse = np.unique(keys_of(self.id[: self.n], self.flags[: self.n]), return_inverse=True)
            self._by_id = []
            for key, indices in zip(unique.tolist(), split_by(inverse, len(unique))):
                gaps = np.diff(self.t[indices]) * 1000
                self._by_id.append((key, indices, np.minimum.accumulate(gaps), np.maximum.accumulate(gaps)))
        return self._by_id

    ## Per ID, sorted by id: live, every frame so far; a file, up to frame `last`
    def per_id(self, last: int | None = None) -> list[IdRow]:
        if self.live:
            ms = lambda s: None if s is None else s * 1000
            return sorted(
                IdRow(key, key & 0x1FFFFFFF, flags, dlc, data, None if prev is None else (t - prev) * 1000,
                      ms(low), ms(high), count)
                for key, (count, t, prev, flags, dlc, data, low, high) in self._ids.items()
            )
        last = self.n - 1 if last is None else last
        rows = []
        for key, indices, low, high in self._index():
            count = int(np.searchsorted(indices, last, "right"))
            if count == 0:
                continue
            i = indices[count - 1]
            cycle = shortest = longest = None
            if count > 1:
                cycle = (self.t[i] - self.t[indices[count - 2]]) * 1000
                shortest, longest = float(low[count - 2]), float(high[count - 2])
            rows.append(IdRow(key, int(self.id[i]), int(self.flags[i]), int(self.dlc[i]),
                              self.data[i].tobytes(), cycle, shortest, longest, count))
        return rows

    ## The id's newest frame of each multiplexer value (one if it has none), the
    ## newest first: live, now; a file, at frame `last`, with what changed up to `now` s
    def streams(self, key: int, last: int | None = None, now: float = 0.0) -> list[Stream]:
        if self.live:
            found = [stream_of(list(recent)) for recent in self._recent.get(key, {}).values()]
            return sorted(found, key=lambda s: -s.t)
        if key not in self._streams:
            indices = next((i for k, i, _, _ in self._index() if k == key), np.empty(0, np.int64))
            if key in self._mux:
                values = self.data[indices].view("<u8")[:, 0] & np.uint64(self._mux[key])
                unique, inverse = np.unique(values, return_inverse=True)
                self._streams[key] = [indices[part] for part in split_by(inverse, len(unique))]
            else:
                self._streams[key] = [indices]
        last = self.n - 1 if last is None else last
        found = []
        for indices in self._streams[key]:
            count = int(np.searchsorted(indices, last, "right"))
            if count == 0:
                continue
            fading = int(np.searchsorted(self.t[: self.n], now - FADE_S, "right"))
            first = min(count - BUSY_OF - 1, int(np.searchsorted(indices, fading)) - 1)
            part = indices[max(0, first) : count]
            values = self.data[part].view("<u8")[:, 0].tolist()
            sizes = [size_of(f, d) for f, d in zip(self.flags[part].tolist(), self.dlc[part].tolist())]
            found.append((int(indices[count - 1]), stream_of(list(zip(self.t[part].tolist(), values, sizes)))))
        return [stream for _, stream in sorted(found, key=lambda f: -f[0])]

    ## Grava: every frame added from now on goes to `path` (.trc, .asc or .blf)
    def start_recording(self, path: str) -> None:
        writer = python_can.Logger(path)
        with self._lock:
            self._close_writer()
            # python-can's .trc writer leaves out remote and error frames
            self._skips = REMOTE | ERROR if path.lower().endswith(".trc") else 0
            self.record_zero = None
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


## A frame's length in the `.dbc`, if it isn't the one it has
def expected_length(db: Database | None, frame_id: int, flags: int, dlc: int) -> int | None:
    message = None if flags & REMOTE else dbc_message(db, frame_id, flags)
    return message.length if message is not None and message.length != dlc else None


## A signal's bits, in the frame's data read as a little-endian number
def signal_bits(signal: Any) -> int:
    if signal.byte_order == "little_endian":
        return ((1 << signal.length) - 1) << signal.start
    bits, bit = 0, signal.start  # from the most significant one
    for _ in range(signal.length):
        bits |= 1 << bit
        bit += 15 if bit % 8 == 0 else -1
    return bits


## The bits that say which signals a frame carries, of the messages that have them
def mux_bits(db: Database | None) -> dict[int, int]:
    found = {}
    for message in db.messages if db is not None else ():
        bits = 0
        for signal in message.signals:
            bits |= signal_bits(signal) if signal.is_multiplexer else 0
        if bits:
            found[key_of(message.frame_id, EXTENDED if message.is_extended_frame else 0)] = bits
    return found


## A frame's signals as (name, "value unit"), or why it couldn't decode
def decode(db: Database | None, frame_id: int, flags: int, data: bytes) -> list[tuple[str, str]]:
    message = dbc_message(db, frame_id, flags)
    if message is None or flags & REMOTE:
        return []
    try:
        values = message.decode(data, decode_choices=True)
    except Exception as e:
        return [(FAILED, str(e))]
    texts = []
    for name, value in values.items():  # pyright: ignore[reportAttributeAccessIssue]
        unit = message.get_signal_by_name(name).unit or ""
        shown = value if not isinstance(value, float) else f"{value:.10g}"
        texts.append((name, f"{shown} {unit}".rstrip()))
    return texts


## The signals of an opened Per ID row as (name, "value unit", how lit), with
## each one's last value: every multiplexer value seen counts, newest first
def decode_streams(
    db: Database | None, frame_id: int, flags: int, streams: list[Stream], now: float
) -> list[tuple[str, str, float | None]]:
    message = dbc_message(db, frame_id, flags)
    found: dict[str, tuple[str, float | None]] = {}
    failed = []
    for stream in streams:
        for name, value in decode(db, frame_id, flags, stream.data[: stream.size]):
            if name == FAILED:
                failed.append((name, value, 0.0))
            elif name not in found:
                bits = signal_bits(cast(Message, message).get_signal_by_name(name))
                found[name] = (value, stream.lit(bits, now))
    order = [s.name for s in message.signals] if message is not None else []
    return [(name, *found[name]) for name in order if name in found] + failed[:1]
