"""The Per ID list of the Traces tab, drawn on a canvas: a Treeview colours whole
rows, and here each byte has its own colour."""

import tkinter as tk
import ttkbootstrap as ttk
from collections.abc import Callable
from dataclasses import dataclass
from tkinter import font as tkfont

# How lit a byte or a value is: 1 just changed to 0 not changed, None always changing
Lit = float | None

LIT_COLOUR = "#FFC107"
RIGHT = ("dlc", "cycle", "min", "max", "count")  # columns aligned to the right
BYTES = 8


@dataclass
class Line:
    """What a row shows"""

    texts: dict[str, str]  # by column, except the bytes
    bytes: list[tuple[str, Lit]]
    text: str = ""  # instead of the bytes, e.g. RTR
    wrong_length: bool = False
    opens: bool = False


def blend(back: str, front: str, share: float) -> str:
    """`front` over `back`, as #rrggbb"""
    pairs = zip(bytes.fromhex(back[1:]), bytes.fromhex(front[1:]))
    return "#" + "".join(f"{round(b + (f - b) * share):02x}" for b, f in pairs)


def is_light(colour: str) -> bool:
    r, g, b = bytes.fromhex(colour[1:])
    return 0.299 * r + 0.587 * g + 0.114 * b > 140


class IdList(ttk.Frame):
    """Rows by key. Only the rows on screen are asked for (`line_of`), and the
    signals of the open ones (`signals_of`: name, value and how lit)."""

    def __init__(
        self,
        parent: tk.Misc,
        columns: list[tuple[str, str, int]],  # name, heading, width (px); "data" takes what's left
        font: tkfont.Font,
        row_height: Callable[[], int],
        colours: Callable[[], dict[str, str]],
        line_of: Callable[[int], Line],
        signals_of: Callable[[int], list[tuple[str, str, Lit]]],
        on_layout: Callable[[dict[str, tuple[int, int]]], None],  # each column's x and width
    ) -> None:
        super().__init__(parent)
        self.columns, self.font, self.row_height = columns, font, row_height
        self.colours, self.line_of, self.signals_of, self.on_layout = colours, line_of, signals_of, on_layout
        self.row_keys: list[int] = []
        self.open: set[int] = set()
        self.selected: int | None = None
        self.top = 0  # first line on screen
        self.places: dict[str, tuple[int, int]] = {}
        self._bar_place: tuple[float, float] | None = None
        self._lines: list[tuple[int, int]] = []  # key, and its signal's position or -1
        self._rows: list[dict] = []  # canvas items of each row on screen
        self._shown: dict[int, tuple] = {}  # what each canvas item shows now
        self.head = tk.Canvas(self, highlightthickness=0)
        self.canvas = tk.Canvas(self, highlightthickness=0, takefocus=True)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self._on_bar)
        self.bar.pack(side="right", fill="y")
        self.head.pack(fill="x")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.restyle())
        self.canvas.bind("<MouseWheel>", lambda e: self._scroll(self.top - 3 * round(e.delta / 120)))
        self.canvas.bind("<Button-4>", lambda _: self._scroll(self.top - 3))  # Linux's wheel
        self.canvas.bind("<Button-5>", lambda _: self._scroll(self.top + 3))
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Double-Button-1>", self._on_double)
        for key, step in (("Up", -1), ("Down", 1)):
            self.canvas.bind(f"<{key}>", lambda _, step=step: self._move(step))
        self.canvas.bind("<Prior>", lambda _: self._move(-self._fits()))
        self.canvas.bind("<Next>", lambda _: self._move(self._fits()))
        self.canvas.bind("<Right>", lambda _: self._set_open(self.selected, True))
        self.canvas.bind("<Left>", lambda _: self._set_open(self.selected, False))

    def show(self, keys: list[int]) -> None:
        self.row_keys = keys
        self.draw()

    def restyle(self) -> None:
        """Lays everything out again: another size, font or theme"""
        self.canvas.delete("all")
        self.head.delete("all")
        self._rows.clear()
        self._shown.clear()
        c = self.colours()
        width, height = self.canvas.winfo_width(), self.row_height()
        self.canvas.configure(background=c["bg"])
        self.head.configure(background=c["bg"], height=height)
        fixed = height + sum(w for name, _, w in self.columns if name != "data")
        x = height  # the arrow's place
        for name, heading, w in self.columns:
            if name == "data":
                w = max(width - fixed, self.font.measure("00 " * BYTES) + 10)
            self.places[name] = (x, w)
            right = name in RIGHT
            self.head.create_text(x + w - 8 if right else x, height // 2, text=heading, fill=c["fg"],
                                  anchor="e" if right else "w")
            x += w
        self.on_layout(self.places)
        self.draw()

    def _fits(self) -> int:
        return max(1, self.canvas.winfo_height() // self.row_height())

    def draw(self) -> None:
        if not self.places:
            return  # not on screen yet
        signals = {key: self.signals_of(key) for key in self.row_keys if key in self.open}
        self._lines = [(key, i) for key in self.row_keys for i in range(-1, len(signals.get(key, ())))]
        fits = self._fits()
        self.top = max(0, min(self.top, len(self._lines) - fits))
        c = self.colours()
        for r in range(fits):
            if r == len(self._rows):
                self._rows.append(self._make_row(r))
            row = self._rows[r]
            if self.top + r >= len(self._lines):
                self._fill(row, c, None, [], False)
                continue
            key, i = self._lines[self.top + r]
            chosen = key == self.selected and i < 0
            if i < 0:
                line = self.line_of(key)
                self._fill(row, c, line, [(text, lit) for text, lit in line.bytes], chosen, key in self.open)
            else:
                name, value, lit = signals[key][i]
                self._fill(row, c, Line({"name": name}, [], ""), [], False, signal=(value, lit))
        n = len(self._lines)
        place = (0.0, 1.0) if n <= fits else (self.top / n, (self.top + fits) / n)
        if place != self._bar_place:  # the theme's scrollbar takes about 50 ms to draw
            self._bar_place = place
            self.bar.set(*place)

    def _make_row(self, r: int) -> dict:
        canvas, height = self.canvas, self.row_height()
        top, middle = r * height, r * height + height // 2
        x = self.places["data"][0]
        step = self.font.measure("00 ")
        wide = self.font.measure("00")
        return {
            "back": canvas.create_rectangle(0, top, canvas.winfo_width(), top + height, width=0),
            "arrow": canvas.create_text(height // 2, middle, anchor="center"),
            "texts": {
                name: canvas.create_text(x0 + w - 8 if name in RIGHT else x0, middle, font=self.font,
                                         anchor="e" if name in RIGHT else "w")
                for name, (x0, w) in self.places.items() if name != "data"
            },
            "value_back": canvas.create_rectangle(0, 0, 0, 0, width=0),
            "value": canvas.create_text(x, middle, font=self.font, anchor="w"),
            "bytes": [
                (canvas.create_rectangle(x + i * step - 2, top + 2, x + i * step + wide + 2, top + height - 2, width=0),
                 canvas.create_text(x + i * step, middle, font=self.font, anchor="w"))
                for i in range(BYTES)
            ],
            "top": top,
        }

    def _set(self, item: int, **options: str) -> None:
        """Only what changed, as most of the list stays the same"""
        wanted = tuple(options.items())
        if self._shown.get(item) != wanted:
            self._shown[item] = wanted
            self.canvas.itemconfigure(item, **options)

    def _fill(self, row: dict, c: dict[str, str], line: Line | None, values: list[tuple[str, Lit]], chosen: bool,
              is_open: bool = False, signal: tuple[str, Lit] | None = None) -> None:
        back = c["select"] if chosen else c["bg"]
        fore = c["select_text"] if chosen else c["fg"]
        muted = fore if chosen else c["muted"]

        def look(lit: Lit) -> tuple[str, str]:
            """Background (empty: none) and text colours"""
            if lit is None:
                return "", muted
            share = round(lit * 5) / 5
            if share == 0:
                return "", fore
            colour = blend(back, LIT_COLOUR, share)
            return colour, "#000000" if is_light(colour) else "#ffffff"

        self._set(row["back"], fill=back)
        self._set(row["arrow"], text=("▾" if is_open else "▸") if line is not None and line.opens else "", fill=fore)
        for name, item in row["texts"].items():
            text = line.texts.get(name, "") if line is not None else ""
            if name == "name":
                most = self.places[name][1] // self.font.measure("0") - 1
                text = text if len(text) <= most else text[: most - 1] + "…"
            colour = c["danger"] if name == "dlc" and line is not None and line.wrong_length and not chosen else fore
            self._set(item, text=text, fill=colour)
        for i, (rectangle, text) in enumerate(row["bytes"]):
            shown, lit = values[i] if i < len(values) else ("", 0.0)
            fill, colour = look(lit)
            self._set(rectangle, fill=fill)
            self._set(text, text=shown, fill=colour)
        value, lit = signal if signal is not None else (line.text if line is not None else "", 0.0)
        fill, colour = look(lit)
        if fill:
            x, height = self.places["data"][0], self.row_height()
            self.canvas.coords(row["value_back"], x - 2, row["top"] + 2, x + self.font.measure(value) + 2,
                               row["top"] + height - 2)
        self._set(row["value_back"], fill=fill)
        self._set(row["value"], text=value, fill=colour)

    # Mouse and keys
    def _scroll(self, top: int) -> str:
        self.top = top
        self.draw()
        return "break"

    def _on_bar(self, *args: str) -> None:
        if args[0] == "moveto":
            self._scroll(int(float(args[1]) * len(self._lines)))
        else:
            self._scroll(self.top + int(args[1]) * (self._fits() if args[2] == "pages" else 1))

    def _line_at(self, y: int) -> tuple[int, int] | None:
        position = self.top + y // self.row_height()
        return self._lines[position] if 0 <= position < len(self._lines) else None

    def _set_open(self, key: int | None, on: bool) -> None:
        if key is not None and on != (key in self.open) and (not on or self.line_of(key).opens):
            self.open ^= {key}
            self.draw()

    def _on_click(self, event: tk.Event) -> None:
        self.canvas.focus_set()
        line = self._line_at(event.y)
        if line is None:
            return
        self.selected = line[0]
        if line[1] < 0 and event.x < self.row_height():
            self._set_open(line[0], line[0] not in self.open)
        self.draw()

    def _on_double(self, event: tk.Event) -> None:
        line = self._line_at(event.y)
        if line is not None and line[1] < 0:
            self._set_open(line[0], line[0] not in self.open)

    def _move(self, step: int) -> str:
        if self.row_keys:
            now = self.row_keys.index(self.selected) if self.selected in self.row_keys else (-1 if step > 0 else len(self.row_keys))
            self.selected = self.row_keys[min(max(now + step, 0), len(self.row_keys) - 1)]
            position = self._lines.index((self.selected, -1))
            self.top = max(min(self.top, position), position - self._fits() + 1)
            self.draw()
        return "break"
