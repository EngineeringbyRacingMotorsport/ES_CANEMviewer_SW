"""
Checks the raw frames kept for the Traces tab: finding the frame at a time,
Per ID, the live limit, recording and reading back, decoding with a .dbc, the
filters, what lights up, and the markers' file.

Run from the project root: python -m tests.test_traces
"""

import can
import cantools
import os
import random
import tempfile
from pathlib import Path
from src import traces
from src.can import read_log
from src.marks import Marks, mark_path
from src.schema import get_all, new_connection
from src.trace_filter import FrameList, TraceFilter
from src.traces import (
    ERROR, EXTENDED, REMOTE, Frames, data_text, decode, decode_streams, expected_length, id_text, mux_bits, signal_bits,
)


def frame(t: float, frame_id: int = 0x100, data: bytes = b"\x01", **kwargs) -> tuple[can.Message, float]:
    kwargs.setdefault("is_extended_id", False)
    return can.Message(timestamp=1000 + t, arbitration_id=frame_id, data=data, **kwargs), t


def test_file() -> None:
    f = Frames(live=False)
    for msg, t in [frame(0.0), frame(0.010, 0x200, b"\xAA\xBB"), frame(0.0104), frame(0.020, 0x100, b"\x02"),
                   frame(0.025, 0x18FF50E5, bytes(8), is_extended_id=True), frame(0.03, data=bytes(12), is_fd=True)]:
        f.add(msg, t)
    assert f.collect() == 5 and f.n == 5  # the CAN FD frame is left out
    assert f.end_ms() == 25

    # Last frame at or before a time, in ms rounded as the decoding stores them
    assert f.index_at(-1) == -1
    assert f.index_at(0) == 0
    assert f.index_at(9) == 0
    assert f.index_at(10) == 2  # 10.4 ms rounds to 10
    assert f.index_at(1000) == 4

    rows = f.per_id(2)
    assert [(r.id, r.count, r.data) for r in rows] == [(0x100, 2, b"\x01" + bytes(7)), (0x200, 1, b"\xAA\xBB" + bytes(6))]
    assert abs(rows[0].cycle_ms - 10.4) < 1e-9 and rows[1].cycle_ms is None
    rows = f.per_id()
    assert [(r.id, r.count) for r in rows] == [(0x100, 3), (0x200, 1), (0x18FF50E5, 1)]
    assert rows[0].data[:1] == b"\x02" and rows[2].flags & EXTENDED


def test_live() -> None:
    traces.LIVE_LIMIT = 10
    f = Frames(live=True)
    for i in range(25):
        f.add(*frame(i / 100))
    f.add(*frame(0.3, is_error_frame=True))
    f.collect()
    assert f.n == 10 and f.t[0] == 0.16 and f.start == 16  # over the limit by 10 %: back down to it
    rows = f.per_id()
    assert [(r.id, r.count) for r in rows][0] == (0x100, 25)  # Per ID still counts every frame
    assert abs(rows[0].cycle_ms - 10) < 1e-9
    assert id_text(0, rows[1].flags) == "Error"
    f.clear()
    assert f.n == 0 and f.per_id() == [] and f.start == 26
    traces.LIVE_LIMIT = 1_000_000


def test_recording(folder: str) -> None:
    sent = [frame(0.0, 0x181, b"\x01\x02\x03")[0],
            can.Message(timestamp=1000.0105, arbitration_id=0x18FF50E5, is_extended_id=True, data=bytes(8)),
            can.Message(timestamp=1000.02, arbitration_id=0x7FF, is_extended_id=False, is_remote_frame=True, dlc=2)]
    for ext in ("trc", "asc", "blf"):
        path = os.path.join(folder, f"rec.{ext}")
        f = Frames(live=True)
        f.add(sent[0], 0)  # before Grava: not recorded
        f.start_recording(path)
        for msg in sent:
            f.add(msg, msg.timestamp - 1000)
        f.stop_recording()
        f.add(sent[0], 1)  # after Atura: not recorded
        assert f.recorded == 3 and f.record_error is None and not f.recording
        back = list(can.LogReader(path))
        # PCAN-View's .trc writer in python-can leaves remote frames out
        expected = sent[:2] if ext == "trc" else sent
        assert [(m.arbitration_id, m.is_extended_id, m.is_remote_frame, bytes(m.data)) for m in back] == \
               [(m.arbitration_id, m.is_extended_id, m.is_remote_frame, bytes(m.data)) for m in expected], ext
        assert abs((back[1].timestamp - back[0].timestamp) - 0.0105) < 1e-4, ext


def test_text_and_decode() -> None:
    assert id_text(0x7F, 0) == "07F" and id_text(0x7F, EXTENDED) == "0000007F" and id_text(0, ERROR) == "Error"
    assert data_text(0, 3, b"\x01\xAB\x00\x00") == "01 AB 00" and data_text(REMOTE, 2, b"") == "RTR"
    db = cantools.database.load_file("EM06CAN.dbc")
    message = db.messages[0]
    data = message.encode({s.name: 0 for s in message.signals}, strict=False)
    texts = decode(db, message.frame_id, 0, data)
    assert len(texts) == len(message.signals) and texts[0][0] == message.signals[0].name
    assert decode(db, message.frame_id, EXTENDED, data) == []  # same number, but extended: another message
    assert decode(db, 0x7AB, 0, data) == [] and decode(None, message.frame_id, 0, data) == []
    assert decode(db, message.frame_id, 0, b"")[0][0] == "No es pot descodificar"


def both(messages: list[tuple[can.Message, float]]) -> list[Frames]:
    """The same frames in an opened log, and live"""
    made = [Frames(live=False), Frames(live=True)]
    for f in made:
        for msg, t in messages:
            f.add(msg, t)
            if f.live:
                f.collect()  # one by one, as in different refreshes
        f.collect()
    return made


def test_changes() -> None:
    # Byte 0 always changes; byte 1 changes once at 0.5 and goes back at 0.51
    sent = [frame(i / 100, 0x100, bytes([i, i == 50, 7])) for i in range(100)]
    for f in both(sent):
        stream, = f.streams(0x100, 99, 0.99)
        assert stream.lit(0xFF, 0.99) is None
        assert abs(stream.lit(0xFF00, 0.99) - 0.52) < 1e-9, stream.lit(0xFF00, 0.99)
        assert stream.lit(0xFF0000, 0.99) == 0 and stream.lit(0xFF00, 1.51) == 0
        row, = f.per_id()
        assert abs(row.min_ms - 10) < 1e-6 and abs(row.max_ms - 10) < 1e-6

    # Not called always changing before 10 comparisons; a longer frame's new bytes changed
    for f in both(sent[:10] + [frame(0.1, 0x100, bytes([9, 0, 7, 0]))]):
        assert f.streams(0x100, 9, 0.09)[0].lit(0xFF, 0.09) == 1 if not f.live else True
        assert f.streams(0x100, 10, 0.1)[0].lit(0xFF000000, 0.1) == 1
    # The shortest and longest cycle, up to a moment in a log
    f, live = both([frame(0.0), frame(0.01), frame(0.05), frame(0.052)])
    assert [round(x) for x in (f.per_id(2)[0].min_ms, f.per_id(2)[0].max_ms)] == [10, 40]
    assert [round(x) for x in (live.per_id()[0].min_ms, live.per_id()[0].max_ms)] == [2, 40]


def test_multiplexed() -> None:
    db = cantools.database.load_file("EMXCAN.dbc")
    message = db.get_message_by_name("InverterTX")
    # Two registers in turns: RegID 48 is steady, 73 changes in every other frame it has
    sent = [frame(i / 10, 0x103, bytes([48, 1, 0] if i % 2 == 0 else [73, i // 4 % 2, 0]) + bytes(5)) for i in range(60)]
    for f in both(sent):
        assert len(f.streams(0x103)) == 1  # without a .dbc
        f.set_mux(mux_bits(db))
        streams = f.streams(0x103, 59, 5.9)
        assert [s.data[0] for s in streams] == [73, 48]
        assert streams[1].lit(0xFFFF, 5.9) == 0 and streams[0].lit(0xFF, 5.9) == 0
        rows = decode_streams(db, 0x103, 0, streams, 5.9)
        names = [name for name, _, _ in rows]
        assert names == [s.name for s in message.signals if s.name in ("RegID", "iRPM", "iTmot")], names
    assert expected_length(db, 0x100, 0, 7) is None and expected_length(db, 0x100, 0, 8) == 7


def test_signal_bits() -> None:
    # Changing any bit of a signal changes its raw value, and no other bit does
    for name in ("EM06CAN.dbc", "EMXCAN.dbc"):
        for message in cantools.database.load_file(name).messages:
            if message.is_multiplexed():
                continue
            data = random.Random(1).randbytes(message.length)
            read = lambda d: message.decode(d, decode_choices=False, scaling=False)
            for signal in message.signals:
                for bit in range(8 * message.length):
                    other = (int.from_bytes(data, "little") ^ 1 << bit).to_bytes(message.length, "little")
                    assert (read(other)[signal.name] != read(data)[signal.name]) == bool(signal_bits(signal) >> bit & 1), signal.name


def test_filter() -> None:
    f, live = both([
        frame(0.0, 0x100, b"\xBE\x3E"), frame(0.5, 0x120, b"\x00\xBE\x3F"), frame(1.0, 0x18FF50E5, bytes(8), is_extended_id=True),
        frame(1.5, 0x100, b"", is_remote_frame=True), frame(2.0, 0, b"", is_error_frame=True), frame(2.5, 0x100, b"\x3E"),
    ])
    name = lambda i, flags: "" if flags & ERROR else {0x100: "FrontECU_M1", 0x120: "RearECU"}.get(i, "—")
    listed = lambda **texts: [FrameList(f, TraceFilter(texts, name)).number(i)
                              for i in range(len(FrameList(f, TraceFilter(texts, name))))]
    assert listed() == [0, 1, 2, 3, 4, 5]
    for column, text, expected in (
        ("id", "100", [0, 3, 5]), ("id", "0100, 18ff50e5", [0, 2, 3, 5]), ("id", "100-1FF", [0, 1, 3, 5]),
        ("id", "!100", [1, 2, 4]), ("id", "100-120,!120", [0, 3, 5]), ("id", "error", [4]), ("id", "!error", [0, 1, 2, 3, 5]),
        ("name", "ecu", [0, 1, 3, 5]), ("name", "front,rear", [0, 1, 3, 5]), ("name", "ecu,!rear", [0, 3, 5]), ("name", "—", [2]),
        ("data", "be 3e", [0]), ("data", "BE", [0, 1]), ("data", "BE ??", [0, 1]), ("data", "?? BE", [1]), ("data", "be3f", [1]),
        ("data", "rtr", [3]), ("dlc", "8", [2]), ("dlc", ">1", [0, 1, 2]), ("dlc", "2-3", [0, 1]),
        ("time", "0.5-1.5", [1, 2, 3]), ("time", "<0,5", [0]), ("time", "2.5", [5]),
    ):
        assert listed(**{column: text}) == expected, (column, text, listed(**{column: text}))
    assert listed(id="100", dlc=">1") == [0]  # they add up
    for column, text in (("id", "10g"), ("id", "100-"), ("id", "!"), ("id", "100,"), ("data", "B"), ("data", "BE 3"),
                         ("dlc", ">"), ("time", "1.x"), ("time", "-3"), ("name", "!")):
        wrong = TraceFilter({column: text}, name)
        assert wrong.wrong == {column} and not wrong.active([column]), (column, text)

    # The last frame listed at a time
    only = FrameList(f, TraceFilter({"id": "100"}, name))
    assert only.number(only.position(f.index_at(1400) + 1) - 1) == 0

    rows = TraceFilter({"cycle": ">900", "count": "3"}, name).rows(f.per_id())
    assert [r.id for r in rows] == [0x100] and rows[0].count == 3
    assert [r.id for r in TraceFilter({"id": "!100", "time": "9"}, name).rows(f.per_id())] == [0x120, 0x18FF50E5, 0]

    # Live: only new frames are looked at, and the dropped ones leave the list
    listing = FrameList(live, TraceFilter({"id": "100"}, name))
    live.add(*frame(3.0))
    live.add(*frame(3.1, 0x200))
    live.collect()
    listing.update()
    assert [listing.number(i) for i in range(len(listing))] == [0, 3, 5, 6]
    live._keep(4)
    listing.update()
    assert [listing.number(i) for i in range(len(listing))] == [5, 6]
    live.clear()
    listing.update()
    assert len(listing) == 0


def test_marks(folder: str) -> None:
    get_all("EM06CAN.json")
    for ext, zero in (("trc", 10.2), ("asc", 10.0), ("blf", 10.0)):  # .trc leaves out the first two frames
        path = os.path.join(folder, f"marks.{ext}")
        mark_path(path).write_text("old")
        f, marks = Frames(live=True), Marks()
        outside = marks.add(9_000)
        f.start_recording(path)
        marks.start_recording(path)
        assert not mark_path(path).exists()
        marks.add(10_000)  # before the first frame is written
        for msg, t in (frame(10.0, is_error_frame=True), frame(10.1, 0x7FF, b"", is_remote_frame=True), frame(10.2), frame(12.0)):
            f.add(msg, t)
        assert f.record_zero == zero
        marks.set_zero(round(f.record_zero * 1000))
        mark = marks.add(11_200)
        marks.rename(mark, "Frena")
        marks.add(11_500, in_file=False)
        marks.stop_recording()
        f.stop_recording()
        marks.rename(outside, "x")
        assert marks.error is None

        raw = Frames(live=False)
        read_log(path, new_connection(), raw)
        opened = Marks.of_log(path)
        assert [(m.ms, m.name) for m in opened.items] == [(0, "Marca 2"), (round(11_200 - zero * 1000), "Frena")], ext
        assert abs(raw.end_ms() - (12_000 - zero * 1000)) <= 1, ext
        opened.remove(opened.items[0])
        assert opened.add(5).name == "Marca 3" and len(Marks.of_log(path).items) == 2

    broken = Path(folder, "broken.trc")
    assert Marks.of_log(str(broken)).error is None  # no markers yet
    mark_path(str(broken)).write_text("{")
    marks = Marks.of_log(str(broken))
    marks.add(5)
    assert marks.error and mark_path(str(broken)).read_text() == "{"
    marks = Marks.of_log(os.path.join(folder, "gone", "x.trc"))
    Path(folder, "gone").write_text("a file, not a folder")
    marks.add(5)
    assert marks.error and len(marks.items) == 1  # couldn't be saved, but not lost


if __name__ == "__main__":
    test_file()
    test_live()
    with tempfile.TemporaryDirectory() as folder:
        test_recording(folder)
        test_marks(folder)
    test_text_and_decode()
    test_changes()
    test_multiplexed()
    test_signal_bits()
    test_filter()
    print("OK")
