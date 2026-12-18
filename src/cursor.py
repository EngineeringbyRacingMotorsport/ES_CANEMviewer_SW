"""
Cursor of the graphs: a line under the mouse, and a box with the time and each
signal's value there, or the latest ones while the mouse is elsewhere. Both are
drawn over a picture of the graph, so following the mouse never redraws it.
"""

import math
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_rgba
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.lines import Line2D
from matplotlib.path import Path
from matplotlib.transforms import Affine2D, IdentityTransform

FONT_SIZE = 8  # points
BOX_ALPHA = 0.8


@dataclass
class Entry:
    """A line of the graph, as the box shows it"""

    name: str
    text: Callable[[float], str]  # a value as shown, with its unit
    line: Line2D
    times: np.ndarray | None = None  # s, of each point; X–Y graphs only


@cache
def load_font(size: int) -> ImageFont.FreeTypeFont:
    """The graphs' own font"""
    return ImageFont.truetype(findfont(FontProperties()), size)


def rgba(colour, alpha: float | None = None) -> tuple[int, ...]:
    return tuple(round(c * 255) for c in to_rgba(colour, alpha))


## Index of the last sample at or before `t`, None before the first one
def index_at(times: np.ndarray, t: float) -> int | None:
    index = int(np.searchsorted(times, t, side="right")) - 1
    return index if index >= 0 else None


## Value held at `t`: the last sample's, never one made up between two. None
## before the first sample, and where the line breaks (NaN).
def value_at(times: np.ndarray, values: np.ndarray, t: float) -> float | None:
    index = index_at(times, t)
    return None if index is None or np.isnan(values[index]) else float(values[index])


## Index of the point nearest to `to`, and its distance; None without points
def nearest(points: np.ndarray, to: tuple[float, float]) -> tuple[int, float] | None:
    distances = np.hypot(points[:, 0] - to[0], points[:, 1] - to[1])
    if not len(points) or np.isnan(distances).all():
        return None
    index = int(np.nanargmin(distances))
    return index, float(distances[index])


class GraphCursor:
    def __init__(self, canvas: FigureCanvasAgg, axes: Axes) -> None:
        self.canvas, self.axes = canvas, axes
        self.entries: Sequence[Entry] = ()
        self.x: tuple[str, Callable[[float], str]] | None = None
        self.latest: float | None = None
        self.mouse: tuple[float, float] | None = None  # px, while it's on the graph
        self.picture = None  # the graph without the cursor
        self.width = 0  # px of the box: the widest so far, so it doesn't shake as values change
        canvas.mpl_connect("draw_event", self.drawn)
        canvas.mpl_connect("motion_notify_event", lambda e: self.move((e.x, e.y) if e.inaxes is self.axes else None))
        canvas.mpl_connect("figure_leave_event", lambda _: self.move(None))
        # A press may start dragging the tile; the line is back when the mouse next moves
        canvas.mpl_connect("button_press_event", lambda _: self.move(None))

    def show(self, entries: Sequence[Entry], latest: float | None, x: tuple[str, Callable[[float], str]] | None = None) -> None:
        """What to read from the graph's next redraw on. `latest` (s) is the time
        shown while the mouse is elsewhere; None for no box. `x` is the name and
        format of an X–Y graph's X, whose latest time is its newest point's."""
        if [e.name for e in entries] != [e.name for e in self.entries]:
            self.width = 0
        self.entries, self.latest, self.x = entries, latest, x

    def drawn(self, _) -> None:
        # Sent before the canvas is copied to the screen, so it never flickers
        self.picture = self.canvas.copy_from_bbox(self.axes.figure.bbox)
        self.paint()

    def move(self, mouse: tuple[float, float] | None) -> None:
        if mouse == self.mouse:
            return
        self.mouse = mouse
        if self.picture is not None:
            self.canvas.restore_region(self.picture)
            self.paint()
            self.canvas.blit()

    def read(self) -> tuple[float, list[tuple[str | None, str, str]], list[tuple[float, float, str]]] | None:
        """(time, rows as (colour, name, value), dots as (x, y, colour))"""
        data = [(e, np.asarray(e.line.get_xdata(orig=False), float), np.asarray(e.line.get_ydata(orig=False), float))
                for e in self.entries]
        if self.x is not None:
            return self.read_xy([(e, xs, ys) for e, xs, ys in data if len(xs)])
        if self.latest is None:
            return None
        t = self.latest
        if self.mouse is not None:
            t = float(self.axes.transData.inverted().transform(self.mouse)[0])
        rows, dots = [], []
        for e, xs, ys in data:
            colour, value = e.line.get_color(), value_at(xs, ys, t)
            rows.append((colour, e.name, "—" if value is None else e.text(value)))
            if value is not None and self.mouse is not None:
                # On the line: at the sample itself, unless the line holds its value up to here
                held = e.line.get_drawstyle() == "steps-post"
                dots.append((t if held else xs[index_at(xs, t)], value, colour))
        return t, rows, dots

    def read_xy(self, data: list[tuple[Entry, np.ndarray, np.ndarray]]):
        # The moment of the point nearest the mouse, or of the newest one
        best = None  # (distance, entry, x, y, time)
        for e, xs, ys in data:
            if self.mouse is not None:
                found = nearest(self.axes.transData.transform(np.column_stack((xs, ys))), self.mouse)
            else:
                valid = np.flatnonzero(~np.isnan(xs + ys))
                found = (int(valid[-1]), -float(e.times[valid[-1]])) if len(valid) else None
            if found is not None and (best is None or found[1] < best[0]):
                best = (found[1], e, xs[found[0]], ys[found[0]], float(e.times[found[0]]))
        if best is None:
            return None
        _, near, x, y, t = best
        rows = [(None, self.x[0], self.x[1](float(x)))]
        for e, xs, ys in data:
            value = float(y) if e is near else value_at(e.times, ys, t)
            rows.append((e.line.get_color(), e.name, "—" if value is None else e.text(value)))
        return t, rows, [(x, y, near.line.get_color())] if self.mouse is not None else []

    def paint(self) -> None:
        reading = self.read()
        if reading is None:
            return
        t, rows, dots = reading
        area, renderer = self.axes.bbox, self.canvas.get_renderer()
        px = self.axes.figure.dpi / 72
        fg = self.axes.xaxis.label.get_color()
        gc = renderer.new_gc()
        gc.set_foreground(fg)
        gc.set_linewidth(0.8)
        gc.set_snap(True)  # sharp, on whole pixels
        if self.mouse is not None and self.x is None:
            renderer.draw_path(gc, Path([(self.mouse[0], area.y0), (self.mouse[0], area.y1)]), IdentityTransform())
        gc.set_linewidth(0)
        gc.set_snap(False)
        for x, y, colour in dots:
            at = self.axes.transData.transform((x, y))
            if area.x0 <= at[0] <= area.x1:
                renderer.draw_path(gc, Path.unit_circle(), Affine2D().scale(2.5 * px).translate(*at), to_rgba(colour))

        # Drawn with Pillow and pasted as an image: each of matplotlib's texts takes
        # ~2 ms, on every redraw of every graph
        font = load_font(round(FONT_SIZE * px))
        pad, row, square = round(4 * px), round(FONT_SIZE * 1.4 * px), round(6 * px)
        title = f"{t:.3f} s"
        wanted = max([font.getlength(title)] + [square + 3 * pad + font.getlength(name) + font.getlength(value) for _, name, value in rows])
        self.width = w = max(self.width, math.ceil(wanted) + 2 * pad)
        h = row * (len(rows) + 1) + pad
        if self.mouse is None and (w > area.width / 2 or h > area.height):
            return  # it would hide most of a small graph
        left, top = area.x0 + pad, area.y1 - pad
        right = area.x1 - pad - w
        if self.mouse is not None and self.mouse[0] <= min(left + w, right) and self.mouse[1] >= top - h:
            left = right  # out of the mouse's way, when there's room
        box = Image.new("RGBA", (w, h))
        draw = ImageDraw.Draw(box)
        draw.rectangle((0, 0, w - 1, h - 1), fill=rgba(self.axes.get_facecolor(), BOX_ALPHA),
                       outline=rgba(self.axes.spines["left"].get_edgecolor()))
        middle = (pad + row) // 2
        draw.text((pad, middle), title, fill=rgba(fg), font=font, anchor="lm")
        for colour, name, value in rows:
            middle += row
            if colour is not None:
                draw.rectangle((pad, middle - square // 2, pad + square - 1, middle - square // 2 + square - 1), fill=rgba(colour))
            draw.text((2 * pad + square, middle), name, fill=rgba(fg), font=font, anchor="lm")
            draw.text((w - pad, middle), value, fill=rgba(fg), font=font, anchor="rm")
        # The renderer takes images from the bottom row up
        renderer.draw_image(gc, round(left), round(top - h), np.asarray(box)[::-1])
        gc.restore()
