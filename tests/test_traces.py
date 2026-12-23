"""
Checks the raw frames kept for the Traces tab: finding the frame at a time,
Per ID, the live limit, recording and reading back, and decoding with a .dbc.

Run from the project root: python -m tests.test_traces
"""

import can
import cantools
import os
import tempfile
from src import traces
from src.traces import ERROR, EXTENDED, REMOTE, Frames, data_text, decode, id_text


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


if __name__ == "__main__":
    test_file()
    test_live()
    with tempfile.TemporaryDirectory() as folder:
        test_recording(folder)
    test_text_and_decode()
    print("OK")
