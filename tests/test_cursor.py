"""
Checks the values the graphs' cursor reads, and when its box shows.

Run from the project root: python -m tests.test_cursor
"""

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from src.cursor import Entry, GraphCursor, nearest, value_at

NAN = float("nan")


def test_value_at() -> None:
    times, values = np.array([1.0, 2.0, 2.0, 4.0]), np.array([10.0, 20.0, 21.0, NAN])
    assert value_at(times, values, 0.9) is None  # before the first
    assert value_at(times, values, 1.0) == 10  # exactly on one
    assert value_at(times, values, 1.9) == 10  # held, not in between
    assert value_at(times, values, 3.0) == 21  # the newest of two at the same time
    assert value_at(times, values, 5.0) is None  # a formula's gap
    assert value_at(times[:3], values[:3], 99.0) == 21  # after the last
    assert value_at(np.array([]), np.array([]), 1.0) is None


def test_nearest() -> None:
    points = np.array([[0.0, 0.0], [NAN, 1.0], [10.0, 10.0]])
    assert nearest(points, (7.0, 6.0)) == (2, 5.0)
    assert nearest(points[1:2], (0.0, 0.0)) is None
    assert nearest(np.empty((0, 2)), (0.0, 0.0)) is None


def graph(width: float = 6) -> tuple[GraphCursor, Entry]:
    figure = Figure(figsize=(width, 3))
    canvas, axes = FigureCanvasAgg(figure), figure.add_subplot()
    canvas.blit = lambda: None  # only canvases on a screen have it
    (line,) = axes.plot([0, 1, 2], [5, 6, 7])
    axes.set_xlim(0, 4)
    return GraphCursor(canvas, axes), Entry("a", lambda v: f"{v:g} V", line)


def test_time_graph() -> None:
    cursor, entry = graph()
    cursor.show([entry], latest=4.0)
    cursor.canvas.draw()
    t, rows, dots = cursor.read()
    assert (t, rows[0][1:], dots) == (4.0, ("a", "7 V"), [])
    cursor.move(tuple(cursor.axes.transData.transform((1.5, 6))))
    t, rows, dots = cursor.read()
    assert round(t, 6) == 1.5 and rows[0][2] == "6 V" and dots[0][:2] == (1, 6)
    cursor.move(None)
    assert cursor.read()[0] == 4.0
    cursor.show([], None)
    assert cursor.read() is None


def test_xy_graph() -> None:
    cursor, entry = graph()
    entry.times = np.array([10.0, 11.0, 12.0])
    cursor.show([entry], latest=None, x=("x", lambda v: f"{v:g} A"))
    cursor.canvas.draw()
    assert cursor.read()[0] == 12  # the newest point
    cursor.move(tuple(cursor.axes.transData.transform((0.9, 6))))
    t, rows, dots = cursor.read()
    assert t == 11 and [r[1:] for r in rows] == [("x", "1 A"), ("a", "6 V")] and dots[0][:2] == (1, 6)


def test_small_graph() -> None:
    def picture(width: float, shown: bool) -> bytes:
        cursor, entry = graph(width)
        cursor.show([entry] if shown else [], 4.0 if shown else None)
        cursor.canvas.draw()
        return bytes(cursor.canvas.buffer_rgba())

    assert picture(6, True) != picture(6, False)  # the box
    assert picture(1, True) == picture(1, False)  # no box: it would hide the graph


if __name__ == "__main__":
    test_value_at()
    test_nearest()
    test_time_graph()
    test_xy_graph()
    test_small_graph()
    print("OK")
