import ast
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import math
import os
import re
import sqlite3
import sys
import time

import tkinter as tk
import ttkbootstrap as ttk
from ttkbootstrap.style.theme import ThemeDefinition
import numpy as np
import cantools
from cantools.database.can import Database
from tkinter import filedialog, font, messagebox, simpledialog
from .idlist import IdList, Line
from .marks import Mark, Marks
from .trace_filter import DECIMALS, FRAME_COLUMNS, ROW_COLUMNS, FrameList, TraceFilter
from .traces import (
    ERROR,
    LIVE_LIMIT,
    RECORD_TYPES,
    Frames,
    IdRow,
    Stream,
    data_text,
    dbc_message,
    decode,
    decode_streams,
    expected_length,
    id_text,
    mux_bits,
    size_of,
)
from .can import DRIVERS, CanBusReceiver, Loaded, detect_channels, read_recording, supported_interfaces
from .schema import (
    ModeLimits,
    Schema,
    Signal,
    get_all,
    get_schema,
    load_database,
    new_connection,
    quote_ident,
    save_limits,
    set_connection,
)
from .state import (
    PHASE_MESSAGE,
    PHASE_SIGNAL,
    STATES,
    Phase,
    State,
    get_last_samples,
    get_latest_state,
    get_latest_times,
    get_newest_time,
    get_oldest_time,
    get_phase,
    get_phase_changes,
    get_samples_between,
    limits_in,
)
from .cursor import Entry, GraphCursor
from .dashboard import (
    DEFAULT_NAME, DEFAULT_WINDOW, GRAPH_KINDS, GRID, KINDS, Dashboard, DashboardStore, DerivedLine,
    FormulaLine, GraphLine, Place, RawLine, Tile, default_dashboard, fits, moved, resized, span, to_json,
)
from .dashboard import default_path as dashboards_path
from .derived import Derived, DerivedStore, default_path
from .formula import CONSTANTS, FUNCTIONS, Formula, FormulaError, is_discrete, read_window
from .rules import OVERLAP, number_text, parse, problems, saved_text, shown_text, stretches
from .sdc import reordered, resolve_order
from .userfile import app_data_dir, read_json, write_json
from .utils import read_text_file, unwrap
from can.typechecking import AutoDetectedConfig
from collections.abc import Callable
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

POLL_MS = 200
MARK_COLOUR = "#D6336C"  # markers of Traces; none of the phases' colours
STATE_COLOURS = {State.OK: "lightgreen", State.WARNING: "#FFE08A", State.CRITICAL: "#FF8A80"}
NO_DATA_COLOUR = "#E0E0E0"
PHASE_NAMES = {Phase.I: "INIT", Phase.P: "PRE", Phase.T: "TS", Phase.R: "R2D"}
# TSAL light: green when the TSAL says it's safe, red when HVDB sees high voltage
TSAL_GREEN = ("TSALGreen", "TpINTled")
TSAL_RED = ("HVDB", "DpTHRhv")
TSAL_COLOURS = {"green": STATE_COLOURS[State.OK], "red": STATE_COLOURS[State.CRITICAL], "off": "#D0D0D0"}
BAR_FONT = ("TkDefaultFont", 10, "bold")  # TSAL light and phase squares
# Values shown beside the Traffic light grid, as (message, signal)
KEY_VALUES = [
    ("FrontECU_M2", "FpDIGvel"),
    ("FrontECU_M1", "FpDIGRpot"),
    ("FrontECU_M1", "FpDIGLpot"),
    ("FrontECU_M1", "FpANLbrake"),
    ("IMD_Info_Voltage", "imdHVsystvolt"),
    ("IMD_Info_IsolationDetail", "imdRisooriginal"),
    ("InverterTX", "iRPM"),
    ("InverterTX", "iTmot"),
]

ICONS_DIR = Path(__file__).parent / "icons"
SCHEMA_PATH = "EMXCAN.json"  # used until another is chosen in Configuració > Font de dades

# Light or dark, chosen in Configuració > Aparença and kept for the next start
LIGHT_THEME, DARK_THEME = "canem-light", "canem-dark"
CORPORATE_COLOUR = "#0A594D"
# The bootstrap themes with the corporate colour as primary; on the dark background
# a lighter tint of it, as #0A594D itself is too dark to read there (contrast 1.9)
THEME_BASES = {LIGHT_THEME: ("bootstrap-light", CORPORATE_COLOUR), DARK_THEME: ("bootstrap-dark", "#209281")}
# Run after the theme changes, to recolour what the app draws with its own colours
theme_listeners: list[Callable[[], None]] = []


def is_dark() -> bool:
    return ttk.Style().theme_use() == DARK_THEME


def ink() -> dict[str, str]:
    """Colours for what the app draws itself (canvases, graphs, coloured
    labels), in the theme in use. State and phase colours stay the same in both,
    with black text on them."""
    colours = ttk.Style().colors
    dark = is_dark()
    return {
        "bg": colours.bg,
        "fg": colours.fg,
        "primary": colours.primary,
        "muted": "#9AA0A6" if dark else "#808080",  # secondary text, ticks, outlines
        "strong": "#C8CDD2" if dark else "#404040",  # steering wheel, minute lines
        "faint": "#3A3F45" if dark else "#E4E4E4",  # gauge track
        "off": "#343A40" if dark else "#F5F5F5",  # unlit phase squares and TSAL light
        "off_text": "#6C757D" if dark else "#A0A0A0",
        "no_data": "#495057" if dark else NO_DATA_COLOUR,
    }


def theme_axes(figure: Figure, axes) -> None:
    """A matplotlib graph in the theme's colours; call after the axes are cleared"""
    c = ink()
    figure.set_facecolor(c["bg"])
    axes.set_facecolor(c["bg"])
    axes.tick_params(which="both", colors=c["fg"])
    for spine in axes.spines.values():
        spine.set_edgecolor(c["muted"])
    for text in (axes.xaxis.label, axes.yaxis.label, axes.title, axes.xaxis.get_offset_text(), axes.yaxis.get_offset_text()):
        text.set_color(c["fg"])


def settings_path() -> Path:
    """The user's app settings; CANEM_SETTINGS points elsewhere, e.g. for tests"""
    return Path(os.environ["CANEM_SETTINGS"]) if "CANEM_SETTINGS" in os.environ else app_data_dir() / "settings.json"


def read_settings() -> dict:
    def parse(data: object) -> dict:
        if not isinstance(data, dict):
            raise ValueError("not an object")
        return data

    try:
        data, _ = read_json(settings_path(), parse, {}, "la configuració")
    except OSError:
        return {}  # unreadable and can't be moved aside: the defaults, nothing lost
    return data or {}


def check_schema(path: str) -> None:
    """Raises OSError or ValueError if the app can't start with this signals file"""
    messages = Schema.model_validate_json(read_text_file(path)).Messages
    needed = [*KEY_VALUES, TSAL_GREEN, TSAL_RED, (PHASE_MESSAGE, PHASE_SIGNAL)]
    if missing := [s for m, s in needed if m not in messages or s not in messages[m].Signals]:
        raise ValueError(f"hi falten senyals: {', '.join(missing)}")


def chosen_schema() -> str:
    """The signals file chosen in the settings, or the default if it can't be used"""
    path = read_settings().get("schema")
    try:
        if isinstance(path, str):
            check_schema(path)
            return path
    except (OSError, ValueError) as err:
        print(f"Error: {path}: {err}")
    return SCHEMA_PATH


def register_themes() -> None:
    style = ttk.Style()
    for name, (base, primary) in THEME_BASES.items():
        base_theme = style._theme_definitions[base]  # no public getter for a theme's palette in ttkbootstrap 2.2
        colours = {**vars(base_theme.colors), "primary": primary}
        style.register_theme(ThemeDefinition(name, colours, mode=base_theme.mode))


def apply_theme(dark: bool) -> None:
    ttk.Style().theme_use(DARK_THEME if dark else LIGHT_THEME)
    for listener in theme_listeners:
        listener()

# Time (ms) every page shows. None shows the newest data (CAN); in Datalogger
# mode the timeline sets it.
view_time: int | None = None


def current_time() -> int | None:
    """Time shown by every page, None while there's no data"""
    return view_time if view_time is not None else get_newest_time()


def signals_by_board(schema: Schema) -> dict[str, dict[str, list[str]]]:
    """Signal names grouped by sending board, then by message"""
    boards: dict[str, dict[str, list[str]]] = {}
    for name, message in schema.Messages.items():
        board = message.Senders[0] if message.Senders else "Other"
        boards.setdefault(board, {})[name] = list(message.Signals)
    return boards


def load_svg(name: str, width: int) -> tk.PhotoImage:
    """Tk 8.7+ renders SVGs itself; older versions need the tksvg package."""
    path = str(ICONS_DIR / name)
    if tk.TkVersion >= 8.7:
        return tk.PhotoImage(file=path, format=f"svg -scaletowidth {width}")
    import tksvg

    return tksvg.SvgImage(file=path, scaletowidth=width)

def px(size: float) -> int:
    """Pixels on this screen for a size given at 125% Windows scaling, so it keeps
    up with the text, which Tk scales itself"""
    return round(size * ttk.Style().master.winfo_fpixels("1i") / 120)


def scrolled(parent: tk.Misc) -> ttk.ScrolledFrame:
    """A frame that scrolls when it's taller than its place, with no bar when it isn't"""
    frame = ttk.ScrolledFrame(parent, padding=0)

    def fit(_: tk.Event) -> None:
        (frame.show_scrollbars if frame.winfo_reqheight() > frame.container.winfo_height() else frame.hide_scrollbars)()

    frame.container.bind("<Configure>", fit, add="+")
    frame.bind("<Configure>", fit, add="+")
    return frame


def flow(box: tk.Misc) -> None:
    """Places the box's widgets side by side, on as many lines as its width needs"""
    x = y = height = 0
    for child in box.winfo_children():
        width, height = child.winfo_reqwidth() + 4, child.winfo_reqheight() + 4
        if x and x + width > box.winfo_width():
            x, y = 0, y + height
        child.place(x=x + 2, y=y + 2)
        x += width
    box.configure(height=y + height)


def build_trafficlight(parent_frame, signals):
    """Crea els elements visuals del Traffic Light una sola vegada."""
    schema = unwrap(get_schema())
    grid_view = ttk.Frame(parent_frame)
    grid_view.pack(fill="both", expand=True)
    node_view: dict[str, Callable[[], None]] = {}  # "refresh" / "close" of the open node, if any

    scroll = scrolled(grid_view)
    scroll.pack(pady=5, padx=5, side="left", fill="both", expand=True)
    lightframe = ttk.Frame(scroll, borderwidth=2, relief="ridge")
    lightframe.pack(fill="x")

    labels: dict[str, dict[str, ttk.Label]] = {}  # message -> signal -> label
    board_column_width = max((len(str(board)) for board in signals), default=8) + 1
    message_column_width = max((len(str(message)) for messages in signals.values() for message in messages), default=1) + 1

    for board, messages in signals.items():
        board_frame = ttk.Frame(lightframe, borderwidth=2, relief="ridge")
        board_frame.pack(pady=2, padx=2, anchor="w", fill="x")
        board_frame.columnconfigure(1, weight=1)

        board_label = ttk.Label(board_frame, text=board, width=board_column_width, font=("TkDefaultFont", 10, "bold"), anchor="nw",)
        board_label.grid(row=0, column=0, rowspan=max(len(messages), 1), pady=2, padx=2, sticky="nw",)
        for widget in (board_frame, board_label):
            clickable(widget, lambda board=board: open_node(board))

        for row, (message, signals_in_message) in enumerate(messages.items()):
            message_frame = ttk.Frame(board_frame, borderwidth=2, relief="ridge")
            message_frame.grid(row=row, column=1, pady=2, padx=2, sticky="ew")

            message_label = ttk.Label(message_frame, text=message, width=message_column_width, anchor="w")
            message_label.grid(row=0, column=0, pady=2, padx=2, sticky="w")
            message_frame.columnconfigure(1, weight=1)
            cells = ttk.Frame(message_frame)
            cells.grid(row=0, column=1, sticky="ew")
            cells.bind("<Configure>", lambda event: flow(event.widget))
            for widget in (message_frame, message_label, cells):
                clickable(widget, lambda board=board: open_node(board))
            for signal in signals_in_message:
                signal_frame = ttk.Frame(cells, borderwidth=2, relief=None)
                label = ttk.Label(signal_frame, text=signal, padding=(5,0))
                label.pack(pady=0, padx=0, anchor="center")
                labels.setdefault(message, {})[signal] = label
                for widget in (signal_frame, label):
                    clickable(widget, lambda board=board, message=message, signal=signal: open_node(board, (message, signal)))

    def refresh() -> None:
        """Colours each signal by its state at the time shown, in that time's phase"""
        if not parent_frame.winfo_ismapped():
            return  # drawn when the page is shown
        if "refresh" in node_view:
            node_view["refresh"]()
            return  # it covers the grid, which is refreshed when it closes
        phase = get_phase(view_time) or Phase.I
        c = ink()
        for message, message_labels in labels.items():
            states = get_latest_state(phase, message, view_time)
            for signal, label in message_labels.items():
                state = states.get(signal)
                set_look(label, background=STATE_COLOURS[state[1]] if state else c["no_data"],
                         foreground="black" if state else c["fg"])
        refresh_values()

    def open_node(node: str, selected: tuple[str, str] | None = None) -> None:
        if "close" in node_view:
            node_view["close"]()
        grid_view.pack_forget()
        node_view.update(build_node_view(parent_frame, schema, node, signals[node], selected))

    def close_node() -> None:
        if "close" in node_view:
            node_view.pop("close")()
            node_view.pop("refresh")
            grid_view.pack(fill="both", expand=True)
            refresh()

    # Clicking the "Traffic light" tab goes back to the grid
    notebook = parent_frame.master

    def on_tab_click(event: tk.Event) -> None:
        try:
            index = notebook.index(f"@{event.x},{event.y}")
        except tk.TclError:
            return  # not on a tab
        if notebook.tabs()[index] == str(parent_frame):
            close_node()

    notebook.bind("<Button-1>", on_tab_click, add="+")

    # Key values beside the grid, at the time shown
    values_frame = ttk.Frame(grid_view, borderwidth=2, relief="ridge", padding=(8, 4))
    values_frame.pack(pady=5, padx=5, anchor="n", side="right", before=scroll.container)  # never squeezed out by the grid
    value_labels: dict[tuple[str, str], ttk.Label] = {}
    for message, name in KEY_VALUES:
        ttk.Label(values_frame, text=name, font=("TkDefaultFont", 9), bootstyle="secondary").pack(anchor="w", pady=(4, 0))
        value_labels[(message, name)] = ttk.Label(values_frame, font=("TkDefaultFont", 12, "bold"), width=11)
        value_labels[(message, name)].pack(anchor="w")

    def refresh_values() -> None:
        for (message, name), label in value_labels.items():
            sample = get_last_samples(message, name, 1, view_time)
            if not sample:
                set_look(label, text="—")
                continue
            value = sample[0][1]
            unit = schema.Messages[message].Signals[name].Unit
            set_look(label, text=f"{value if isinstance(value, int) else f'{value:.1f}'} {unit or ''}".strip())

    parent_frame.bind("<Map>", lambda _: refresh(), add="+")
    return refresh


def set_look(widget: tk.Misc, **options: str) -> None:
    """Configures only what differs from what the widget has: Tk repaints it even for the same value"""
    changed = {name: value for name, value in options.items() if str(widget.cget(name)) != value}
    if changed:
        widget.configure(**changed)


def clickable(widget: tk.Widget, command: Callable[[], None]) -> None:
    widget.configure(cursor="hand2")
    widget.bind("<Button-1>", lambda _: command())


def format_value(signal: Signal, value: int | float) -> str:
    # Integers in full; floats without the noise of their binary representation
    text = str(int(value)) if float(value).is_integer() else f"{value:.10g}"
    choices = signal.choice_labels()
    if value in choices:
        text += f" ({choices[value]})"
    return text


def value_text(signal: Signal | None, unit: str) -> Callable[[float], str]:
    """How a graph's cursor shows the values of a received signal, or of a formula (None)"""
    return lambda value: f"{format_value(signal, value) if signal else f'{value:.6g}'} {unit}".strip()


def short(label: str) -> str:
    return label if len(label) <= TAG_FORMULA_CHARS else label[: TAG_FORMULA_CHARS - 1] + "…"


def colour_tags(tree: ttk.Treeview) -> None:
    """Row colours by state, in the theme in use"""
    c = ink()
    tree.tag_configure("none", background=c["no_data"], foreground=c["fg"])
    for state, colour in STATE_COLOURS.items():
        tree.tag_configure(state.name, background=colour, foreground="black")


def build_node_view(
    parent_frame, schema: Schema, node: str, messages: dict[str, list[str]], selected: tuple[str, str] | None
) -> dict[str, Callable[[], None]]:
    """Taules dels missatges d'un node a l'esquerra i gràfic del senyal triat a la dreta.
    Returns its "refresh" and "close" functions."""
    view = ttk.Frame(parent_frame)
    view.pack(fill="both", expand=True, padx=5, pady=5)
    ttk.Label(view, text=node, font=("TkDefaultFont", 12, "bold")).pack(anchor="w", pady=(0, 5))
    left = scrolled(view)
    left.pack(side="left", fill="y", anchor="n")
    right = ttk.Frame(view)
    right.pack(side="left", fill="both", expand=True, padx=(10, 0))

    # Messages without signals have nothing to show
    messages = {message: signals_in_message for message, signals_in_message in messages.items() if signals_in_message}
    tables: dict[str, ttk.Treeview] = {}
    for message, signals_in_message in messages.items():
        box = ttk.Labelframe(left, text=message, padding=4)
        box.pack(fill="x", anchor="n", pady=3)
        tree = ttk.Treeview(box, columns=("value", "unit", "age"), height=len(signals_in_message), selectmode="browse")
        for column, text, width in (("#0", "Senyal", 170), ("value", "Valor", 120), ("unit", "Unitat", 60), ("age", "Fa (ms)", 70)):
            tree.heading(column, text=text, anchor="w")
            tree.column(column, width=px(width), stretch=False, anchor="w" if column == "#0" else "e")
        for signal in signals_in_message:
            tree.insert("", "end", iid=signal, text=signal, values=("—", schema.Messages[message].Signals[signal].Unit, "—"), tags=("none",))
        tree.pack(fill="x")
        tree.bind("<<TreeviewSelect>>", lambda _, message=message: select(message))
        tables[message] = tree
    left.update_idletasks()
    left.container.grid_propagate(False)
    left.container.configure(width=left.winfo_reqwidth() + left.vbar.winfo_reqwidth())

    # Packed before the graph, which then takes the space that's left
    controls = ttk.Frame(right)
    controls.pack(side="bottom", anchor="w", pady=5)
    # Small requested size: the graph grows to fill the window, never past it
    figure = Figure(figsize=(4, 3), layout="constrained")
    axes = figure.add_subplot()
    (line,) = axes.plot([], [], marker=".", markersize=3, linewidth=1)
    axes.set_xlabel("Temps (s)")
    axes.grid(True, alpha=0.3)
    canvas = FigureCanvasTkAgg(figure, master=right)
    canvas.get_tk_widget().pack(fill="both", expand=True)
    cursor = GraphCursor(canvas, axes)
    ttk.Label(controls, text="Últims").pack(side="left")
    count = ttk.Spinbox(controls, from_=10, to=5000, increment=50, width=6, command=lambda: draw())
    count.set(200)
    count.pack(side="left", padx=5)
    count.bind("<Return>", lambda _: draw())
    ttk.Label(controls, text="valors").pack(side="left")

    graphed: list[tuple[str, str]] = []  # the selected (message, signal)
    # What the graph, the tables' rows and their colours show now, to skip redrawing the same
    drawn: list[tuple | None] = [None]
    shown: dict[tuple[str, str], tuple] = {}
    coloured: list[str | None] = [None]

    def select(message: str) -> None:
        tree = tables[message]
        if not tree.selection():
            return  # cleared because another table was selected
        for other in tables.values():
            if other is not tree:
                other.selection_remove(other.selection())
        graphed[:] = [(message, tree.selection()[0])]
        draw()

    def draw() -> None:
        if not graphed:
            return
        message, signal = graphed[0]
        try:
            # Typed values aren't bound by the spinbox's range
            limit = min(5000, max(1, int(count.get())))
        except ValueError:
            limit = 200
        samples = get_last_samples(message, signal, limit, view_time)
        newest = current_time()
        wanted = (message, signal, newest, ink()["bg"], samples)
        if wanted == drawn[0]:
            return
        drawn[0] = wanted
        line.set_data([t / 1000 for t, _ in samples], [v for _, v in samples])
        unit = schema.Messages[message].Signals[signal].Unit
        cursor.show([Entry(signal, value_text(schema.Messages[message].Signals[signal], unit), line)],
                    None if newest is None else newest / 1000)
        axes.set_title(signal)
        axes.set_ylabel(unit)
        theme_axes(figure, axes)  # every draw, so it follows a change of theme
        # Both axes follow the samples shown
        axes.relim()
        axes.autoscale_view()
        canvas.draw_idle()

    def refresh() -> None:
        phase = get_phase(view_time) or Phase.I
        newest = current_time()
        background = ink()["bg"]
        if coloured[0] != background:  # the first time, and after a change of theme
            coloured[0] = background
            for tree in tables.values():
                colour_tags(tree)
        for message, tree in tables.items():
            signals = schema.Messages[message].Signals
            states = get_latest_state(phase, message, view_time)
            times = get_latest_times(message, view_time)
            for signal in tree.get_children():
                unit = signals[signal].Unit
                if signal in states and newest is not None:
                    value, state = states[signal]
                    row = (format_value(signals[signal], value), unit, newest - times[signal]), (state.name,)
                else:
                    row = ("—", unit, "—"), ("none",)
                if shown.get((message, signal)) != row:
                    shown[message, signal] = row
                    tree.item(signal, values=row[0], tags=row[1])
        draw()

    if selected is None and messages:
        first_message = next(iter(messages))
        selected = (first_message, messages[first_message][0])
    if selected is not None:
        message, signal = selected
        tables[message].selection_set(signal)
        tables[message].see(signal)
        graphed[:] = [(message, signal)]
    refresh()
    return {"refresh": refresh, "close": view.destroy}

TAG_FORMULA_CHARS = 30  # longer typed formulas are shortened in their tag
TILE_TITLE_FONT = ("TkDefaultFont", 9, "bold")


def raw_formula(line: RawLine) -> Formula:
    """A received signal as a formula of itself, so it's read with the same
    holding and expiry as formulas"""
    return Formula(line.signal, ast.Name(id=line.signal, ctx=ast.Load()), {line.signal: line.message})


def describe(item: GraphLine, store: DerivedStore, schema: Schema) -> tuple[str, str, Formula | None, str | None]:
    """(label, unit, formula to read it with, why it can't be drawn)"""
    match item:
        case RawLine(message, name):
            if message not in schema.Messages or name not in schema.Messages[message].Signals:
                return name, "", None, f"{name} no és al DBC"
            return name, schema.Messages[message].Signals[name].Unit, raw_formula(item), None
        case DerivedLine(name):
            derived = store.get(name)
            label, unit, text = name, derived.unit if derived else "", name
        case FormulaLine(text):
            label, unit = text, ""
    try:
        return label, unit, store.resolve(text), None
    except FormulaError as err:
        return label, unit, None, str(err)


def last_value(formula: Formula, schema: Schema, at: int) -> float | None:
    """The formula's value at time `at` (ms); None when it has none (no samples
    yet, or its inputs expired). Each input's sample before `at` is read too, so
    reading only `at` is enough, and cheap."""
    _, values = read_window(formula, schema, at, at)
    return float(values[-1]) if len(values) and np.isfinite(values[-1]) else None


class TileView:
    """A tile of the dashboard: a frame with a title to drag it by; while
    editing, its type and options beside the title, ✕, and a corner to drag to
    resize it"""

    def __init__(self, parent: tk.Widget, tile: Tile, on_click: Callable[[], None], store: DerivedStore) -> None:
        self.kind, self.place, self.options = tile.kind, tile.place, dict(tile.options)
        self.items: list[GraphLine] = list(tile.inputs)
        self.x: GraphLine | None = tile.x
        self.store = store
        self.number, self.editing = 0, False
        self.box = ttk.Labelframe(parent, padding=2)
        # The title row, as the frame's label: a child of the frame, so it's above it
        self.header = ttk.Frame(self.box)
        self.title = ttk.Label(self.header, font=TILE_TITLE_FONT, cursor="fleur")
        self.title.pack(side="left")
        self.settings = ttk.Frame(self.header)  # type and options, filled by the page
        self.close_button = ttk.Button(self.header, text="✕", padding=(3, 0), bootstyle="danger-outline", cursor="hand2")
        self.box.configure(labelwidget=self.header)
        self.grip = ttk.Label(self.box, text="◢", foreground="#808080", cursor="size_nw_se")
        for widget in (self.box, self.title, self.header):
            widget.bind("<Button-1>", lambda _: on_click(), add="+")

    def model(self) -> Tile:
        return Tile(self.kind, self.place, list(self.items), self.x, dict(self.options))

    def set_number(self, number: int) -> None:
        self.number = number
        # While editing, the type shows in its dropdown beside the number
        self.title["text"] = f"{number} ·" if self.editing else f"{number} · {self.kind}"

    def set_editing(self, editing: bool) -> None:
        self.editing = editing
        self.set_number(self.number)
        # ✕ first: a narrow tile clips the end of its options, never ✕
        for widget in (self.close_button, self.settings):
            widget.pack(side="left", padx=(4, 0)) if editing else widget.pack_forget()
        if editing:
            self.grip.place(relx=1.0, rely=1.0, anchor="se")
            self.grip.lift()
        else:
            self.grip.place_forget()

    def on_store_change(self, old: str | None, new: str | None) -> None:
        """A derived signal was added, edited, renamed (old -> new) or deleted
        (new is None); formulas using it may now draw or not"""
        if old is not None and old != new:
            if new is None:
                self.items = [item for item in self.items if item != DerivedLine(old)]
                self.x = None if self.x == DerivedLine(old) else self.x
            else:
                self.items = [DerivedLine(new) if item == DerivedLine(old) else item for item in self.items]
                self.x = DerivedLine(new) if self.x == DerivedLine(old) else self.x
        self.rebuild()

    def add(self, item: GraphLine) -> None:
        raise NotImplementedError

    def rebuild(self) -> None:
        raise NotImplementedError

    def draw(self, start: int, end: int, newest: int) -> None:
        raise NotImplementedError


class Graph(TileView):
    """A graph tile: lines over time (Temps), or against another input (X–Y)"""

    def __init__(
        self,
        parent: tk.Widget,
        tile: Tile,
        on_click: Callable[[], None],
        on_change: Callable[[], None],
        store: DerivedStore,
        on_save: Callable[["Graph", str], None],
    ) -> None:
        super().__init__(parent, tile, on_click, store)
        self.on_change = on_change  # redraws the values after the lines change
        self.on_save = on_save  # saves a typed formula as a derived signal
        self.tags = ttk.Frame(self.box)
        self.tags.pack(fill="x")
        # Tiny requested size: the graph fills its cells, never asks for more.
        # No layout engine: it nearly doubles the time of every redraw, so the
        # margins are fixed in pixels instead.
        self.figure = Figure(figsize=(1, 1))
        self.axes = self.figure.add_subplot()
        self.canvas = FigureCanvasTkAgg(self.figure, master=self.box)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.canvas.mpl_connect("resize_event", lambda _: self.fit_margins())
        self.cursor = GraphCursor(self.canvas, self.axes)
        self.artists: list = []  # the matplotlib line of each item
        self.entries: list[Entry] = []  # each item as the cursor's box shows it
        self.x_entry: tuple[str, Callable[[float], str]] | None = None  # the same for an X–Y graph's X
        self.resolved: dict[GraphLine, Formula | FormulaError] = {}  # for formula lines, and every X–Y line
        self.resolved_x: Formula | None = None
        self.drawn: tuple[int, int, int] | None = None  # (start, end, newest) last drawn
        self.canvas.get_tk_widget().bind("<Button-1>", lambda _: on_click(), add="+")
        self.rebuild()

    def add(self, item: GraphLine) -> None:
        if self.kind == "X–Y" and self.x is None:
            self.x = item  # the first input of an X–Y graph is its X
        elif item not in self.items:
            self.items.append(item)
        else:
            return
        self.rebuild()
        self.on_change()

    def remove(self, item: GraphLine) -> None:
        self.items.remove(item)
        self.rebuild()
        self.on_change()

    def remove_x(self) -> None:
        self.x = None
        self.rebuild()
        self.on_change()

    def replace(self, old: GraphLine, new: GraphLine) -> None:
        if self.x == old:
            self.x = new
        elif old in self.items:
            if new in self.items:
                self.items.remove(old)
            else:
                self.items[self.items.index(old)] = new
        else:
            return
        self.rebuild()
        self.on_change()

    def fit_margins(self) -> None:
        # Margins in screen points, so they hold at any display scaling
        width, height = self.figure.get_size_inches() * 72
        # Left: tick values and the y label; top: legend and x label; bottom: tick values
        if width > 80 and height > 50:
            self.figure.subplots_adjust(left=40 / width, right=1 - 10 / width, top=1 - 14 / height, bottom=14 / height)

    def rebuild(self) -> None:
        """Lines, tags and axes for the current items; values come in draw()"""
        schema = unwrap(get_schema())
        xy = self.kind == "X–Y"
        self.drawn = None
        for tag in self.tags.winfo_children():
            tag.destroy()
        self.axes.clear()
        self.axes.grid(True, alpha=0.3)
        self.axes.tick_params(labelsize=7, length=2, pad=2)
        theme_axes(self.figure, self.axes)
        # The x label goes top right, beside the legend, so the bottom keeps only
        # the tick values; ×10ⁿ goes above the y tick values, clear of the legend
        self.axes.xaxis.set_label_coords(1.0, 1.0)
        self.axes.xaxis.label.set(ha="right", va="bottom", fontsize=7)
        self.axes.yaxis.label.set_fontsize(7)
        self.axes.yaxis.get_offset_text().set(fontsize=7, ha="right")
        self.axes.set_xlabel("Temps (s)", loc="right")
        self.artists = []
        self.entries = []
        self.x_entry = None
        self.cursor.show([], None)
        self.resolved = {}
        self.resolved_x = None

        def signal_of(item: GraphLine, error: str | None) -> Signal | None:
            return schema.Messages[item.message].Signals[item.signal] if isinstance(item, RawLine) and error is None else None

        if xy and self.x is not None:
            label, unit, formula, error = describe(self.x, self.store, schema)
            self.resolved_x = formula
            self.x_entry = short(label), value_text(signal_of(self.x, error), unit)
            self.axes.set_xlabel(f"{label} [{unit}]" if unit else label, loc="right")
            self.add_tag(self.x, f"⚠ X: {label}" if error else f"X: {label}", error, self.remove_x)
        if not self.items:
            hint = ("Doble clic en un senyal per la X,\ni en un altre per la Y" if xy and self.x is None
                    else "Doble clic en un senyal,\no una fórmula a ƒx")
            self.axes.text(0.5, 0.5, hint, ha="center", va="center", color="gray", fontsize=8, transform=self.axes.transAxes)
            self.canvas.draw_idle()
            return

        units: list[str] = []
        dots = bool(self.options.get("dots"))
        for item in self.items:
            label, unit, formula, error = describe(item, self.store, schema)
            discrete = False
            if error is not None:
                self.resolved[item] = FormulaError(error)
            elif isinstance(item, RawLine):
                discrete = schema.Messages[item.message].Signals[item.signal].discrete
                if xy:
                    self.resolved[item] = formula
            else:
                self.resolved[item] = formula
                discrete = is_discrete(formula, schema)
            tag, text = short(label), value_text(signal_of(item, error), unit)
            if unit:
                label = f"{label} [{unit}]"
                if unit not in units:
                    units.append(unit)
            if xy:
                (line,) = self.axes.plot([], [], label=label, linestyle="none" if dots else "-",
                                         marker="o" if dots else None, markersize=3, linewidth=1)
            else:
                (line,) = self.axes.plot([], [], linewidth=1, label=label,
                                         drawstyle="steps-post" if discrete else "default")
            self.artists.append(line)
            self.entries.append(Entry(tag, text, line))
            self.add_tag(item, f"⚠ {tag}" if error else tag, error, lambda item=item: self.remove(item))
        self.axes.set_ylabel(", ".join(units))
        # Large values (a power in W) show as ×10ⁿ, as their full digits don't
        # fit the fixed margin
        self.axes.ticklabel_format(axis="y", style="sci", scilimits=(-3, 4), useOffset=False)
        # One row above the plot, so it never hides a line
        self.axes.legend(loc="lower left", bbox_to_anchor=(0, 1), ncol=len(self.items), fontsize=7, frameon=False, labelcolor=ink()["fg"],
                         borderaxespad=0.1, borderpad=0, handlelength=1.2, handletextpad=0.4, columnspacing=0.8)
        if not xy and len(self.items) == 1 and isinstance(self.items[0], RawLine) and self.items[0] not in self.resolved:
            # A single labelled signal shows its labels (e.g. the phase I/P/T/R)
            signal = schema.Messages[self.items[0].message].Signals[self.items[0].signal]
            if labels := signal.choice_labels():
                self.axes.set_yticks(list(labels), list(labels.values()))
        self.canvas.draw_idle()

    def add_tag(self, item: GraphLine, text: str, error: str | None, remove: Callable[[], None]) -> None:
        """The item's button, which removes it; a typed formula also gets 💾"""
        tag = ttk.Frame(self.tags)
        tag.pack(side="left", padx=2)
        if isinstance(item, FormulaLine):
            ttk.Button(tag, text="💾", bootstyle="secondary-outline", padding=(2, 0), cursor="hand2",
                       command=lambda: self.on_save(self, item.text)).pack(side="left")
        button = ttk.Button(tag, text=f"{text} ✕", bootstyle="danger-outline" if error else "secondary-outline",
                            padding=(4, 0), cursor="hand2", command=remove)
        button.pack(side="left")
        if error or (isinstance(item, FormulaLine) and not text.endswith(item.text)):
            ttk.ToolTip(button, text=error or item.text)

    def draw(self, start: int, end: int, newest: int) -> None:
        """Values from `start` to `end` (ms); `newest` is the newest frame stored,
        so nothing is redrawn while neither the window nor the data changed"""
        if not self.items or self.drawn == (start, end, newest):
            return
        self.drawn = (start, end, newest)
        schema = unwrap(get_schema())
        x_times = x_values = None
        if self.kind == "X–Y" and self.resolved_x is not None:
            try:
                x_times, x_values = read_window(self.resolved_x, schema, start, end)
            except Exception as e:
                print(f"Error: {self.resolved_x.text}: {e}")
        for item, line, entry in zip(self.items, self.artists, self.entries):
            formula = self.resolved.get(item)
            try:
                if self.kind == "X–Y":
                    if x_times is None or not len(x_times) or not isinstance(formula, Formula):
                        line.set_data([], [])
                        continue
                    # Each Y sample takes X's last value, held until it expires
                    times, values = read_window(formula, schema, start, end)
                    index = np.searchsorted(x_times, times, side="right") - 1
                    line.set_data(np.where(index >= 0, x_values[np.maximum(index, 0)], np.nan), values)
                    entry.times = times / 1000
                elif isinstance(item, RawLine) and formula is None:  # received as is, read directly
                    samples = get_samples_between(item.message, item.signal, start, end)
                    line.set_data([t / 1000 for t, _ in samples], [v for _, v in samples])
                elif isinstance(formula, Formula):
                    times, values = read_window(formula, schema, start, end)
                    line.set_data(times / 1000, values)
                else:
                    line.set_data([], [])  # a formula that doesn't resolve draws nothing
            except Exception as e:
                # One line never stops the others from drawing
                print(f"Error: {item}: {e}")
                line.set_data([], [])
        if self.kind == "X–Y":
            self.axes.relim()
            self.axes.autoscale_view()
        else:
            self.axes.set_xlim(start / 1000, end / 1000)
            # The y axis fits the values shown
            self.axes.relim()
            self.axes.autoscale_view(scalex=False)
        self.cursor.show(self.entries, None if self.kind == "X–Y" else end / 1000, self.x_entry)
        # Drawn now rather than when idle, so the caller can time it
        self.canvas.draw()


class ValueTile(TileView):
    """A tile showing one input's value: a round gauge (Rellotge), a steering
    wheel (Volant), a bar (Barra) or a big number (Número), drawn on a canvas"""

    def __init__(self, parent: tk.Widget, tile: Tile, on_click: Callable[[], None],
                 on_change: Callable[[], None], store: DerivedStore) -> None:
        super().__init__(parent, tile, on_click, store)
        self.on_change = on_change
        # Tiny requested size: it fills its cells, never asks for more
        self.canvas = tk.Canvas(self.box, width=40, height=40, highlightthickness=0, background=ttk.Style().colors.bg)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", lambda _: on_click(), add="+")
        self.canvas.bind("<Configure>", lambda _: self.paint(force=True))
        self.label, self.unit, self.formula, self.error = "", "", None, None
        self.signal: Signal | None = None  # for a received signal: its labels, range and limits
        self.value: float | None = None
        self.shown: tuple | None = None  # what was painted last, to skip repainting the same
        self.rebuild()

    def add(self, item: GraphLine) -> None:
        self.items = [item]  # one input: a new one replaces it
        self.rebuild()
        self.on_change()

    def rebuild(self) -> None:
        schema = unwrap(get_schema())
        self.signal = None
        if self.items:
            self.label, self.unit, self.formula, self.error = describe(self.items[0], self.store, schema)
            item = self.items[0]
            if isinstance(item, RawLine) and self.error is None:
                self.signal = schema.Messages[item.message].Signals[item.signal]
        else:
            self.label, self.unit, self.formula, self.error = "", "", None, None
        self.value = None
        self.paint(force=True)

    def bounds(self) -> tuple[float, float]:
        """min and max of the scale: as set in ⚙, else the Minimum and Maximum
        the DBC gives the signal, else 0 to 100 (not the full raw range: 0 to
        65535 would leave every needle at the start)"""
        low, high = (self.signal.Minimum, self.signal.Maximum) if self.signal is not None else (None, None)
        low = self.options.get("min", low if low is not None else 0)
        high = self.options.get("max", high if high is not None else 100)
        return (float(low), float(high)) if high > low else (float(low), float(low) + 1)

    def text(self) -> str:
        if self.value is None:
            return "—"
        if self.signal is not None:
            text = format_value(self.signal, self.value)
        else:
            text = f"{self.value:.1f}"
        return f"{text} {self.unit}".strip()

    def draw(self, start: int, end: int, newest: int) -> None:
        value = None
        if self.formula is not None:
            try:
                value = last_value(self.formula, unwrap(get_schema()), end)
            except Exception as e:
                print(f"Error: {self.label}: {e}")
        self.value = value
        self.paint()

    def paint(self, force: bool = False) -> None:
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        # A gauge's zones, which change with the phase and when the rules are edited
        self.limits = (limits_in(self.signal, get_phase(view_time) or Phase.I)
                       if self.signal is not None and self.kind == "Rellotge" else None)
        state = (self.kind, self.value, self.label, self.error, w, h, tuple(sorted(self.options.items())), self.limits)
        if (state == self.shown and not force) or w < 20 or h < 20:
            return
        self.shown = state
        c.delete("all")
        self.ink = ink()  # read when painting, so a change of theme shows at once
        c.configure(background=self.ink["bg"])
        if not self.items:
            c.create_text(w / 2, h / 2, text="Fes doble clic en un senyal", fill="gray", width=w - 10, justify="center")
            return
        name = f"⚠ {self.label}" if self.error else self.label
        c.create_text(6, 4, text=name, anchor="nw", fill="#C0392B" if self.error else self.ink["fg"], font=("TkDefaultFont", 9))
        getattr(self, f"paint_{TILE_PAINTERS[self.kind]}")(c, w, h)

    def fraction(self) -> float:
        low, high = self.bounds()
        return min(max(((self.value or low) - low) / (high - low), 0.0), 1.0)

    def paint_gauge(self, c: tk.Canvas, w: int, h: int) -> None:
        low, high = self.bounds()
        # Room above for the name, below for the min and max under the dial's ends
        r = max(min(w / 2 - 14, (h - 44) / 1.75), 10)
        cx, cy = w / 2, 22 + r
        box = (cx - r, cy - r, cx + r, cy + r)
        c.create_arc(*box, start=-45, extent=270, style="arc", width=10, outline=self.ink["faint"])
        # Warning and critical zones from the signal's limits in the shown phase
        for a, b, state in stretches(self.limits, low, high) if self.limits is not None else []:
            if a == b or state in (None, "ok"):
                continue
            fa, fb = ((v - low) / (high - low) for v in (a, b))
            c.create_arc(*box, start=225 - 270 * fb, extent=270 * (fb - fa), style="arc", width=10, outline=STATE_COLOURS[STATES[state]])
        for i in range(6):
            angle = math.radians(225 - 270 * i / 5)
            c.create_line(cx + (r - 14) * math.cos(angle), cy - (r - 14) * math.sin(angle),
                          cx + (r - 6) * math.cos(angle), cy - (r - 6) * math.sin(angle), fill=self.ink["muted"])
        for value, angle in ((low, 225), (high, -45)):
            a = math.radians(angle)
            c.create_text(cx + r * math.cos(a), cy - r * math.sin(a) + 8, text=f"{value:g}", anchor="n", fill=self.ink["muted"], font=("TkDefaultFont", 8))
        if self.value is not None:
            angle = math.radians(225 - 270 * self.fraction())
            c.create_line(cx, cy, cx + (r - 10) * math.cos(angle), cy - (r - 10) * math.sin(angle), width=3, fill="#C0392B", capstyle="round")
        c.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill=self.ink["strong"], outline="")
        # In the dial's open bottom, clear of the needle
        c.create_text(cx, cy + r * 0.75, text=self.text(), font=("TkDefaultFont", max(9, int(r / 6)), "bold"), fill=self.ink["fg"])

    def paint_wheel(self, c: tk.Canvas, w: int, h: int) -> None:
        reach = float(self.options.get("range", 180))
        angle = min(max(self.value or 0.0, -reach), reach)
        r = max(min(w, h - 40) / 2 - 8, 10)
        cx, cy = w / 2, (h - 20) / 2 + 12
        c.create_oval(cx - r, cy - r, cx + r, cy + r, width=max(4, r / 8), outline=self.ink["strong"])
        # Spokes to the left, right and bottom, and a mark on top, turned clockwise
        for spoke in (0, 180, 270):
            a = math.radians(spoke - angle)
            c.create_line(cx, cy, cx + r * math.cos(a), cy - r * math.sin(a), width=max(3, r / 10), fill=self.ink["strong"])
        a = math.radians(90 - angle)
        c.create_line(cx + (r - r / 6) * math.cos(a), cy - (r - r / 6) * math.sin(a),
                      cx + (r + r / 10) * math.cos(a), cy - (r + r / 10) * math.sin(a), width=max(4, r / 7), fill="#C0392B")
        c.create_oval(cx - r / 4, cy - r / 4, cx + r / 4, cy + r / 4, fill=self.ink["muted"], outline="")
        c.create_text(cx, h - 4, text=self.text() if self.value is None else f"{self.value:.0f}°", anchor="s", font=("TkDefaultFont", 11, "bold"), fill=self.ink["fg"])

    def paint_bar(self, c: tk.Canvas, w: int, h: int) -> None:
        low, high = self.bounds()
        fill = STATE_COLOURS[State.OK]
        if self.options.get("vertical"):
            x0, x1, y0, y1 = w / 2 - min(w / 4, 30), w / 2 + min(w / 4, 30), 24, h - 28
            c.create_rectangle(x0, y0, x1, y1, outline=self.ink["muted"])
            if self.value is not None:
                c.create_rectangle(x0, y1 - (y1 - y0) * self.fraction(), x1, y1, fill=fill, outline="")
            c.create_text(w / 2, h - 4, text=self.text(), anchor="s", font=("TkDefaultFont", 11, "bold"), fill=self.ink["fg"])
        else:
            x0, x1, y0, y1 = 10, w - 10, h / 2 - min(h / 6, 18), h / 2 + min(h / 6, 18)
            c.create_rectangle(x0, y0, x1, y1, outline=self.ink["muted"])
            if self.value is not None:
                c.create_rectangle(x0, y0, x0 + (x1 - x0) * self.fraction(), y1, fill=fill, outline="")
            c.create_text(w / 2, y1 + 6, text=self.text(), anchor="n", font=("TkDefaultFont", 11, "bold"), fill=self.ink["fg"])
            c.create_text(x0, y0 - 2, text=f"{low:g}", anchor="sw", fill=self.ink["muted"], font=("TkDefaultFont", 8))
            c.create_text(x1, y0 - 2, text=f"{high:g}", anchor="se", fill=self.ink["muted"], font=("TkDefaultFont", 8))

    def paint_number(self, c: tk.Canvas, w: int, h: int) -> None:
        size = max(10, int(min(h * 0.3, w / max(len(self.text()), 1) * 1.1)))
        c.create_text(w / 2, h / 2 + 6, text=self.text(), font=("TkDefaultFont", size, "bold"), fill=self.ink["fg"])


TILE_PAINTERS = {"Rellotge": "gauge", "Volant": "wheel", "Barra": "bar", "Número": "number"}


PLAYBACK_SPEEDS = ("0.5×", "1×", "2×", "5×", "10×")
PHASE_COLOURS = {Phase.I: "#D9D9D9", Phase.P: "#FFE08A", Phase.T: "#FFB38A", Phase.R: "#A8E6A1"}
UNKNOWN_PHASE_COLOUR = "#FFFFFF"
TIMELINE_HEIGHT = 34
TIMELINE_PAD = 8  # px left and right of the box, so the cursor shows at both ends


def parse_time(text: str) -> int | None:
    """ms from "mm:ss.s" or plain seconds, None if it's neither"""
    try:
        minutes, _, seconds = text.strip().rpartition(":")
        ms = round((int(minutes or 0) * 60 + float(seconds)) * 1000)
    except ValueError:
        return None
    return ms if ms >= 0 else None


def build_timeline(parent_frame) -> None:
    """Datalogger timeline: every page shows the moment it's set to. Greyed out
    without a file."""
    bar = ttk.Frame(parent_frame)
    bar.pack(fill="x")
    start_button = ttk.Button(bar, text="⏮", width=3, cursor="hand2", command=lambda: playback.seek(source.start))
    start_button.pack(side="left")
    play_button = ttk.Button(bar, text="▶", width=3, cursor="hand2", command=lambda: playback.play(not playback.playing))
    play_button.pack(side="left", padx=5)
    speed = ttk.Combobox(bar, values=PLAYBACK_SPEEDS, state="readonly", width=5)
    speed.set("1×")
    speed.pack(side="left")
    speed.bind("<<ComboboxSelected>>", lambda _: playback.set_speed(speed.get()))

    # Right: the editable current time and the total
    total = ttk.Label(bar, text="/ --:--.-", width=9)
    total.pack(side="right")
    entry = ttk.Entry(bar, width=8, justify="right")
    entry.pack(side="right", padx=(10, 4))

    box = tk.Canvas(bar, height=TIMELINE_HEIGHT, highlightthickness=0, cursor="hand2")
    box.pack(side="left", fill="x", expand=True, padx=10)

    def x_of(t: int) -> float:
        width = box.winfo_width() - 2 * TIMELINE_PAD
        return TIMELINE_PAD + (t - source.start) / max(source.end - source.start, 1) * width

    def time_at(x: float) -> int:
        width = max(box.winfo_width() - 2 * TIMELINE_PAD, 1)
        return round(source.start + (x - TIMELINE_PAD) / width * (source.end - source.start))

    def draw(*_: object) -> None:
        """Phases, minute and 10 s lines, restarts and the box; the cursor is
        moved by show()"""
        box.delete("all")
        c = ink()
        box.configure(background=c["bg"])
        height = TIMELINE_HEIGHT
        active = source.kind == "Datalogger"
        if active:
            changes = playback.phases
            for i, (t, phase) in enumerate(changes):
                end = changes[i + 1][0] if i + 1 < len(changes) else source.end
                box.create_rectangle(x_of(t), 0, x_of(end), height,
                                     fill=PHASE_COLOURS.get(phase, UNKNOWN_PHASE_COLOUR), width=0)
            # Lines every 10 s from the start of the recording, darker each minute
            for ms in range(0, source.end - source.start + 1, 10_000):
                x = x_of(source.start + ms)
                if ms % 60_000:
                    box.create_line(x, height * 0.55, x, height, fill="#9A9A9A")
                else:
                    box.create_line(x, 0, x, height, fill=c["strong"])
                    if ms:
                        # On the phase colours, which stay light in both themes
                        box.create_text(x + 3, 2, text=f"{ms // 60_000}:00", anchor="nw", font=("TkDefaultFont", 7), fill="black")
            for restart in source.restarts:
                box.create_line(x_of(restart), 0, x_of(restart), height, fill="red", width=2, dash=(3, 2))
            for mark in source.marks.items if source.marks is not None else ():
                x = x_of(source.start + mark.ms)
                box.create_line(x, 0, x, height, fill=MARK_COLOUR, width=2)
                box.create_polygon(x, 0, x + px(11), px(5), x, px(10), fill=MARK_COLOUR)
        box.create_rectangle(TIMELINE_PAD, 0, box.winfo_width() - TIMELINE_PAD, height - 1,
                             outline=c["muted"] if active else c["faint"])
        box.create_line(0, 0, 0, height, fill=c["primary"], width=3, tags="cursor", state="hidden")
        show()

    def show() -> None:
        """Puts the cursor, the time and the buttons where playback is"""
        active = source.kind == "Datalogger" and view_time is not None
        for widget in (start_button, play_button, entry):
            set_look(widget, state="normal" if active else "disabled")
        set_look(speed, state="readonly" if active else "disabled")
        set_look(play_button, text="⏸" if playback.playing else "▶")
        if speed.get() != playback.speed_text:
            speed.set(playback.speed_text)
        if not active:
            box.itemconfigure("cursor", state="hidden")
            set_look(total, text="/ --:--.-")
            entry.delete(0, "end")
            return
        x = x_of(view_time)
        box.coords("cursor", x, 0, x, TIMELINE_HEIGHT)
        box.itemconfigure("cursor", state="normal")
        set_look(total, text=f"/ {format_time(source.end - source.start)}")
        # Not while the user is typing a time in it (Tk's own focus query, as for the search box)
        if entry.tk.call("focus") != str(entry):
            entry.delete(0, "end")
            entry.insert(0, format_time(view_time - source.start))

    def typed(_: tk.Event) -> None:
        ms = parse_time(entry.get())
        if ms is None or source.kind != "Datalogger":
            entry.configure(bootstyle="danger")
            return
        entry.configure(bootstyle="default")
        box.focus_set()  # leaves the entry, so it shows the time set
        playback.seek(source.start + ms)

    def pressed(event: tk.Event) -> None:
        if source.kind != "Datalogger":
            return
        # On a marker's flag, exactly to it
        for mark in source.marks.items if source.marks is not None and event.type == tk.EventType.ButtonPress else ():
            if -px(3) <= event.x - x_of(source.start + mark.ms) <= px(11) and event.y <= px(11):
                playback.seek(source.start + mark.ms)
                return
        playback.seek(time_at(event.x))

    entry.bind("<Return>", typed)
    entry.bind("<KP_Enter>", typed)
    entry.bind("<Escape>", lambda _: (box.focus_set(), show()))
    box.bind("<ButtonPress-1>", pressed)
    box.bind("<B1-Motion>", pressed)
    box.bind("<Configure>", draw)
    playback.views.append((draw, show))
    theme_listeners.append(draw)


class Playback:
    """Datalogger playback, shared by every timeline"""

    def __init__(self) -> None:
        self.playing = False
        self.speed_text = "1×"
        self.last_tick = 0.0  # monotonic time of the last step forward
        self.phases: list[tuple[int, Phase | None]] = []  # the recording's phase changes
        self.views: list[tuple[Callable[[], None], Callable[[], None]]] = []  # (redraw all, show time)

    def show(self) -> None:
        for _, show in self.views:
            show()

    def seek(self, ms: int) -> None:
        global view_time
        if source.kind != "Datalogger":
            return
        view_time = min(max(ms, source.start), source.end)
        self.show()

    def play(self, on: bool) -> None:
        if on and view_time is not None and view_time >= source.end:
            self.seek(source.start)  # playing again from the end starts over
        self.playing = on and source.kind == "Datalogger"
        self.last_tick = time.monotonic()
        self.show()

    def set_speed(self, text: str) -> None:
        self.speed_text = text
        self.show()

    def advance(self) -> None:
        """Moves the time on while playing; run by the app's timer"""
        if not self.playing or view_time is None:
            return
        now = time.monotonic()
        step = int((now - self.last_tick) * 1000 * float(self.speed_text.rstrip("×")))
        self.last_tick = now
        self.seek(view_time + step)
        if view_time >= source.end:
            self.play(False)  # stops at the end

    def redraw(self) -> None:
        for draw, _ in self.views:
            draw()

    def changed(self) -> None:
        """A new source: stop, and redraw the timelines for it"""
        self.playing = False
        self.phases = get_phase_changes() if source.kind == "Datalogger" else []
        self.redraw()


DERIVED_NODE = "derivats"  # tree iid of the Derivats node
DERIVED_PREFIX = "derived:"  # tree iid prefix of each derived signal


def open_derived_dialog(
    parent: tk.Misc, store: DerivedStore, existing: Derived | None = None, formula: str = ""
) -> str | None:
    """Dialog to make a derived signal, or edit `existing`. Returns the name
    saved, None if cancelled."""
    dialog = ttk.Toplevel(title="Senyal derivat", transient=parent.winfo_toplevel(), resizable=(False, False))
    frame = ttk.Frame(dialog, padding=12)
    frame.pack(fill="both", expand=True)
    entries = []
    for row, (label, value, width) in enumerate([
        ("Nom", existing.name if existing else "", 20),
        ("Fórmula", existing.formula if existing else formula, 45),
        ("Unitat", existing.unit if existing else "", 10),
    ]):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        entry = ttk.Entry(frame, width=width)
        entry.insert(0, value)
        entry.grid(row=row, column=1, sticky="w", pady=3)
        entries.append(entry)
    name_entry, formula_entry, unit_entry = entries
    error = ttk.Label(frame, bootstyle="danger", wraplength=420, justify="left")
    error.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
    if existing is not None:
        error["text"] = store.error(existing.name) or ""

    saved: list[str] = []

    def save(*_: object) -> None:
        item = Derived(name_entry.get().strip(), formula_entry.get().strip(), unit_entry.get().strip())
        try:
            warning = store.save(item, existing.name if existing else None)
        except (FormulaError, OSError) as err:
            error["text"] = str(err)
            return
        saved.append(item.name)
        dialog.destroy()
        if warning:
            messagebox.showwarning("Senyals derivats", warning, parent=parent)

    buttons = ttk.Frame(frame)
    buttons.grid(row=4, column=0, columnspan=2, sticky="e", pady=(10, 0))
    ttk.Button(buttons, text="Cancel·la", bootstyle="secondary", command=dialog.destroy).pack(side="right")
    ttk.Button(buttons, text="Desa", command=save).pack(side="right", padx=(0, 6))
    dialog.bind("<Return>", save)
    dialog.bind("<KP_Enter>", save)
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    name_entry.focus_set()
    dialog.wait_visibility()  # a grab on a window not shown yet fails on Linux
    dialog.grab_set()
    dialog.wait_window()
    return saved[0] if saved else None


SUGGESTIONS = 8  # rows of the list of names under the formula box
FORMULA_OPERATORS = (("+", " + "), ("−", " - "), ("×", " * "), ("÷", " / "), ("^", "^"), ("(", "("), (")", ")"))


def word_before(text: str, cursor: int) -> str:
    """The name being typed just before the cursor, "" if none"""
    match = re.search(r"[A-Za-z_][A-Za-z0-9_]*$", text[:cursor])
    return match.group() if match else ""


def attach_suggestions(entry: ttk.Entry, names: Callable[[], list[str]]) -> Callable[[], bool]:
    """While a name is typed in `entry`, lists the `names` containing it (as the
    signal tree's search does); ↑↓ and Enter or a click puts one in. Returns a
    function that picks the selected one, False when the list isn't showing."""
    popup = tk.Toplevel(entry)
    popup.withdraw()
    popup.overrideredirect(True)
    listbox = tk.Listbox(popup, height=SUGGESTIONS, activestyle="none", exportselection=False)
    listbox.pack(fill="both", expand=True)

    def hide() -> None:
        popup.withdraw()

    def update(event: tk.Event) -> None:
        if event.keysym in ("Up", "Down", "Return", "KP_Enter", "Escape"):
            return
        word = word_before(entry.get(), entry.index("insert")).lower()
        found = [n for n in names() if word in n.lower()][:50] if word else []
        if not found:
            hide()
            return
        listbox.delete(0, "end")
        listbox.insert("end", *found)
        listbox.selection_set(0)
        listbox.configure(height=min(len(found), SUGGESTIONS))
        popup.geometry(f"{max(entry.winfo_width(), 200)}x{listbox.winfo_reqheight()}"
                       f"+{entry.winfo_rootx()}+{entry.winfo_rooty() + entry.winfo_height()}")
        popup.deiconify()
        popup.lift()

    def move(step: int) -> str | None:
        if not popup.winfo_viewable():
            return None
        index = min(max((listbox.curselection() or (0,))[0] + step, 0), listbox.size() - 1)
        listbox.selection_clear(0, "end")
        listbox.selection_set(index)
        listbox.see(index)
        return "break"

    def pick() -> bool:
        if not popup.winfo_viewable() or not listbox.curselection():
            return False
        name = listbox.get(listbox.curselection()[0])
        cursor = entry.index("insert")
        start = cursor - len(word_before(entry.get(), cursor))
        entry.delete(start, cursor)
        entry.insert(start, name)
        hide()
        entry.focus_set()
        return True

    entry.bind("<KeyRelease>", update, add="+")
    entry.bind("<Down>", lambda _: move(1))
    entry.bind("<Up>", lambda _: move(-1))
    entry.bind("<Escape>", lambda _: hide())
    # Later, so a click on the list still lands before it's hidden
    entry.bind("<FocusOut>", lambda _: entry.after(200, hide), add="+")
    listbox.bind("<ButtonRelease-1>", lambda _: pick())
    return pick


EMPTY_CELL_COLOUR = "#B8B8B8"  # dashed border of empty cells while editing
TILE_GAP = 3  # px between tiles
# Checks run before the app closes; one returning False keeps it open
closing_checks: list[Callable[[], bool]] = []


def search_entry(parent: tk.Misc) -> tk.StringVar:
    """The box to search for a signal, packed at the top of `parent`"""
    search = tk.StringVar()
    searching = ttk.Frame(parent)
    searching.pack(fill="x", pady=(0, 5))
    ttk.Label(searching, text="🔍").pack(side="left", padx=(0, 4))
    search_box = ttk.Entry(searching, textvariable=search)
    search_box.pack(side="left", fill="x", expand=True)
    # What the box is for, in grey while it's empty and not being typed in
    search_hint = ttk.Label(search_box, text="Cerca un senyal…", foreground="#9A9A9A", cursor="xterm")
    search_hint.bind("<Button-1>", lambda _: search_box.focus_set())

    def show_search_hint(*_: object) -> None:
        # Tk's own focus query: focus_get() fails while a dropdown list is open
        if search.get() or search_box.tk.call("focus") == str(search_box):
            search_hint.place_forget()
        else:
            search_hint.place(x=6, rely=0.5, anchor="w")

    for sequence in ("<FocusIn>", "<FocusOut>"):
        search_box.bind(sequence, show_search_hint, add="+")
    search.trace_add("write", show_search_hint)
    show_search_hint()
    return search


def build_grafics(parent_frame, signals: dict[str, dict[str, list[str]]]) -> Callable[[], None]:
    """Dashboard: graphs and gauges on a 5×5 grid, of the signals chosen in the
    tree on the left; each user saves their own. Returns the function that
    redraws them."""
    schema = unwrap(get_schema())
    signal_messages = {name: message for messages in signals.values() for message, names in messages.items() for name in names}

    # Left column, each control under what it acts on: the dashboard (list,
    # saving, editing), the graphs' window, the signals (search and tree), and
    # the formula under them; the tiles take all the rest, up to the tabs
    left = ttk.Frame(parent_frame)
    left.pack(side="left", fill="y", padx=5, pady=5)
    board = ttk.Labelframe(left, text="Tauler", padding=6)
    board.pack(fill="x")
    top = ttk.Frame(left)
    top.pack(fill="x", pady=6)
    # Tiles are placed by fractions of the area, so what they ask for never
    # changes the size of the cells
    area = ttk.Frame(parent_frame)
    area.pack(side="left", fill="both", expand=True, padx=(0, 5), pady=5)

    views: list[TileView] = []
    active: list[TileView | None] = [None]  # the tile signals are added to
    editing = [False]
    empty_cells: list[tk.Canvas] = []
    outline = [tk.Frame(area, width=3, height=3) for _ in range(4)]  # where a dragged tile would land
    drag: dict = {}

    store = DerivedStore(default_path(), schema)
    dashboards = DashboardStore(dashboards_path())
    warnings = [w for w in (store.load(), dashboards.load()) if w]
    if warnings:
        parent_frame.after_idle(lambda: messagebox.showwarning("Fitxers de l'usuari", "\n\n".join(warnings)))
    current_name = [DEFAULT_NAME]
    saved: list[dict] = [{}]  # the open dashboard as last saved or opened, to spot changes

    def by_place() -> list[TileView]:
        return sorted(views, key=lambda v: (v.place.row, v.place.col))

    def activate(view: TileView | None) -> None:
        active[0] = view
        for v in views:
            v.box.configure(bootstyle="primary" if v is view else "default")
        formula_target["text"] = f"ƒx {view.number} · {view.kind}:" if view else "ƒx"

    def save_formula(graph: Graph, text: str) -> None:
        """💾 on a typed formula: saved, it becomes the derived signal on that graph"""
        name = open_derived_dialog(parent_frame, store, formula=text)
        if name is not None:
            graph.replace(FormulaLine(text), DerivedLine(name))

    def make_view(tile: Tile) -> TileView:
        def changed() -> None:
            if view.kind == "X–Y":
                fill_settings(view)  # its X may have been set or removed
            refresh(now=True)

        if tile.kind in GRAPH_KINDS:
            view: TileView = Graph(area, tile, lambda: activate(view), changed, store, save_formula)
        else:
            view = ValueTile(area, tile, lambda: activate(view), changed, store)
        # The whole tile drags it, not just its title; a click that stays in its
        # cell is still a click
        drawing = view.canvas.get_tk_widget() if isinstance(view, Graph) else view.canvas
        for widget in (view.title, view.header, view.box, drawing) + ((view.tags,) if isinstance(view, Graph) else ()):
            widget.bind("<ButtonPress-1>", lambda e: drag_start(e, "move", view), add="+")
            widget.bind("<B1-Motion>", drag_motion, add="+")
            widget.bind("<ButtonRelease-1>", drag_end, add="+")
        view.grip.bind("<ButtonPress-1>", lambda e: drag_start(e, "size", view))
        view.grip.bind("<B1-Motion>", drag_motion)
        view.grip.bind("<ButtonRelease-1>", drag_end)
        view.close_button.configure(command=lambda: remove_view(view))
        fill_settings(view)
        view.set_editing(editing[0])
        return view

    def layout() -> None:
        """Places the tiles on their cells; while editing, a dashed box on each empty cell"""
        for view in views:
            p = view.place
            view.box.place(relx=p.col / GRID, rely=p.row / GRID, relwidth=p.cols / GRID, relheight=p.rows / GRID,
                           x=TILE_GAP, y=TILE_GAP, width=-2 * TILE_GAP, height=-2 * TILE_GAP)
        for cell in empty_cells:
            cell.destroy()
        empty_cells.clear()
        if editing[0]:
            taken = {cell for view in views for cell in view.place.cells()}
            for row, col in sorted(Place(0, 0, GRID, GRID).cells() - taken):
                cell = tk.Canvas(area, highlightthickness=0, background=ttk.Style().colors.bg, cursor="crosshair", width=10, height=10)
                cell.place(relx=col / GRID, rely=row / GRID, relwidth=1 / GRID, relheight=1 / GRID,
                           x=TILE_GAP, y=TILE_GAP, width=-2 * TILE_GAP, height=-2 * TILE_GAP)
                cell.bind("<Configure>", lambda e: (e.widget.delete("all"), e.widget.create_rectangle(
                    1, 1, e.width - 2, e.height - 2, dash=(4, 4), outline=EMPTY_CELL_COLOUR),
                    e.widget.create_text(e.width / 2, e.height / 2, text="+", fill=EMPTY_CELL_COLOUR, font=("TkDefaultFont", 16))))
                cell.bind("<ButtonPress-1>", lambda e: drag_start(e, "new"))
                cell.bind("<B1-Motion>", drag_motion)
                cell.bind("<ButtonRelease-1>", drag_end)
                empty_cells.append(cell)
        for number, view in enumerate(by_place(), 1):
            view.set_number(number)
        activate(active[0] if active[0] in views else None)

    def cell_at(x_root: int, y_root: int) -> tuple[int, int]:
        """(row, col) of the cell under the pointer, the nearest one if outside"""
        row = int((y_root - area.winfo_rooty()) / max(area.winfo_height(), 1) * GRID)
        col = int((x_root - area.winfo_rootx()) / max(area.winfo_width(), 1) * GRID)
        return min(max(row, 0), GRID - 1), min(max(col, 0), GRID - 1)

    def drag_start(event: tk.Event, mode: str, view: TileView | None = None) -> None:
        # Moving works any time; making and resizing tiles only while editing
        if not editing[0] and mode != "move":
            return
        cell = cell_at(event.x_root, event.y_root)
        drag.update(mode=mode, view=view, start=cell, place=view.place if view else None, fits=True, swap=None)
        if view is not None:
            drag["grab"] = (cell[0] - view.place.row, cell[1] - view.place.col)
        else:
            drag_motion(event)  # a click alone makes a 1×1 tile

    def drag_motion(event: tk.Event) -> None:
        if not drag:
            return
        row, col = cell_at(event.x_root, event.y_root)
        view = drag["view"]
        others = [v for v in views if v is not view]
        swap = None
        if drag["mode"] == "new":
            place = span(drag["start"], (row, col))
        elif drag["mode"] == "move":
            place = moved(view.place, row - drag["grab"][0], col - drag["grab"][1])
            hit = [v for v in others if v.place.overlaps(place)]
            if len(hit) == 1:
                # Dropped on one tile: they swap, if that one fits where this was
                back = moved(hit[0].place, view.place.row, view.place.col)
                rest = [v.place for v in others if v is not hit[0]]
                if fits(place, rest) and fits(back, rest + [place]):
                    swap = (hit[0], back)
        else:
            place = resized(view.place, (row, col))
        if place == drag["place"] and drag["mode"] != "new" and "shown" not in drag:
            return  # not moved off its cell yet: a click, not a drag
        drag.update(place=place, swap=swap, shown=True,
                    fits=swap is not None or fits(place, [v.place for v in others]))
        r, c, h, w = place.row / GRID, place.col / GRID, place.rows / GRID, place.cols / GRID
        for line, spot in zip(outline, (dict(relx=c, rely=r, relwidth=w), dict(relx=c, rely=r + h, relwidth=w, y=-3),
                                        dict(relx=c, rely=r, relheight=h), dict(relx=c + w, rely=r, relheight=h, x=-3))):
            colours = ttk.Style().colors  # of the theme in use
            line.configure(background=colours.primary if drag["fits"] else colours.danger)
            line.place(**spot, width=3 if "relheight" in spot else None, height=3 if "relwidth" in spot else None)
            line.lift()

    def drag_end(event: tk.Event) -> None:
        if not drag:
            return
        drag_motion(event)
        for line in outline:
            line.place_forget()
        mode, view, place, ok, swap = drag["mode"], drag["view"], drag["place"], drag["fits"], drag["swap"]
        drag.clear()
        if not ok or (view is not None and place == view.place):
            return  # the tile goes back where it was, or never left
        if mode == "new":
            view = make_view(Tile("Temps", place))
            views.append(view)
            active[0] = view
        else:
            view.place = place
            if swap is not None:
                swap[0].place = swap[1]
        layout()
        refresh(now=True)

    def remove_view(view: TileView) -> None:
        views.remove(view)
        view.box.destroy()
        layout()

    def change_kind(view: TileView, kind: str) -> None:
        if kind == view.kind:
            return
        tile = view.model()
        # The inputs the new type can use: all of them on graphs, one on the rest
        inputs = tile.inputs if kind in GRAPH_KINDS else (tile.inputs or ([tile.x] if tile.x else []))[:1]
        new = make_view(Tile(kind, tile.place, list(inputs), tile.x if kind == "X–Y" else None, tile.options))
        views[views.index(view)] = new
        view.box.destroy()
        if active[0] is view:
            active[0] = new
        layout()
        refresh(now=True)

    def fill_settings(view: TileView) -> None:
        """The tile's type dropdown and its type's options, beside its title while
        editing. Each change applies at once: a choice when made, a typed value
        on Enter or when leaving the box."""
        frame = view.settings
        for widget in frame.winfo_children():
            widget.destroy()
        kind = ttk.Combobox(frame, values=KINDS, state="readonly", width=7, style="Tile.TCombobox")
        kind.set(view.kind)
        kind.pack(side="left")
        kind.bind("<<ComboboxSelected>>", lambda _: change_kind(view, kind.get()))
        warning = ttk.Label(frame, text="⚠", bootstyle="danger")  # shown while a typed value can't be used
        tip = ttk.ToolTip(warning, text="")

        def apply(change: Callable[[], bool]) -> None:
            """Runs `change`, which returns whether anything changed and raises
            ValueError for a value it can't use"""
            try:
                if not change():
                    warning.pack_forget()
                    return
            except ValueError as err:
                tip.text = str(err)
                warning.pack(side="left", padx=(4, 0))
                return
            warning.pack_forget()
            view.rebuild()
            refresh(now=True)

        def set_options(changes: dict) -> bool:
            new = {k: v for k, v in {**view.options, **changes}.items() if v is not None}
            if new == view.options:
                return False
            view.options = new
            return True

        def field(label: str, value: object, width: int, change: Callable[[], bool], hint: str = "") -> ttk.Entry:
            ttk.Label(frame, text=label).pack(side="left", padx=(4, 2))
            box = ttk.Entry(frame, width=width, style="Tile.TEntry")
            box.insert(0, f"{value:g}" if isinstance(value, (int, float)) else str(value or ""))
            box.pack(side="left")
            for sequence in ("<Return>", "<KP_Enter>", "<FocusOut>"):
                box.bind(sequence, lambda _: apply(change), add="+")
            if hint:
                ttk.ToolTip(box, text=hint)
            return box

        def toggle(label: str, key: str) -> None:
            value = tk.BooleanVar(value=bool(view.options.get(key)))
            ttk.Checkbutton(frame, text=label, variable=value,
                            command=lambda: apply(lambda: set_options({key: value.get()}))).pack(side="left", padx=(4, 0))

        def number(box: ttk.Entry) -> float | None:
            text = box.get().strip().replace(",", ".")
            try:
                return float(text) if text else None
            except ValueError:
                raise ValueError(f"«{text}» no és un número") from None

        if view.kind in ("Rellotge", "Barra"):
            def bounds() -> bool:
                low, high = number(boxes[0]), number(boxes[1])
                if low is not None and high is not None and low >= high:
                    raise ValueError("El mínim ha de ser més petit que el màxim")
                return set_options({"min": low, "max": high})

            hint = "En blanc: el rang del senyal al DBC, o 0 a 100"
            boxes = [field("Mín", view.options.get("min"), 4, bounds, hint),
                     field("Màx", view.options.get("max"), 4, bounds, hint)]
        if view.kind == "Barra":
            toggle("Vertical", "vertical")
        if view.kind == "Volant":
            def reach() -> bool:
                value = number(turn) or 180
                if value <= 0:
                    raise ValueError("El gir ha de ser més gran que 0")
                return set_options({"range": value})

            turn = field("±", view.options.get("range", 180), 4, reach, "Gir màxim, en graus")
            ttk.Label(frame, text="°").pack(side="left")
        if view.kind == "X–Y":
            def set_x() -> bool:
                text = x.get().strip()
                line = line_for(text) if text else None
                if line is not None and (problem := check(line)):
                    raise ValueError(problem)
                if line == view.x:
                    return False
                view.x = line
                return True

            shown = {RawLine: lambda l: l.signal, DerivedLine: lambda l: l.name, FormulaLine: lambda l: l.text}
            x = field("X", shown[type(view.x)](view.x) if view.x else "", 12, set_x, "Senyal, derivat o fórmula de l'eix X")
            pick = attach_suggestions(x, lambda: list(dict.fromkeys([d.name for d in store.items()] + list(signal_messages))))
            for sequence in ("<Return>", "<KP_Enter>"):
                x.bind(sequence, lambda _: None if pick() else apply(set_x))  # Enter on the list only picks
            toggle("Punts", "dots")

    def line_for(text: str) -> GraphLine:
        """What a name typed for X is: a derived signal, a received signal, or a formula"""
        if store.get(text) is not None:
            return DerivedLine(text)
        if text in signal_messages:
            return RawLine(signal_messages[text], text)
        return FormulaLine(text)

    def check(line: GraphLine) -> str | None:
        return describe(line, store, schema)[3]

    def toggle_editing() -> None:
        editing[0] = not editing[0]
        edit_button.configure(text="✓ Fet" if editing[0] else "✎ Edita el tauler",
                              bootstyle="primary" if editing[0] else "primary-outline")
        for view in views:
            view.set_editing(editing[0])
        layout()

    # Dashboards
    def window_seconds() -> int:
        try:
            return min(600, max(1, int(window.get())))
        except ValueError:
            return DEFAULT_WINDOW

    def current() -> Dashboard:
        return Dashboard(current_name[0], window_seconds(), [view.model() for view in views])

    def show(dashboard: Dashboard) -> None:
        for view in views:
            view.box.destroy()
        views[:] = [make_view(tile) for tile in dashboard.tiles]
        current_name[0] = dashboard.name
        window.set(dashboard.window)
        active[0] = next(iter(by_place()), None)
        layout()
        saved[0] = to_json(current())
        chooser.configure(values=dashboards.names())
        chooser.set(dashboard.name)
        refresh(now=True)

    def write(dashboard: Dashboard) -> bool:
        try:
            warning = dashboards.save(dashboard)
        except OSError as err:
            messagebox.showerror("Desa el tauler", str(err), parent=parent_frame)
            return False
        if warning:
            messagebox.showwarning("Taulers", warning, parent=parent_frame)
        current_name[0] = dashboard.name
        saved[0] = to_json(dashboard)
        chooser.configure(values=dashboards.names())
        chooser.set(dashboard.name)
        return True

    def save_as() -> bool:
        name = simpledialog.askstring("Desa com", "Nom del tauler:", initialvalue=current_name[0], parent=parent_frame)
        name = (name or "").strip()
        if not name:
            return False
        if (name in dashboards.names() and name != current_name[0]
                and not messagebox.askyesno("Desa com", f"Ja hi ha un tauler {name}. El vols substituir?", parent=parent_frame)):
            return False
        dashboard = current()
        dashboard.name = name
        return write(dashboard)

    def save() -> bool:
        # The built-in one isn't saved: a first save asks for a name
        return write(current()) if current_name[0] in dashboards.names() else save_as()

    def confirm_leave() -> bool:
        """Before leaving the open dashboard: whether to go on, after saving its
        changes if the user wants"""
        if to_json(current()) == saved[0]:
            return True
        answer = messagebox.askyesnocancel("Tauler", f"Desar els canvis a {current_name[0]}?", parent=parent_frame)
        return False if answer is None else (save() if answer else True)

    def choose(_: tk.Event) -> None:
        name = chooser.get()
        if name == current_name[0] or not confirm_leave():
            chooser.set(current_name[0])
            return
        show(unwrap(dashboards.get(name)))
        try:
            dashboards.set_last(name)
        except OSError:
            pass  # only which one reopens next time is lost

    def delete() -> None:
        name = current_name[0]
        if name not in dashboards.names():
            return
        if not messagebox.askyesno("Esborra", f"Vols esborrar el tauler {name}?", parent=parent_frame):
            return
        try:
            warning = dashboards.delete(name)
        except OSError as err:
            messagebox.showerror("Esborra", str(err), parent=parent_frame)
            return
        if warning:
            messagebox.showwarning("Taulers", warning, parent=parent_frame)
        names = dashboards.names()
        show(unwrap(dashboards.get(names[0])) if names else default_dashboard())

    chooser = ttk.Combobox(board, state="readonly", width=10)
    chooser.pack(fill="x")
    chooser.bind("<<ComboboxSelected>>", choose)
    saving = ttk.Frame(board)
    saving.pack(fill="x", pady=5)
    for text, style, command, grow in (("💾 Desa", "secondary-outline", save, True), ("Desa com…", "secondary-outline", save_as, True),
                                        ("🗑", "danger-outline", delete, False)):
        button = ttk.Button(saving, text=text, padding=(4, 2), bootstyle=style, cursor="hand2", command=command)
        button.pack(side="left", fill="x", expand=grow, padx=(0, 0 if text == "🗑" else 4))
    ttk.ToolTip(button, text="Esborra aquest tauler")
    edit_button = ttk.Button(board, text="✎ Edita el tauler", bootstyle="primary-outline", cursor="hand2", command=toggle_editing)
    edit_button.pack(fill="x")
    ttk.Label(top, text="Finestra dels gràfics").pack(side="left")
    ttk.Label(top, text="s").pack(side="right", padx=(3, 0))
    window = ttk.Spinbox(top, from_=1, to=600, increment=5, width=4, command=lambda: refresh(now=True))
    window.pack(side="right")
    window.bind("<Return>", lambda _: refresh(now=True))

    # Formula, under the tree: a formula typed here is drawn on the active tile.
    # Packed at the bottom before the tree, so the tree takes the height left.
    typing = ttk.Frame(left)
    typing.pack(side="bottom", fill="x", pady=(5, 0))
    formula_target = ttk.Label(typing, font=("TkDefaultFont", 10, "bold"))
    formula_target.pack(anchor="w")
    formula = ttk.Entry(typing)
    formula.pack(fill="x", pady=(3, 5))
    operators = ttk.Frame(typing)
    operators.pack(fill="x")
    adding = ttk.Frame(typing)
    adding.pack(fill="x", pady=(5, 0))
    # Under Afegeix; long messages wrap within the column
    formula_error = ttk.Label(typing, bootstyle="danger", wraplength=290)

    def show_error(message: str | None) -> None:
        formula.configure(bootstyle="danger" if message else "default")
        if message:
            formula_error["text"] = f"⚠ {message}"
            formula_error.pack(fill="x", pady=(5, 0))
        else:
            formula_error.pack_forget()

    def insert(text: str, back: int = 0) -> None:
        """Puts `text` at the cursor, which then goes `back` characters back"""
        formula.insert("insert", text)
        formula.icursor(formula.index("insert") - back)
        formula.focus_set()
        show_error(None)

    def add_input(line: GraphLine) -> bool:
        if active[0] is None:
            show_error("Fes clic primer en un quadre del tauler")
            return False
        active[0].add(line)
        return True

    def add_formula() -> None:
        text = formula.get().strip()
        if not text:
            return
        try:
            store.resolve(text)
        except FormulaError as err:
            show_error(str(err))
            return
        if add_input(FormulaLine(text)):
            formula.delete(0, "end")
            show_error(None)

    # Same look and size as the other small buttons: symbols as big as icons
    ttk.Style().configure("Formula.TButton", font=("TkDefaultFont", 13), padding=(0, 0))
    ttk.Style().configure("Formula.TMenubutton", font=("TkDefaultFont", 13, "italic"), padding=(6, 0))
    # Low boxes in the tiles' title rows, so the rows stay thin
    ttk.Style().configure("Tile.TEntry", padding=(3, 0))
    ttk.Style().configure("Tile.TCombobox", padding=(3, 0))
    for label, text in FORMULA_OPERATORS:
        ttk.Button(operators, text=label, width=2, style="Formula.TButton", cursor="hand2",
                   command=lambda text=text: insert(text)).pack(side="left", padx=(0, 3))
    functions = tk.Menu(operators, tearoff=0)
    for name in FUNCTIONS:
        functions.add_command(label=f"{name}( )", command=lambda name=name: insert(f"{name}()", back=1))
    functions.add_separator()
    for name in CONSTANTS:
        functions.add_command(label=name, command=lambda name=name: insert(name))
    ttk.Menubutton(operators, text="ƒ", menu=functions, style="Formula.TMenubutton", cursor="hand2").pack(side="right")
    ttk.Button(adding, text="Afegeix", command=add_formula, cursor="hand2").pack(fill="x")

    pick = attach_suggestions(formula, lambda: list(dict.fromkeys([d.name for d in store.items()] + list(signal_messages))))
    formula.bind("<Return>", lambda _: None if pick() else add_formula())
    formula.bind("<KP_Enter>", lambda _: None if pick() else add_formula())
    formula.bind("<Key>", lambda event: show_error(None) if event.keysym not in ("Return", "KP_Enter") else None, add="+")

    # Signal tree: node -> message -> signal, filtered by the search box
    found = ttk.Labelframe(left, text="Senyals", padding=6)
    found.pack(fill="both", expand=True)
    search = search_entry(found)
    tree_frame = ttk.Frame(found)
    tree_frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(tree_frame, columns=("unit",), selectmode="browse")
    tree.heading("#0", text="Senyal", anchor="w")
    tree.heading("unit", text="Unitat", anchor="w")
    tree.column("#0", width=px(216))  # the box around it takes the rest of the column's old width
    tree.column("unit", width=px(60))
    scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side="left", fill="y")
    scroll.pack(side="left", fill="y")

    tree.tag_configure("broken", foreground="gray")

    def populate(*_: object) -> None:
        was_open = tree.exists(DERIVED_NODE) and tree.item(DERIVED_NODE, "open")
        tree.delete(*tree.get_children())
        query = search.get().strip().lower()
        # Derived signals first, always there so new ones can be made from it
        tree.insert("", "end", iid=DERIVED_NODE, text="Derivats", open=bool(query) or was_open)
        for derived in store.items():
            if query and query not in derived.name.lower() and query not in "derivats":
                continue
            broken = store.error(derived.name) is not None
            tree.insert(DERIVED_NODE, "end", iid=DERIVED_PREFIX + derived.name,
                        text=f"⚠ {derived.name}" if broken else derived.name,
                        values=(derived.unit,), tags=("broken",) if broken else ())
        for node, messages in signals.items():
            node_id = None
            for message, names in messages.items():
                matching = [n for n in names if query in n.lower() or query in message.lower() or query in node.lower()]
                if not matching:
                    continue
                if node_id is None:
                    node_id = tree.insert("", "end", text=node, open=bool(query))
                message_id = tree.insert(node_id, "end", text=message, open=bool(query))
                for name in matching:
                    tree.insert(message_id, "end", iid=f"{message}.{name}", text=name,
                                values=(schema.Messages[message].Signals[name].Unit,))

    def on_double_click(_: tk.Event) -> None:
        selection = tree.selection()
        if not selection:
            return
        if selection[0].startswith(DERIVED_PREFIX):
            name = selection[0].removeprefix(DERIVED_PREFIX)
            error = store.error(name)
            if error:
                messagebox.showerror("Senyal derivat", f"{name} no es pot dibuixar: {error}", parent=parent_frame)
            else:
                add_input(DerivedLine(name))
        elif "." in selection[0]:
            message, name = selection[0].split(".", 1)
            add_input(RawLine(message, name))

    def new_derived() -> None:
        if open_derived_dialog(parent_frame, store) is not None:
            tree.item(DERIVED_NODE, open=True)

    def delete_derived(name: str) -> None:
        if not messagebox.askyesno("Esborrar", f"Vols esborrar {name}?", parent=parent_frame):
            return
        try:
            warning = store.delete(name)
        except (FormulaError, OSError) as err:
            messagebox.showerror("Esborrar", str(err), parent=parent_frame)
            return
        if warning:
            messagebox.showwarning("Senyals derivats", warning, parent=parent_frame)

    menu = tk.Menu(tree, tearoff=0)  # one menu, filled for the row clicked

    def on_right_click(event: tk.Event) -> str | None:
        row = tree.identify_row(event.y)
        menu.delete(0, "end")
        if row == DERIVED_NODE:
            menu.add_command(label="Nou…", command=new_derived)
        elif row.startswith(DERIVED_PREFIX):
            name = row.removeprefix(DERIVED_PREFIX)
            menu.add_command(label="Edita…", command=lambda: open_derived_dialog(parent_frame, store, store.get(name)))
            menu.add_command(label="Esborra", command=lambda: delete_derived(name))
        else:
            return None
        tree.selection_set(row)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"  # Ctrl-click on macOS would also toggle the selection

    def on_store_change(old: str | None, new: str | None) -> None:
        for view in views:
            view.on_store_change(old, new)
        populate()
        refresh(now=True)

    search.trace_add("write", populate)
    tree.bind("<Double-1>", on_double_click)
    tree.bind("<Button-3>", on_right_click)
    if sys.platform == "darwin":
        tree.bind("<Button-2>", on_right_click)
        tree.bind("<Control-Button-1>", on_right_click)
    store.listeners.append(on_store_change)
    populate()

    paused_until = [0.0]  # monotonic time before which the timer skips redraws

    def refresh(now: bool = False) -> None:
        """Redraws the tiles; `now` for the user's own changes, which the
        timer's pacing doesn't hold back"""
        # Hidden tiles aren't redrawn, which keeps the shared timer light
        if not parent_frame.winfo_ismapped():
            return
        newest = get_newest_time()
        end = view_time if view_time is not None else newest
        if end is None or newest is None:
            return
        start = end - window_seconds() * 1000
        # Gauges cost next to nothing, so they follow every tick
        for view in views:
            if isinstance(view, ValueTile):
                view.draw(start, end, newest)
        # Redrawing takes ~40 ms a graph, so the timer waits as long as the last
        # redraw took: the window keeps half its time for everything else
        if not now and time.monotonic() < paused_until[0]:
            return
        started = time.monotonic()
        for view in views:
            if isinstance(view, Graph):
                view.draw(start, end, newest)
        paused_until[0] = time.monotonic() + (time.monotonic() - started)

    # Showing the tab draws the tiles at once, without waiting for the timer
    parent_frame.bind("<Map>", lambda _: refresh(now=True), add="+")
    # The dashboard open when the app last closed, else the first saved, else the built-in one
    last = dashboards.last() or next(iter(dashboards.names()), None)
    show(unwrap(dashboards.get(last)) if last else default_dashboard())
    closing_checks.append(confirm_leave)

    def recolour() -> None:
        layout()  # the empty cells' background
        for view in views:
            view.rebuild()
        refresh(now=True)

    theme_listeners.append(recolour)
    return refresh


class Source:
    """The data being shown: a datalogger file, or frames from a CAN adapter.
    Pages read `view_time`; the app's timer runs the tickers."""

    def __init__(self) -> None:
        self.kind: str | None = None  # "Datalogger" or "CAN"
        self.name = ""  # file name, or adapter
        self.start = 0  # Datalogger: first and last frame (ms)
        self.end = 0
        self.restarts: list[int] = []  # Datalogger: where the logger's clock restarted
        self.receiver: CanBusReceiver | None = None  # CAN: while connected
        self.frames: Frames | None = None  # raw frames for Traces: CAN, or a CAN log
        self.marks: Marks | None = None  # the markers, whenever there are frames
        self.bitrate: int | None = None  # CAN: as configured, None if left empty
        self.listeners: list[Callable[[], None]] = []  # told when the source changes
        self.tickers: list[Callable[[], None]] = []  # run on every tick

    def opened(self, kind: str | None, name: str = "", restarts: list[int] | None = None) -> None:
        global view_time
        self.kind, self.name, self.restarts = kind, name, restarts or []
        self.start, self.end = get_oldest_time() or 0, get_newest_time() or 0
        if kind == "Datalogger" and self.frames is not None:
            # A CAN log: every frame, including those the JSON doesn't know, on the same zero
            self.start, self.end = 0, self.frames.end_ms()
        # A file starts at its beginning; live data always shows the newest
        view_time = self.start if kind == "Datalogger" else None
        for listener in self.listeners:
            listener()

    def label(self) -> str:
        return f"{self.kind}: {self.name}" if self.kind else "Sense dades"


source = Source()
playback = Playback()
source.tickers.append(playback.advance)
source.listeners.append(playback.changed)


def format_time(ms: int) -> str:
    """mm:ss.s"""
    # Rounded to tenths first, so 59.97 s shows as 01:00.0, not 00:60.0
    minutes, tenths = divmod(round(ms / 100), 600)
    return f"{minutes:02d}:{tenths / 10:04.1f}"


def tsal_colour(green: bool, red: bool, flash: bool) -> str:
    """TSAL light colour: red flashes, both alternate; `flash` flips every refresh"""
    if green and red:
        return TSAL_COLOURS["green" if flash else "red"]
    if red:
        return TSAL_COLOURS["red" if flash else "off"]
    return TSAL_COLOURS["green" if green else "off"]


def bus_load(samples: list[tuple[float, int, int]]) -> float | None:
    """Bus load (%) between the oldest and newest (time s, frames, bits), None
    if it can't be known yet or without a bitrate"""
    (t0, _, bits0), (t1, _, bits1) = samples[0], samples[-1]
    return 100 * (bits1 - bits0) / (t1 - t0) / source.bitrate if source.bitrate and t1 - t0 >= 0.5 else None


def bus_text(samples: list[tuple[float, int, int]], highest: float) -> str:
    """Bus load, with the highest so far, frames/s, ids and error frames"""
    r = source.receiver
    if r is None:
        return "CAN desconnectat"
    (t0, frames0, _), (t1, frames1, _) = samples[0], samples[-1]
    ready = t1 - t0 >= 0.5
    load = bus_load(samples)
    marks = len(source.marks.items) if source.marks is not None else 0
    parts = [
        f"Càrrega {load:.0f} % (màx. {highest:.0f} %)" if load is not None
        else "Càrrega: …" if source.bitrate else "Càrrega: — (indica el bitrate)",
        f"{count_text(round((frames1 - frames0) / (t1 - t0)))} trames/s" if ready else "… trames/s",
        f"{len(r.ids_seen)} ID",
        f"{count_text(r.errors_seen)} error{'' if r.errors_seen == 1 else 's'}",
    ]
    return " · ".join(parts + ([f"⚑ {marks}"] if marks else []))


def build_bottom_bar(parent_frame) -> Callable[[], None]:
    """Bar under every Visualitzar page: the timeline (Datalogger) or the bus
    (CAN) on the left; the TSAL light and the phases on the right"""
    bar = ttk.Frame(parent_frame)
    bar.pack(side="bottom", fill="x", padx=5, pady=(0, 5))

    right = ttk.Frame(bar)
    right.pack(side="right", padx=(10, 0))
    tsal = tk.Label(right, text="TSAL LIGHT", font=BAR_FONT,
                    highlightthickness=1, highlightbackground="#A0A0A0")
    tsal.grid(row=0, column=0, columnspan=len(Phase), sticky="ew", padx=2, pady=(0, 3))
    squares: dict[Phase, tk.Label] = {}
    for column, phase in enumerate(Phase):
        square = tk.Label(right, text=PHASE_NAMES[phase], font=BAR_FONT, width=6, pady=6, borderwidth=1)
        square.grid(row=1, column=column, padx=2)
        squares[phase] = square

    left = ttk.Frame(bar)
    left.pack(side="left", fill="both", expand=True)
    timeline = ttk.Frame(left)
    build_timeline(timeline)
    bus = ttk.Label(left, font=("TkDefaultFont", 12, "bold"), anchor="w")
    samples: list[tuple[float, int, int]] = []  # last second of (time s, frames, bits)
    highest = [0.0]  # load (%) since connecting
    flash = [False]

    def show_mode() -> None:
        samples.clear()
        highest[0] = 0.0
        if source.kind == "CAN":
            timeline.pack_forget()
            bus.pack(fill="both", expand=True, padx=5)
        else:
            bus.pack_forget()
            timeline.pack(fill="x", expand=True, anchor="s")

    def refresh() -> None:
        now = time.monotonic()
        if source.kind == "CAN":
            r = source.receiver
            if r is not None:
                samples.append((now, r.frames_seen, r.bits_seen))
                while now - samples[0][0] > 1.0:
                    samples.pop(0)
                highest[0] = max(highest[0], bus_load(samples) or 0.0)
            set_look(bus, text=bus_text(samples, highest[0]))

        current = get_phase(view_time)
        c = ink()  # read every refresh, so a change of theme shows at once
        for phase, square in squares.items():
            on = phase == current
            set_look(
                square,
                background=PHASE_COLOURS[phase] if on else c["off"],
                foreground="black" if on else c["off_text"],
                relief="solid" if on else "ridge",
            )
        green, red = (get_last_samples(*signal, 1, view_time) for signal in (TSAL_GREEN, TSAL_RED))
        # Flipped on every refresh, i.e. every 200 ms of the app's timer (5 Hz)
        flash[0] = not flash[0]
        colour = tsal_colour(bool(green and green[0][1] == 1), bool(red and red[0][1] == 1), flash[0])
        lit = colour != TSAL_COLOURS["off"]
        set_look(tsal, background=colour if lit else c["off"], foreground="black" if lit else c["off_text"])

    source.listeners.append(show_mode)
    show_mode()
    refresh()
    return refresh


def get_frame_count(conn: sqlite3.Connection) -> int:
    schema = unwrap(get_schema())
    return sum(conn.execute(f"SELECT COUNT(*) FROM {quote_ident(m)}").fetchone()[0] for m in schema.Messages)


RECORDING_TYPES = [
    ("Gravacions", "*.cpf *.sqlite *.blf *.asc *.trc *.log"),
    ("Fitxers del datalogger", "*.cpf"),
    ("Bases de dades desades", "*.sqlite"),
    ("Registres CAN", "*.blf *.asc *.trc *.log"),
]


def build_sources(parent_frame):
    """Font de dades: un fitxer del datalogger o un adaptador CAN (UDP, més endavant).
    Every option shows at once, one box each; the one chosen in its title is
    enabled, the others are greyed out."""
    choice = tk.StringVar(value="Datalogger")
    ttk.Style().configure("Source.TRadiobutton", font=("TkDefaultFont", 11, "bold"))
    panels: dict[str, ttk.Labelframe] = {}
    for kind in ("Datalogger", "CAN", "UDP"):
        panel = ttk.Labelframe(parent_frame, padding=12)
        title = ttk.Radiobutton(panel, text=kind, value=kind, variable=choice, style="Source.TRadiobutton",
                                command=lambda: update_states(), cursor="hand2",
                                state="disabled" if kind == "UDP" else "normal")
        panel.configure(labelwidget=title)
        panel.pack(fill="x", padx=20, pady=(20 if kind == "Datalogger" else 0, 12), anchor="nw")
        panels[kind] = panel

    def grey_labels(widget: tk.Misc, off: bool) -> None:
        for child in widget.winfo_children():
            if isinstance(child, ttk.Label):
                child.state(["disabled" if off else "!disabled"])
            grey_labels(child, off)

    # Datalogger
    datalogger = panels["Datalogger"]
    open_button = ttk.Button(datalogger, text="Obrir fitxer…", cursor="hand2")
    open_button.grid(row=0, column=0, sticky="w")
    file_label = ttk.Label(datalogger, text="Cap fitxer obert")
    file_label.grid(row=0, column=1, sticky="w", padx=10)
    file_status = ttk.Label(datalogger, text="", wraplength=700)
    file_status.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
    file_error = ttk.Label(datalogger, text="", bootstyle="danger", wraplength=700)
    file_error.grid(row=2, column=0, columnspan=2, sticky="w")

    # CAN
    frame = panels["CAN"]
    channels: list[AutoDetectedConfig] = []
    receiver: CanBusReceiver | None = None

    ttk.Label(frame, text="Adaptador:").grid(row=0, column=0, sticky="w", pady=4)
    adapter = ttk.Combobox(frame, state="readonly", width=30)
    adapter.grid(row=0, column=1, sticky="w", pady=4)
    detect_button = ttk.Button(frame, text="⟳ Detectar", cursor="hand2")
    detect_button.grid(row=0, column=2, sticky="w", padx=5)

    ttk.Label(frame, text="Bitrate:").grid(row=1, column=0, sticky="w", pady=4)
    bitrate_row = ttk.Frame(frame)
    bitrate_row.grid(row=1, column=1, columnspan=2, sticky="w", pady=4)
    bitrate = ttk.Entry(bitrate_row, width=12)
    bitrate.pack(side="left")
    ttk.Label(bitrate_row, text="buit = la que ja té l'adaptador (PCAN: 500000)").pack(side="left", padx=5)

    buttons = ttk.Frame(frame)
    buttons.grid(row=2, column=0, columnspan=3, sticky="w", pady=8)
    connect_button = ttk.Button(buttons, text="Connectar", cursor="hand2")
    connect_button.pack(side="left")
    disconnect_button = ttk.Button(buttons, text="Desconnectar", cursor="hand2", state="disabled")
    disconnect_button.pack(side="left", padx=5)

    status = ttk.Label(frame, text="Desconnectat")
    status.grid(row=3, column=0, columnspan=3, sticky="w")
    error = ttk.Label(frame, text="", bootstyle="danger", wraplength=600)
    error.grid(row=4, column=0, columnspan=3, sticky="w")

    ttk.Label(panels["UDP"], text="Encara no disponible").pack(anchor="w")

    def open_file(path: str | None = None) -> None:
        path = path or filedialog.askopenfilename(parent=parent_frame, filetypes=RECORDING_TYPES)
        if not path:
            return
        name = os.path.basename(path)
        if receiver is not None:
            if not messagebox.askyesno(
                "Obrir fitxer",
                "Obrir un fitxer desconnecta l'adaptador CAN, i les dades rebudes no es desen. Vols continuar?",
                parent=parent_frame,
            ):
                return
            disconnect()
        root.configure(cursor="watch")
        root.update_idletasks()
        conn = None
        extension = os.path.splitext(path)[1].lower()
        raw = None if extension in (".cpf", ".sqlite") else Frames(live=False)
        try:
            if extension == ".sqlite":
                conn = load_database(path)
                loaded = Loaded(get_frame_count(conn), 0, [], None)
            else:
                conn = new_connection()
                loaded = read_recording(path, conn, raw)
        except Exception as e:
            if conn is not None:
                conn.close()
            file_error["text"] = f"No s'ha pogut obrir {name}: {e}"
            return
        finally:
            root.configure(cursor="")
        if loaded.frames == 0 and not (raw and raw.n):
            conn.close()
            file_error["text"] = f"{name} no té cap trama dels missatges coneguts"
            return

        # The data shown until now is only replaced once the file has loaded
        set_connection(conn)
        source.frames, source.marks = raw, Marks.of_log(path) if raw is not None else None
        source.opened("Datalogger", name, loaded.restarts)
        choice.set("Datalogger")  # a file can also be opened from outside this page
        update_states()
        file_label["text"] = path
        file_error["text"] = ""
        notes = [f"{loaded.frames} trames, {format_time(source.end - source.start)}"]
        if loaded.frames == 0:
            notes = [f"{raw.n if raw else 0} trames, {format_time(source.end - source.start)}",
                     "el JSON no en coneix cap: només es veuen a Traces"]
        if loaded.skipped and loaded.frames:
            notes.append(f"{loaded.skipped} trames descartades (missatges desconeguts o que no es poden descodificar)")
        if loaded.restarts:
            notes.append(
                f"el rellotge del datalogger s'ha reiniciat {len(loaded.restarts)} cop(s), a "
                + ", ".join(format_time(t - source.start) for t in loaded.restarts)
            )
        if loaded.stopped:
            notes.append(f"el fitxer s'acaba abans d'hora ({loaded.stopped}); es mostra fins aquí")
        file_status["text"] = " · ".join(notes)

    def counts(r: CanBusReceiver) -> str:
        return f"{r.received} trames desades · {r.dropped} descartades"

    def update_states() -> None:
        """Enables the chosen option's controls (those that fit whether the
        adapter is connected) and greys out the rest"""
        chosen, connected = choice.get(), receiver is not None
        open_button.configure(state="normal" if chosen == "Datalogger" else "disabled")
        can_idle = chosen == "CAN" and not connected
        adapter.configure(state="readonly" if can_idle else "disabled")
        for widget in (bitrate, detect_button, connect_button):
            widget.configure(state="normal" if can_idle else "disabled")
        disconnect_button.configure(state="normal" if chosen == "CAN" and connected else "disabled")
        for kind, panel in panels.items():
            grey_labels(panel, kind != chosen)

    def detect() -> None:
        nonlocal channels
        failure: Exception | None = None
        try:
            channels = detect_channels()
        except Exception as e:
            channels = []
            failure = e
        adapter["values"] = [
            f"{c['interface']} · {c['channel']}" + (f" · {c['serial']}" if "serial" in c else "")
            for c in channels
        ]
        if channels:
            adapter.current(0)
            error["text"] = ""
        else:
            adapter.set("")
            error["text"] = (
                f"No s'han pogut detectar els adaptadors: {failure}"
                if failure is not None
                else f"No s'ha trobat cap adaptador ({', '.join(supported_interfaces())})"
            )

    def connect() -> None:
        nonlocal receiver
        text = bitrate.get().strip()
        if adapter.current() < 0:
            error["text"] = "Tria un adaptador"
            return
        if text and not (text.isdecimal() and int(text) > 0):
            error["text"] = "El bitrate ha de ser un nombre enter positiu, p. ex. 500000"
            return

        config = channels[adapter.current()]
        interface, channel = config["interface"], config["channel"]
        if interface == "pcan" and text:
            # python-can silently opens PCAN at 500000 for any other bitrate
            from can.interfaces.pcan.basic import PCAN_BITRATES

            if int(text) not in PCAN_BITRATES:
                error["text"] = f"PCAN només admet aquests bitrates: {', '.join(map(str, sorted(PCAN_BITRATES)))}"
                return
        # Vector channel numbers repeat on each device, so open it on the detected
        # one; by serial, which stays the same if the adapter is plugged in again
        device = {"serial": config["serial"]} if "serial" in config else {}
        # Empty database: timestamps restart at 0, so old rows would look newer.
        # The previous one is only replaced once the adapter opens.
        _, can, _ = unwrap(get_all())
        conn = new_connection()
        r = CanBusReceiver(can, conn, interface, channel, int(text) if text else None, **device)
        raw = Frames(live=True)
        r.on_frame = raw.add
        try:
            r.start()
        except Exception as e:
            conn.close()
            hint = f"\nCal: {DRIVERS[interface]}" if interface in DRIVERS else ""
            error["text"] = f"No s'ha pogut obrir {interface} canal {channel}: {e}{hint}"
            return

        set_connection(conn)
        receiver = r
        error["text"] = ""
        update_states()
        source.receiver, source.bitrate, source.frames, source.marks = r, int(text) if text else None, raw, Marks()
        source.opened("CAN", adapter.get())
        file_label["text"] = "Cap fitxer obert"
        file_status["text"] = ""

    def disconnect(message: str = "") -> None:
        nonlocal receiver
        if receiver is None:
            return
        r, receiver = receiver, None
        source.receiver = None
        update_states()
        try:
            r.stop()
        except Exception as e:
            # e.g. the adapter was unplugged; keep what was received
            message = message or str(e)
        stop_recording()
        if source.frames is not None:
            source.frames.collect()
        try:
            while r.pending:
                r.flush()
        finally:
            status["text"] = f"Desconnectat · {counts(r)}"
            error["text"] = message

    def poll() -> None:
        """Stores what the adapter received; run by the app's timer"""
        if receiver is None:
            return
        try:
            receiver.flush()
        except Exception as e:
            # Stop rather than keep receiving with nothing storing the frames
            disconnect(f"Error: {e}")
            return
        status["text"] = f"Connectat · {counts(receiver)}"
        if receiver.last_error is not None:
            error["text"] = f"Últim error: {receiver.last_error}"
        if not receiver.running:
            disconnect(f"Adaptador perdut: {receiver.bus_error}")

    def on_close() -> None:
        if not all(check() for check in closing_checks):
            return  # e.g. Cancel·la when asked to save a dashboard
        try:
            disconnect()
        finally:
            root.destroy()

    open_button.configure(command=open_file)
    detect_button.configure(command=detect)
    connect_button.configure(command=connect)
    disconnect_button.configure(command=disconnect)
    source.tickers.append(poll)
    root = parent_frame.winfo_toplevel()
    root.protocol("WM_DELETE_WINDOW", on_close)
    # macOS's Quit (Cmd+Q) doesn't go through WM_DELETE_WINDOW
    root.createcommand("::tk::mac::Quit", on_close)
    update_states()
    detect()
    return open_file


def traces_usable() -> bool:
    """Traces works with a connected adapter or an opened CAN log"""
    return source.frames is not None and (source.receiver is not None or source.kind == "Datalogger")


def stop_recording() -> None:
    """Ends a recording, if there's one, and leaves its markers in place"""
    if source.frames is None or source.marks is None:
        return
    source.frames.stop_recording()
    if source.frames.record_zero is not None:
        source.marks.set_zero(round(source.frames.record_zero * 1000))
    source.marks.stop_recording()


def count_text(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def build_traces(parent_frame) -> Callable[[], None]:
    """Traces: the raw frames, as PCAN-View shows them, independent of the JSON;
    optionally named and decoded with a .dbc chosen here. Live (an adapter) or
    following the timeline (an opened CAN log). Greyed out otherwise."""
    notebook = parent_frame.master
    style = ttk.Style()
    dbc: list[Database | None] = [None]
    row_height = [0]

    def configure_style() -> None:
        # Before the lists are made: ttkbootstrap gives a widget the plain style otherwise
        fixed = font.nametofont("TkFixedFont")
        row_height[0] = fixed.metrics("linespace") + px(6)
        style.configure("Traces.Treeview", font=fixed, rowheight=row_height[0])

    configure_style()

    top = ttk.Frame(parent_frame)
    top.pack(fill="x", padx=10, pady=(10, 5))
    dbc_button = ttk.Button(top, text="Carrega .dbc…", cursor="hand2", bootstyle="secondary-outline")
    dbc_button.pack(side="left")
    dbc_label = ttk.Label(top, text="Sense .dbc")
    dbc_label.pack(side="left", padx=(8, 20))
    mode = tk.StringVar(value="id")
    for text, value in (("Per ID", "id"), ("Cronològic", "chrono")):
        ttk.Radiobutton(top, text=text, value=value, variable=mode, cursor="hand2",
                        command=lambda: show_mode()).pack(side="left", padx=(0, 10))
    record_button = ttk.Button(top, text="● Grava", cursor="hand2", bootstyle="danger-outline")
    record_button.pack(side="right")
    mark_button = ttk.Button(top, text="⚑ Marca (M)", cursor="hand2", bootstyle="secondary-outline")
    clear_button = ttk.Button(top, text="Neteja", cursor="hand2", bootstyle="secondary-outline")
    clear_button.pack(side="right", padx=5)
    pause_button = ttk.Button(top, text="Pausa", cursor="hand2", bootstyle="secondary-outline", width=9)
    pause_button.pack(side="right")
    mark_button.pack(side="right", padx=5)
    status_row = ttk.Frame(parent_frame)
    status_row.pack(fill="x", padx=10)
    unfilter_button = ttk.Button(status_row, text="Treu filtres", cursor="hand2", bootstyle="secondary-outline")
    unfilter_button.pack(side="right")
    status = ttk.Label(status_row, anchor="w")
    status.pack(side="left")
    warning = ttk.Label(status_row, anchor="w", bootstyle="danger")
    warning.pack(side="left", padx=(15, 0))

    body = ttk.Frame(parent_frame)
    body.pack(fill="both", expand=True, padx=10, pady=(5, 10))

    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)

    # The filter boxes over the columns; ID, Nom, DLC and Dades are the same in both views
    texts = {column: tk.StringVar() for column in dict.fromkeys(FRAME_COLUMNS + ROW_COLUMNS)}
    boxes: list[tuple[str, ttk.Entry]] = []

    def filter_row(parent: tk.Misc, columns: tuple[str, ...]) -> Callable[[dict[str, tuple[int, int]]], None]:
        """A box for each column; returns the function that puts them over the columns"""
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(0, 3))
        made = {column: ttk.Entry(row, textvariable=texts[column]) for column in columns}
        boxes.extend(made.items())
        row.configure(height=made["id"].winfo_reqheight())

        def place(places: dict[str, tuple[int, int]]) -> None:
            for column, (x, width) in places.items():
                made[column].place(x=x, y=0, width=max(width - px(6), 1), relheight=1)

        return place

    # Per ID: one row per id, updated in place; with a .dbc, a row opens to its signals
    id_frame = ttk.Frame(body)
    id_list = IdList(
        id_frame,
        [("id", "ID", px(90)), ("name", "Nom", px(280)), ("dlc", "DLC", px(120)), ("data", "Dades", 0),
         ("cycle", "Cicle ms", px(100)), ("min", "Mín. ms", px(100)), ("max", "Màx. ms", px(100)),
         ("count", "Recompte", px(110))],
        font.nametofont("TkFixedFont"),
        lambda: row_height[0],
        lambda: {**ink(), "select": style.colors.selectbg, "select_text": style.colors.selectfg, "danger": style.colors.danger},
        lambda key: line_of(key),
        lambda key: signals_of(key),
        filter_row(id_frame, ROW_COLUMNS),
    )
    id_list.pack(fill="both", expand=True)

    # Cronològic: one row per frame. Only the rows on screen exist; `first` is
    # the frame shown in the top row, counted from the start (Frames.start)
    chrono_frame = ttk.Frame(body)
    place_chrono_boxes = filter_row(chrono_frame, FRAME_COLUMNS)
    chrono_tree = ttk.Treeview(chrono_frame, columns=("time", "id", "name", "dlc", "data"),
                               show="headings", selectmode="browse", style="Traces.Treeview")
    chrono_bar = ttk.Scrollbar(chrono_frame, orient="vertical")
    detail = ttk.Label(chrono_frame, anchor="w", wraplength=px(1500))
    detail.pack(side="bottom", fill="x", pady=(5, 0))
    chrono_bar.pack(side="right", fill="y")
    chrono_tree.pack(fill="both", expand=True)

    for column, heading, width in (("time", "Temps s", 110), ("id", "ID", 90), ("name", "Nom", 280), ("dlc", "DLC", 120),
                                   ("data", "Dades", 260)):
        right = column in ("dlc", "time")
        chrono_tree.heading(column, text=heading, anchor="e" if right else "w")
        chrono_tree.column(column, width=px(width), stretch=column == "data", anchor="e" if right else "w")

    # The markers, at the right once there's one
    marks_frame = ttk.Frame(body)
    marks_tree = ttk.Treeview(marks_frame, columns=("time", "name"), show="headings", selectmode="browse",
                              style="Traces.Treeview")
    for column, heading, width, anchor in (("time", "Temps", 90, "e"), ("name", "Marca", 190, "w")):
        marks_tree.heading(column, text=heading, anchor=anchor)
        marks_tree.column(column, width=px(width), stretch=column == "name", anchor=anchor)
    ttk.Label(marks_frame, text="Doble clic: canvia el nom · Supr: treu-la", bootstyle="secondary").pack(side="bottom", anchor="w")
    marks_tree.pack(fill="both", expand=True)

    state = {
        "frames": None,  # the Frames shown, to notice a new source
        "paused": False,
        "follow": True,  # live: the newest frame stays in view
        "first": 0,
        "rows": 20,  # rows that fit in Cronològic
        "time": object(),  # view_time last followed
        "selected": None,  # frame (counted from the start) picked in Cronològic
        "list": None,  # the FrameList of the frames shown
        "marks": None,  # the markers shown, to notice changes
        "cleared": 0,  # frames taken away by Neteja, not by the limit
    }
    filters = [TraceFilter({}, lambda *_: "")]
    # Per ID as last read, so scrolling while paused doesn't bring newer frames
    now_shown: dict = {"rows": {}, "last": None, "now": 0.0, "streams": {}}

    def style_trees() -> None:
        configure_style()
        chrono_tree.tag_configure("now", background=style.colors.primary, foreground=style.colors.selectfg)
        id_list.restyle()
        fit_rows()

    def name_of(frame_id: int, flags: int) -> str:
        if flags & ERROR:
            return ""
        message = dbc_message(dbc[0], frame_id, flags)
        return message.name if message is not None else "—"

    def fit_rows(_: object = None) -> None:
        height = chrono_tree.winfo_height()
        if height > 1:
            state["time"] = object()  # an opened log: centre its frame again
            # the heading is about a row and a half high
            state["rows"] = max(1, int(height / row_height[0] - 1.6))
        place_boxes()
        draw_chrono()

    def place_boxes(_: object = None) -> None:
        x, places = 0, {}
        for column in FRAME_COLUMNS:
            places[column] = (x, chrono_tree.column(column, "width"))
            x += places[column][1]
        # Its column stretches later than this
        places["data"] = (places["data"][0], chrono_tree.winfo_width() - places["data"][0])
        place_chrono_boxes(places)

    def dlc_text(frame_id: int, flags: int, dlc: int) -> str:
        length = expected_length(dbc[0], frame_id, flags, dlc)
        return str(dlc) if length is None else f"{dlc} (.dbc: {length})"

    def visible() -> bool:
        return traces_usable() and notebook.select() == str(parent_frame)

    # Cronològic
    def draw_chrono() -> None:
        frames: Frames | None = state["frames"]
        listed: FrameList | None = state["list"]
        rows = state["rows"]
        items = chrono_tree.get_children()
        if len(items) != rows:
            chrono_tree.delete(*items)
            items = [chrono_tree.insert("", "end", iid=str(r)) for r in range(rows)]
        if frames is None or listed is None:
            for item in items:
                chrono_tree.item(item, values=(), tags=())
            chrono_bar.set(0, 1)
            return
        listed.update()
        n = len(listed)
        top = n - rows if state["follow"] else listed.position(state["first"])
        top = max(0, min(top, n - rows))
        state["top"], state["first"] = top, listed.number(top) if n else frames.start
        now = position_now(frames, listed)
        chosen = None
        for r, item in enumerate(items):
            if top + r >= n:
                chrono_tree.item(item, values=(), tags=())
                continue
            number = listed.number(top + r)
            i = number - frames.start
            fid, flags, dlc = int(frames.id[i]), int(frames.flags[i]), int(frames.dlc[i])
            chrono_tree.item(item, tags=("now",) if top + r == now else (), values=(
                f"{frames.t[i]:.3f}", id_text(fid, flags), name_of(fid, flags), dlc_text(fid, flags, dlc),
                data_text(flags, dlc, frames.data[i].tobytes())))
            if state["selected"] == number:
                chosen = item
        chrono_tree.selection_set(chosen) if chosen else chrono_tree.selection_remove(chrono_tree.selection())
        chrono_bar.set(*((0, 1) if n <= rows else (top / n, (top + rows) / n)))
        show_detail()

    def position_now(frames: Frames, listed: FrameList) -> int:
        """An opened log: the last frame listed at the timeline's time, -1 if none"""
        if frames.live or view_time is None:
            return -1
        return listed.position(frames.start + frames.index_at(view_time) + 1) - 1

    def show_detail() -> None:
        frames: Frames | None = state["frames"]
        i = None if frames is None or state["selected"] is None else state["selected"] - frames.start
        if i is None or not 0 <= i < frames.n:
            detail["text"] = "Tria una trama per veure'n els senyals" if dbc[0] else ""
            return
        fid, flags, dlc = int(frames.id[i]), int(frames.flags[i]), int(frames.dlc[i])
        signals = decode(dbc[0], fid, flags, frames.data[i].tobytes()[:dlc])
        head = f"{frames.t[i]:.3f} s · {id_text(fid, flags)} {name_of(fid, flags)}"
        detail["text"] = head + ("" if not signals else ":   " + "   ".join(f"{s} = {v}" for s, v in signals))

    def scroll_to(top: int) -> None:
        """Puts the frame at this position of the list in the top row"""
        listed: FrameList | None = state["list"]
        if listed is None or not len(listed):
            return
        # Back at the bottom of a live list: follow the newest again
        state["follow"] = listed.frames.live and not state["paused"] and top >= len(listed) - state["rows"]
        state["first"] = listed.number(min(max(top, 0), len(listed) - 1))
        draw_chrono()

    def on_scrollbar(*args: str) -> None:
        if args[0] == "moveto":
            scroll_to(int(float(args[1]) * len(state["list"] or ())))
        else:
            step = state["rows"] if args[2] == "pages" else 1
            scroll_to(state.get("top", 0) + int(args[1]) * step)

    def on_wheel(event: tk.Event) -> str:
        scroll_to(state.get("top", 0) - 3 * round(event.delta / 120))
        return "break"

    def frame_at(event: tk.Event) -> int | None:
        """The frame under the mouse, counted from the start"""
        item = chrono_tree.identify_row(event.y)
        if state["list"] is None or not item or not chrono_tree.item(item, "values"):
            return None
        return state["list"].number(state["top"] + int(item))

    def on_pick(event: tk.Event) -> None:
        place_boxes()  # a column may have been dragged wider
        number = frame_at(event)
        if number is not None:
            state["selected"] = number
            draw_chrono()

    def on_double(event: tk.Event) -> None:
        """An opened log: the timeline, and so every page, goes to the frame"""
        number, frames = frame_at(event), state["frames"]
        if number is None or frames.live:
            return
        playback.seek(source.start + round(frames.t[number - frames.start] * 1000))
        state["time"] = view_time  # the list stays where it is
        draw_chrono()

    # Per ID
    def read_ids() -> None:
        frames: Frames | None = state["frames"]
        if frames is None:
            now_shown.update(rows={}, streams={})
            return
        last = None if frames.live else (frames.index_at(view_time) if view_time is not None else frames.n - 1)
        now = frames.now() if frames.live else (view_time or 0) / 1000
        now_shown.update(rows={row.key: row for row in frames.per_id(last)}, last=last, now=now, streams={})

    def streams_of(key: int) -> list[Stream]:
        if key not in now_shown["streams"]:
            now_shown["streams"][key] = state["frames"].streams(key, now_shown["last"], now_shown["now"])
        return now_shown["streams"][key]

    def line_of(key: int) -> Line:
        row: IdRow = now_shown["rows"][key]
        ms = lambda value: "" if value is None else f"{value:.{DECIMALS['cycle']}f}"
        cells = {"id": id_text(row.id, row.flags), "name": name_of(row.id, row.flags), "dlc": dlc_text(row.id, row.flags, row.dlc),
                 "cycle": ms(row.cycle_ms), "min": ms(row.min_ms), "max": ms(row.max_ms), "count": count_text(row.count)}
        wrong = expected_length(dbc[0], row.id, row.flags, row.dlc) is not None
        opens = dbc_message(dbc[0], row.id, row.flags) is not None
        size = size_of(row.flags, row.dlc)
        if not size:
            return Line(cells, [], data_text(row.flags, row.dlc, row.data), wrong, opens)
        newest = streams_of(key)[0]
        return Line(cells, [(f"{row.data[i]:02X}", newest.lit(0xFF << 8 * i, now_shown["now"])) for i in range(size)],
                    "", wrong, opens)

    def signals_of(key: int) -> list[tuple[str, str, float | None]]:
        row: IdRow = now_shown["rows"][key]
        return decode_streams(dbc[0], row.id, row.flags, streams_of(key), now_shown["now"])

    def draw_ids() -> None:
        id_list.show([row.key for row in filters[0].rows(list(now_shown["rows"].values()))])

    # Filters
    def apply_filter(*_: object) -> None:
        filters[0] = TraceFilter({column: var.get() for column, var in texts.items()}, name_of)
        for column, box in boxes:
            box.state(["invalid" if column in filters[0].wrong else "!invalid"])
        frames: Frames | None = state["frames"]
        state["list"] = FrameList(frames, filters[0]) if frames is not None else None
        if frames is not None and not frames.live:
            follow_timeline()
        draw()
        show_status(frames)

    def clear_filters() -> None:
        for var in texts.values():
            var.set("")

    def follow_timeline() -> None:
        """An opened log: brings the timeline's frame to the middle"""
        listed: FrameList = state["list"]
        state["time"] = view_time
        if len(listed):
            top = position_now(listed.frames, listed) - state["rows"] // 2
            state["first"] = listed.number(min(max(top, 0), len(listed) - 1))

    # Markers
    def add_mark() -> None:
        frames: Frames | None = state["frames"]
        if frames is None or source.marks is None or not traces_usable():
            return
        frames.collect()
        zero = frames.record_zero if frames.recording else None
        if not frames.live:
            source.marks.add((view_time or 0) - source.start)
        elif state["paused"]:
            # What's frozen on screen; from before the recording, it has no place in its file
            ms = state["paused_ms"]
            source.marks.add(ms, in_file=zero is not None and ms >= round(zero * 1000))
        else:
            if zero is not None:
                source.marks.set_zero(round(zero * 1000))
            source.marks.add(frames.end_ms())
        marks_changed()

    def marks_changed() -> None:
        show_marks()
        playback.redraw()

    def show_marks() -> None:
        marks: Marks | None = source.marks if state["frames"] is not None else None
        shown = [] if marks is None else [
            (f"{format_time(mark.ms)}", mark.name + ("" if mark.file is not None else " (sessió)")) for mark in marks.items]
        if shown == state["marks"]:
            return
        state["marks"] = shown
        marks_tree.delete(*marks_tree.get_children())
        for i, values in enumerate(shown):
            marks_tree.insert("", "end", iid=str(i), values=values)
        if shown:
            marks_frame.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        else:
            marks_frame.grid_forget()

    def mark_at(event: tk.Event) -> Mark | None:
        item = marks_tree.identify_row(event.y)
        return source.marks.items[int(item)] if item and source.marks is not None else None

    def go_to_mark(event: tk.Event) -> None:
        mark, frames, listed = mark_at(event), state["frames"], state["list"]
        if mark is None or frames is None:
            return
        if not frames.live:
            playback.seek(source.start + mark.ms)
            return
        mode.set("chrono")
        show_mode()
        if frames.n and len(listed):
            number = frames.start + max(0, frames.index_at(mark.ms))
            state["selected"] = number
            position = listed.position(number)
            scroll_to(position - state["rows"] // 2)
            state["follow"] = False

    def rename_mark(event: tk.Event) -> None:
        mark = mark_at(event)
        name = mark and simpledialog.askstring("Marca", "Nom de la marca:", initialvalue=mark.name, parent=parent_frame)
        if mark and name and name.strip():
            source.marks.rename(mark, name.strip())
            marks_changed()

    def remove_mark(_: tk.Event) -> None:
        chosen = marks_tree.selection()
        if chosen and source.marks is not None:
            source.marks.remove(source.marks.items[int(chosen[0])])
            marks_changed()

    def on_key(event: tk.Event) -> None:
        """M: a marker, from any Visualitzar page, but not while typing or with Ctrl"""
        kind = str(root.tk.call("winfo", "class", str(event.widget)))
        typing = kind in ("TEntry", "Entry", "Text", "TSpinbox") or (
            kind == "TCombobox" and str(event.widget.cget("state")) != "readonly")
        if not typing and not int(event.state) & 0x4 and notebook.winfo_viewable():
            add_mark()

    def show_mode() -> None:
        id_frame.grid_forget()
        chrono_frame.grid_forget()
        (id_frame if mode.get() == "id" else chrono_frame).grid(row=0, column=0, sticky="nsew")
        draw()

    def draw() -> None:
        (draw_ids if mode.get() == "id" else draw_chrono)()

    def load_dbc(path: str) -> None:
        try:
            dbc[0] = cantools.database.load_file(path)
        except Exception as e:
            dbc[0] = None
            dbc_label.configure(text=f"No s'ha pogut carregar {os.path.basename(path)}: {e}", bootstyle="danger")
            return
        dbc_label.configure(text=os.path.basename(path), bootstyle="default")
        # Names, signals and what each frame is compared with change
        if state["frames"] is not None:
            state["frames"].set_mux(mux_bits(dbc[0]))
        now_shown["streams"].clear()
        apply_filter()

    def choose_dbc() -> None:
        path = filedialog.askopenfilename(parent=parent_frame, filetypes=[("Base de dades CAN", "*.dbc")])
        if not path:
            return
        load_dbc(path)
        if dbc[0] is not None:
            try:
                write_json(settings_path(), {**read_settings(), "traces_dbc": path})
            except OSError as e:
                dbc_label.configure(text=f"{os.path.basename(path)} (no s'ha pogut desar per a la propera vegada: {e})")

    def pause() -> None:
        state["paused"] = not state["paused"]
        if state["paused"]:
            frames: Frames = state["frames"]
            frames.collect()
            read_ids()
            state["paused_ms"] = frames.end_ms()
            for key in now_shown["rows"]:
                streams_of(key)  # kept, as frames go on arriving
        pause_button["text"] = "Continua" if state["paused"] else "Pausa"
        state["follow"] = not state["paused"]
        draw()

    def clear() -> None:
        if state["frames"] is not None:
            state["frames"].clear()
            state["cleared"] = state["frames"].start
        state["selected"] = None
        read_ids()
        draw()

    def record() -> None:
        frames: Frames | None = state["frames"]
        if frames is None:
            return
        if frames.recording:
            stop_recording()
            return
        path = filedialog.asksaveasfilename(parent=parent_frame, filetypes=RECORD_TYPES, defaultextension=".trc")
        if not path:
            return
        try:
            frames.start_recording(path)
            source.marks.start_recording(path)
            state["record_name"] = os.path.basename(path)
        except Exception as e:
            frames.record_error = f"No s'ha pogut gravar a {os.path.basename(path)}: {e}"

    def show_status(frames: Frames | None) -> None:
        live = frames is not None and frames.live
        for button in (pause_button, clear_button, record_button):
            set_look(button, state="normal" if live else "disabled")
        set_look(mark_button, state="normal" if frames is not None else "disabled")
        columns = ROW_COLUMNS if mode.get() == "id" else FRAME_COLUMNS
        filtered = filters[0].active(columns)
        set_look(unfilter_button, state="normal" if any(var.get() for var in texts.values()) else "disabled")
        recording = live and frames.recording
        set_look(record_button, text="■ Atura" if recording else "● Grava")
        if frames is None:
            status.configure(text="", bootstyle="default")
            warning["text"] = ""
            return
        parts = [f"{count_text(frames.n)} trames"]
        if filtered and mode.get() == "id":
            parts = [f"{len(id_list.row_keys)} de {len(now_shown['rows'])} ID"]
        elif filtered:
            parts = [f"{count_text(len(state['list']))} de {parts[0]}"]
        if live and frames.start > state["cleared"]:
            parts[0] += f" (les {count_text(LIVE_LIMIT)} últimes)"
        if recording:
            parts.append(f"gravant {count_text(frames.recorded)} trames a {state.get('record_name', '')}")
        elif live and frames.recorded:
            parts.append(f"gravades {count_text(frames.recorded)} trames a {state.get('record_name', '')}")
        errors = [error for error in (frames.record_error, source.marks and source.marks.error) if error]
        status.configure(text=" · ".join(parts + errors), bootstyle="danger" if errors else "default")
        wrong = sum(expected_length(dbc[0], row.id, row.flags, row.dlc) is not None for row in now_shown["rows"].values())
        set_look(warning, text="" if not wrong else (
            "1 missatge no té la llargada del .dbc" if wrong == 1 else f"{wrong} missatges no tenen la llargada del .dbc"))

    def refresh() -> None:
        usable = traces_usable()
        frames = source.frames if usable else None
        if frames is not None:
            frames.collect()  # always, so a hidden tab doesn't pile them up
        if not usable and notebook.select() == str(parent_frame):
            notebook.select(0)
        tab_state = "normal" if usable else "disabled"
        if str(notebook.tab(parent_frame, "state")) != tab_state:  # set, it lays out the whole notebook
            notebook.tab(parent_frame, state=tab_state)
        if frames is not None and frames.recording and frames.record_zero is not None:
            source.marks.set_zero(round(frames.record_zero * 1000))
        elif frames is not None and frames.live and source.marks.file is not None:
            stop_recording()  # it couldn't go on, e.g. the disk is full
        if frames is not state["frames"]:
            # A new connection or file: times restart at zero
            state.update(frames=frames, first=0, selected=None, cleared=0, follow=frames is not None and frames.live,
                         paused=False, time=object())
            pause_button["text"] = "Pausa"
            if frames is not None:
                frames.set_mux(mux_bits(dbc[0]))
            read_ids()
            apply_filter()
            playback.redraw()
        show_marks()
        if not visible():
            return
        if not state["paused"]:
            read_ids()
            if frames is not None and not frames.live and view_time != state["time"]:
                follow_timeline()
            draw()
        show_status(frames)

    root = parent_frame.winfo_toplevel()
    for var in texts.values():
        var.trace_add("write", apply_filter)
    unfilter_button.configure(command=clear_filters)
    mark_button.configure(command=add_mark)
    marks_tree.bind("<ButtonRelease-1>", go_to_mark)
    marks_tree.bind("<Double-Button-1>", rename_mark)
    marks_tree.bind("<Delete>", remove_mark)
    for key in ("m", "M"):
        root.bind(f"<KeyPress-{key}>", on_key, add="+")
    dbc_button.configure(command=choose_dbc)
    pause_button.configure(command=pause)
    clear_button.configure(command=clear)
    record_button.configure(command=record)
    chrono_bar.configure(command=on_scrollbar)
    chrono_tree.bind("<Configure>", fit_rows)
    chrono_tree.bind("<MouseWheel>", on_wheel)
    chrono_tree.bind("<ButtonRelease-1>", on_pick)
    chrono_tree.bind("<Double-Button-1>", on_double)
    theme_listeners.append(style_trees)
    style_trees()
    saved = read_settings().get("traces_dbc")
    if isinstance(saved, str) and os.path.exists(saved):
        load_dbc(saved)
    show_mode()
    refresh()
    return refresh


def build_temperatures(parent_frame, signals):
    """Crea els elements visuals del Temperatures una sola vegada."""
    tempframe = ttk.Frame(parent_frame, padding=10, borderwidth=2, relief="ridge")
    tempframe.pack(pady=20)

    for signal in signals:
        ttk.Label(tempframe, text=signal).pack()

SDC_CLOSED, SDC_OPEN = "#2E9E44", "#D9363E"
# The relays at the end of the SDC, in parallel: name, real state, intended state
SDC_RELAYS = (("AIR+", "TpDIGsairp", "TpDIGiairp"), ("Precàrrega", "TpDIGspre", "TpDIGipre"), ("AIR−", "TpDIGsairn", "TpDIGiairn"))
SDC_RELAY_MESSAGE = "TSALGreen"


def build_sdc(parent_frame, signals: dict[str, dict[str, list[str]]]) -> Callable[[], None]:
    """The shutdown circuit: each SDC point as a switch, closed (1) or open (0),
    in the order the user sets, then the AIRs and precharge relay in parallel"""
    points = {signal: (board, message) for board, messages in signals.items()
              for message, names in messages.items() for signal in names if "SDC" in signal}
    has_relays = any(SDC_RELAY_MESSAGE in messages for messages in signals.values())
    order = resolve_order(read_settings().get("sdc_order"), list(points))
    state: dict = {"editing": False, "drag": None, "values": None, "slot": 100.0, "zoom": 1.0}
    LEFT, Y = 20, 190
    name_width = max((font.Font(font=("TkDefaultFont", -15)).measure(name) for name in points), default=0)

    bar = ttk.Frame(parent_frame)
    bar.pack(fill="x", padx=20, pady=(12, 0))
    edit_button = ttk.Button(bar, text="✎ Edita l'ordre", bootstyle="primary-outline", cursor="hand2", command=lambda: toggle())
    edit_button.pack(side="right")
    note = ttk.Label(bar, bootstyle="danger")
    note.pack(side="right", padx=10)
    box = tk.Canvas(parent_frame, height=380, highlightthickness=0)
    box.pack(fill="both", expand=True, padx=20, pady=10)

    def switch(x0: float, x1: float, y: float, value, c: dict[str, str]) -> None:
        """Wire from x0 to x1 with a switch in the middle: shut and green when
        closed, lifted and red when open, lifted and grey with no data"""
        colour = c["muted"] if value is None else SDC_CLOSED if value else SDC_OPEN
        cx = (x0 + x1) / 2
        box.create_line(x0, y, cx - 18, y, fill=c["strong"], width=2 * state["zoom"])
        box.create_line(cx + 18, y, x1, y, fill=c["strong"], width=2 * state["zoom"])
        for x in (cx - 18, cx + 18):
            box.create_oval(x - 3, y - 3, x + 3, y + 3, fill=colour, outline=colour)
        box.create_line(cx - 18, y, *((cx + 18, y) if value else (cx + 13, y - 18)), fill=colour, width=3 * state["zoom"])

    def draw() -> None:
        c = ink()
        box.delete("all")
        box.configure(background=c["bg"])
        if box.winfo_width() < 100:
            return  # not laid out yet
        # Everything is placed as if the circuit had its normal size, then enlarged
        # to fill a bigger window; never smaller than the rest of the app's text
        zoom = state["zoom"] = max(px(100) / 100, min(box.winfo_width() / 1780, box.winfo_height() / 380))
        width = box.winfo_width() / zoom
        values = state["values"] or {}
        small, normal, bold = (("TkDefaultFont", -round(size * zoom), *style) for size, *style in ((13,), (15,), (17, "bold")))
        for i, (text, colour) in enumerate((("Tancat (1)", SDC_CLOSED), ("Obert (0)", SDC_OPEN), ("Sense dades", c["muted"]))):
            x = LEFT + i * 130
            box.create_rectangle(x, 14, x + 12, 26, fill=colour, outline="")
            box.create_text(x + 18, 20, text=text, anchor="w", fill=c["fg"], font=normal)

        # shortcut: one row of points; wrap it if many more SDC points are ever added
        slot = state["slot"] = max(50, min(130, (width - LEFT - (300 if has_relays else 20)) / max(len(order), 1)))
        step = 34 if slot < name_width + 6 else 0  # every other name lower when they don't fit side by side
        for i, name in enumerate(order):
            x0 = LEFT + i * slot
            switch(x0, x0 + slot, Y, values.get(name), c)
            y = Y + step * (i % 2)
            box.create_text(x0 + slot / 2, y + 26, text=name, fill=c["fg"], font=normal)
            box.create_text(x0 + slot / 2, y + 42, text=points[name][0], fill=c["muted"], font=small)
            if state["editing"]:
                box.create_rectangle(x0 + 3, Y - 34, x0 + slot - 3, Y + 54 + step, outline=c["muted"], dash=(4, 3))

        if has_relays:
            end = LEFT + len(order) * slot
            split = end + 30
            rows = (Y - 100, Y, Y + 100)
            box.create_line(end, Y, split, Y, fill=c["strong"], width=2 * state["zoom"])
            box.create_line(split, rows[0], split, rows[-1], fill=c["strong"], width=2 * state["zoom"])
            warn = "#FFC107" if is_dark() else "#9A6700"
            for (label, real, intended), y in zip(SDC_RELAYS, rows):
                have, want = values.get(real), values.get(intended)
                switch(split, split + 90, y, have, c)
                box.create_text(split + 100, y - 9, text=label, anchor="w", fill=c["fg"], font=bold)
                box.create_text(split + 100, y + 10, anchor="w", fill=c["muted"], font=normal,
                                text="ordre: —" if want is None else f"ordre: {'tancat' if want else 'obert'}")
                if have is not None and want is not None and bool(have) != bool(want):
                    box.create_text(split + 100, y + 30, anchor="w", text="⚠ ordre ≠ estat", fill=warn, font=bold)
        box.scale("all", 0, 0, zoom, zoom)

    def gap_at(x: float) -> int:
        return min(max(round((x / state["zoom"] - LEFT) / state["slot"]), 0), len(order))

    def press(event: tk.Event) -> None:
        i = int((event.x / state["zoom"] - LEFT) // state["slot"])
        if state["editing"] and 0 <= i < len(order) and -55 < event.y / state["zoom"] - Y < 90:
            state["drag"] = order[i]

    def motion(event: tk.Event) -> None:
        if state["drag"]:
            box.delete("marker")
            x = LEFT + gap_at(event.x) * state["slot"]
            box.create_line(x, Y - 40, x, Y + 58, fill=ink()["primary"], width=3, tags="marker")
            box.scale("marker", 0, 0, state["zoom"], state["zoom"])

    def release(event: tk.Event) -> None:
        if state["drag"]:
            order[:] = reordered(order, state["drag"], gap_at(event.x))
            state["drag"] = None
            draw()

    def toggle() -> None:
        if state["editing"]:
            try:
                write_json(settings_path(), {**read_settings(), "sdc_order": order})
                note["text"] = ""
            except OSError as err:
                note["text"] = f"No s'ha pogut desar l'ordre: {err}"
        state["editing"] = editing = not state["editing"]
        edit_button.configure(text="✓ Fet" if editing else "✎ Edita l'ordre", bootstyle="primary" if editing else "primary-outline")
        box.configure(cursor="fleur" if editing else "")
        draw()

    def refresh() -> None:
        """The latest value of each point and relay at the time shown"""
        if not parent_frame.winfo_ismapped():
            return  # drawn when the page is shown
        phase = get_phase(view_time) or Phase.I
        messages = {message for _, message in points.values()} | ({SDC_RELAY_MESSAGE} if has_relays else set())
        values = {name: value for message in messages for name, (value, _) in get_latest_state(phase, message, view_time).items()}
        if values != state["values"]:
            state["values"] = values
            if not state["drag"]:
                draw()

    box.bind("<Configure>", lambda event: draw())
    box.bind("<ButtonPress-1>", press)
    box.bind("<B1-Motion>", motion)
    box.bind("<ButtonRelease-1>", release)
    theme_listeners.append(draw)
    parent_frame.bind("<Map>", lambda _: refresh(), add="+")
    return refresh


def build_schema_choice(parent_frame, in_use: str) -> None:
    """Fitxer de senyals: the JSON the data is decoded with, from the next start"""
    box = ttk.Labelframe(parent_frame, text="Fitxer de senyals (JSON)", padding=(12, 6))
    box.pack(fill="x", padx=20, pady=(0, 12), anchor="nw")
    choice = ttk.Combobox(box, state="readonly", width=30, values=sorted(p.name for p in Path().glob("*.json")))
    choice.set(in_use)
    choice.pack(side="left")
    note = ttk.Label(box, wraplength=700)  # beside it, to fit the smallest window
    note.pack(side="left", padx=10)

    saved = in_use

    def choose(_) -> None:
        nonlocal saved
        name = choice.get()
        try:
            check_schema(name)
            write_json(settings_path(), {**read_settings(), "schema": name})
        except (OSError, ValueError) as err:
            choice.set(saved)
            note.configure(text=f"No es pot fer servir {name}: {err}", bootstyle="danger")
            return
        saved = name
        note.configure(text="" if name == in_use else f"{name} es farà servir quan tornis a obrir l'aplicació.",
                       bootstyle="default")

    choice.bind("<<ComboboxSelected>>", choose)


def build_appearance(parent_frame) -> None:
    """Aparença: light or dark, applied at once and kept for the next start"""
    box = ttk.Labelframe(parent_frame, text="Mode", padding=12)
    box.pack(anchor="nw", padx=20, pady=20)
    mode = tk.StringVar(value="dark" if is_dark() else "light")
    note = ttk.Label(box, bootstyle="danger", wraplength=400)

    def choose() -> None:
        apply_theme(mode.get() == "dark")
        try:
            write_json(settings_path(), {**read_settings(), "theme": mode.get()})
            note["text"] = ""
        except OSError as err:
            note["text"] = f"No s'ha pogut desar per a la propera vegada: {err}"

    for value, text in (("light", "☀  Clar"), ("dark", "🌙  Fosc")):
        ttk.Radiobutton(box, text=text, value=value, variable=mode, command=choose, cursor="hand2").pack(anchor="w", pady=3)
    note.pack(anchor="w", pady=(6, 0))


STATE_NAMES = {"ok": "OK", "warning": "Avís", "error": "Error"}
RULE_BUTTONS = ("=", "≠", "<", "≤", ">", "≥", "i", "o", "(", ")")
RULE_MARKS = {"wrong": "⚠", "edited": "✎", "set": "✓", "none": "—"}
MAX_VALUE_ROWS = 32  # signals with names for more values than these get conditions instead
SignalKey = tuple[str, str]  # message, signal


@dataclass
class RuleRow:
    """A row of the rules table: a condition and its state in each phase"""

    text: str
    states: list[str]  # in the order of Phase


def has_value_rows(signal: Signal) -> bool:
    """Whether its table has a row per value, instead of conditions to write"""
    if signal.Length > 1 and not (signal.Choices and 1 << signal.Length <= MAX_VALUE_ROWS):
        return False
    # One edited by hand may have other conditions
    return signal.Viewer.Limits is None or [saved_text(text) for text in signal.Viewer.Limits.i] == value_conditions(signal)


def value_conditions(signal: Signal) -> list[str]:
    domain = signal.domain()
    return [f"= {number_text(domain.value(raw))}" for raw in range(domain.raw_min, domain.raw_max + 1)]


def rows_of(signal: Signal) -> list[RuleRow]:
    limits = signal.Viewer.Limits
    if limits is None:
        return [RuleRow(shown_text(text), ["ok"] * len(Phase)) for text in value_conditions(signal)] if has_value_rows(signal) else []
    return [RuleRow(shown_text(text), [getattr(limits, phase.name.lower())[text] for phase in Phase]) for text in limits.i]


def limits_of(rows: list[RuleRow]) -> ModeLimits | None:
    """Raises RuleError if a condition can't be read"""
    if not rows:
        return None
    return ModeLimits.model_validate(
        {phase.name.lower(): {saved_text(row.text): row.states[i] for row in rows} for i, phase in enumerate(Phase)})


def build_rules(parent_frame, signals: dict[str, dict[str, list[str]]], path: str) -> None:
    """Editar fitxers: the state of each signal's values in each phase, kept in the
    signals file. Nothing is written until Desa, which saves every signal edited."""
    schema = unwrap(get_schema())
    edited: dict[SignalKey, list[RuleRow]] = {}  # the signals changed and not saved
    wrong: set[SignalKey] = set()  # those edited that can't be saved
    shown: list[SignalKey] = []  # the signal in the table, if any
    refreshers: list[Callable[[], None]] = []  # update the open table after a change
    clipboard: list[tuple[SignalKey, list[RuleRow]]] = []  # the signal copied, if any
    before_paste: dict[SignalKey, list[RuleRow]] = {}  # what the last paste replaced, while it can be undone

    def signal_of(key: SignalKey) -> Signal:
        return schema.Messages[key[0]].Signals[key[1]]

    def rows_for(key: SignalKey) -> list[RuleRow]:
        return edited[key] if key in edited else rows_of(signal_of(key))

    top = ttk.Frame(parent_frame, padding=(10, 8))
    top.pack(fill="x")
    ttk.Label(top, text=path, font=("TkDefaultFont", 10, "bold")).pack(side="left")
    status = ttk.Label(top)
    status.pack(side="left", padx=12)
    save_button = ttk.Button(top, text="Desa", bootstyle="primary", cursor="hand2", command=lambda: save())
    save_button.pack(side="right")
    discard_button = ttk.Button(top, text="Descarta", bootstyle="secondary-outline", cursor="hand2", command=lambda: discard())
    discard_button.pack(side="right", padx=6)

    # Signals, with how each one's rules are
    left = ttk.Frame(parent_frame, padding=(10, 0, 0, 10))
    left.pack(side="left", fill="y")
    search = search_entry(left)
    ttk.Label(left, text="✓ amb regles   — sense   ✎ canviat   ⚠ per corregir", bootstyle="secondary",
              font=("TkDefaultFont", 8)).pack(side="bottom", anchor="w", pady=(4, 0))
    ttk.Label(left, text="Ctrl+C copia   Ctrl+V enganxa   Ctrl+Z desfà", bootstyle="secondary",
              font=("TkDefaultFont", 8)).pack(side="bottom", anchor="w")
    note = ttk.Label(left, wraplength=px(300), justify="left")  # what copying or pasting did
    note.pack(side="bottom", anchor="w", pady=(4, 0))
    tree = ttk.Treeview(left, columns=("rules",), selectmode="extended")
    tree.heading("#0", text="Senyal", anchor="w")
    tree.heading("rules", text="Regles", anchor="center")
    tree.column("#0", width=px(230))
    tree.column("rules", width=px(60), anchor="center", stretch=False)
    tree_scroll = ttk.Scrollbar(left, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=tree_scroll.set)
    tree.pack(side="left", fill="y", expand=True)
    tree_scroll.pack(side="left", fill="y")
    keys: dict[str, SignalKey] = {}  # tree row -> signal

    right = ttk.Frame(parent_frame, padding=(10, 0, 10, 10))
    right.pack(side="left", fill="both", expand=True)

    def mark(key: SignalKey) -> str:
        if key in wrong:
            return RULE_MARKS["wrong"]
        if key in edited:
            return RULE_MARKS["edited"]
        return RULE_MARKS["set" if signal_of(key).Viewer.Limits is not None else "none"]

    def populate(*_: object) -> None:
        tree.delete(*tree.get_children())
        keys.clear()
        query = search.get().strip().lower()
        for node, messages in signals.items():
            node_id = None
            for message, names in messages.items():
                matching = [n for n in names if query in n.lower() or query in message.lower() or query in node.lower()]
                if not matching:
                    continue
                if node_id is None:
                    node_id = tree.insert("", "end", text=node, open=bool(query))
                message_id = tree.insert(node_id, "end", text=message, open=bool(query))
                for name in matching:
                    keys[tree.insert(message_id, "end", text=name, values=(mark((message, name)),))] = (message, name)

    def show_status(error: str = "") -> None:
        if error:
            status.configure(text=error, bootstyle="danger")
        elif wrong:
            names = ", ".join(sorted(name for _, name in wrong))
            status.configure(text=f"Per corregir abans de desar: {short(names)}", bootstyle="danger")
        elif edited:
            status.configure(text=f"{len(edited)} {'senyal canviat' if len(edited) == 1 else 'senyals canviats'}, sense desar", bootstyle="default")
        else:
            status.configure(text="", bootstyle="default")
        save_button.configure(state="normal" if edited and not wrong else "disabled")
        discard_button.configure(state="normal" if edited else "disabled")
        for item, key in keys.items():
            if tree.set(item, "rules") != mark(key):
                tree.set(item, "rules", mark(key))

    def store(key: SignalKey, rows: list[RuleRow]) -> None:
        """Keeps the rows as an edit, unless they're the same as in the file"""
        before_paste.clear()
        signal = signal_of(key)
        found, missing = problems([row.text for row in rows], signal.domain())
        bad = bool(missing) or any(found)
        wrong.discard(key)
        if bad:
            wrong.add(key)
        saved = rows_of(signal)
        same = not bad and limits_of(rows) == limits_of(saved)
        if same:
            edited.pop(key, None)
        else:
            edited[key] = rows
        show_status()

    def show(key: SignalKey) -> None:
        for child in right.winfo_children():
            child.destroy()
        refreshers.clear()
        shown[:] = [key]
        build_table(key, rows_for(key))

    def build_table(key: SignalKey, rows: list[RuleRow]) -> None:
        signal = signal_of(key)
        by_value = has_value_rows(signal)
        domain = signal.domain()

        head = ttk.Frame(right)
        head.pack(fill="x", pady=(0, 6))
        ttk.Label(head, text=key[1], font=("TkDefaultFont", 12, "bold")).pack(side="left")
        ends = sorted((domain.value(domain.raw_min), domain.value(domain.raw_max)))
        about = [key[0], f"de {number_text(ends[0])} a {number_text(ends[1])} {signal.Unit}".strip()]
        ttk.Label(head, text=" · ".join(about), bootstyle="secondary").pack(side="left", padx=8)

        if not by_value:
            bar = ttk.Frame(right)
            bar.pack(fill="x", pady=(0, 6))
            for text in RULE_BUTTONS:
                ttk.Button(bar, text=text, width=3, bootstyle="secondary-outline", cursor="hand2", takefocus=False,
                           command=lambda text=text: insert(text)).pack(side="left", padx=(0, 4))
            under = ttk.Frame(right)  # before the table, so a long one never pushes it out
            under.pack(side="bottom", fill="x", pady=(6, 0))
            ttk.Button(under, text="+ Afegeix un valor", bootstyle="primary-outline", cursor="hand2",
                       command=lambda: add()).pack(side="left")
            missing_label = ttk.Label(under, bootstyle="danger", wraplength=px(600), justify="left")
            missing_label.pack(side="left", padx=10)
        scroll = scrolled(right)
        scroll.pack(fill="both", expand=True)
        table = ttk.Frame(scroll)
        table.pack(fill="x")
        table.columnconfigure(0, weight=3, minsize=px(230))
        for column in range(1, len(Phase) + 1):
            table.columnconfigure(column, weight=2, minsize=px(120), uniform="phase")
        ttk.Label(table, text="Valor", font=BAR_FONT).grid(row=0, column=0, sticky="nw", padx=3)
        lines: list[tk.Canvas] = []
        for i, phase in enumerate(Phase):
            title = ttk.Frame(table)
            title.grid(row=0, column=i + 1, sticky="ew", padx=3, pady=(0, 6))
            ttk.Label(title, text=PHASE_NAMES[phase], font=BAR_FONT).pack(anchor="w")
            if not by_value:
                line = tk.Canvas(title, width=40, height=px(50), highlightthickness=0, background=ttk.Style().colors.bg)
                line.pack(fill="x")
                line.bind("<Configure>", lambda _: draw_lines())
                lines.append(line)

        entries: list[ttk.Entry] = []
        messages: list[ttk.Label] = []
        last: list[ttk.Entry] = []  # the box being written in, where the buttons insert

        def changed() -> None:
            store(key, rows)
            for refresh in refreshers:
                refresh()

        def state_button(row: RuleRow, i: int, grid_row: int) -> None:
            """A cell: its state, chosen from a menu"""
            button = tk.Menubutton(table, relief="flat", borderwidth=0, cursor="hand2", takefocus=True, padx=8, pady=5, anchor="w")
            menu = tk.Menu(button, tearoff=0)

            def choose(state: str) -> None:
                row.states[i] = state
                paint()
                changed()

            def paint() -> None:
                colour = STATE_COLOURS[STATES[row.states[i]]]
                button.configure(text=f"{STATE_NAMES[row.states[i]]}  ▾", background=colour, foreground="black",
                                 activebackground=colour, activeforeground="black", highlightthickness=1,
                                 highlightbackground=ttk.Style().colors.bg, highlightcolor=ink()["fg"])

            for state, name in STATE_NAMES.items():
                menu.add_command(label=name, command=lambda state=state: choose(state))
            button.configure(menu=menu)
            paint()
            button.grid(row=grid_row, column=i + 1, sticky="new", padx=3, pady=2)

        def add_row(number: int, row: RuleRow) -> None:
            cell = ttk.Frame(table)
            cell.grid(row=number + 1, column=0, sticky="ew", padx=3, pady=2)
            if by_value:
                value = parse(row.text).numbers[0]
                name = signal.choice_labels().get(value)
                ttk.Label(cell, text=f"{number_text(value)} · {name}" if name else number_text(value)).pack(anchor="w", pady=4)
            else:
                line = ttk.Frame(cell)
                line.pack(fill="x")
                text = tk.StringVar(value=row.text)
                entry = ttk.Entry(line, textvariable=text)
                ttk.Button(line, text="×", width=2, bootstyle="secondary-outline", cursor="hand2",
                           command=lambda: remove(row)).pack(side="right", padx=(3, 0))
                entry.pack(side="left", fill="x", expand=True)

                def write(*_: object) -> None:
                    row.text = text.get()
                    changed()

                text.trace_add("write", write)
                entry.bind("<FocusIn>", lambda _: last.__setitem__(slice(None), [entry]), add="+")
                message = ttk.Label(cell, bootstyle="danger", wraplength=px(300), justify="left")
                entries.append(entry)
                messages.append(message)
            for i in range(len(Phase)):
                state_button(row, i, number + 1)

        for number, row in enumerate(rows):
            add_row(number, row)

        def check() -> None:
            """What is wrong, under each condition, and the values without a state"""
            found, missing = problems([row.text for row in rows], domain)
            for message, why in zip(messages, found):
                if why:
                    message.configure(text=why)
                    message.pack(anchor="w")
                else:
                    message.pack_forget()
            missing_label["text"] = f"Falten valors: {';  '.join(map(shown_text, missing))}" if missing else ""

        def draw_lines() -> None:
            """The state of the values around the conditions' numbers, on the same
            scale in every phase"""
            found, _ = problems([row.text for row in rows], domain)
            good = [row for row, why in zip(rows, found) if not why or why.startswith(OVERLAP)]
            numbers = sorted({n for row in good for n in parse(row.text).numbers})
            for i, line in enumerate(lines):
                c = ink()
                line.delete("all")
                line.configure(background=c["bg"])
                width, height = line.winfo_width(), px(16)
                line.create_rectangle(0, 2, width - 1, 2 + height, fill=c["off"], outline=c["muted"])
                if not numbers:
                    continue
                margin = ((numbers[-1] - numbers[0]) or abs(numbers[0]) or 1) * 0.25
                low, high = numbers[0] - margin, numbers[-1] + margin

                def x(value: float) -> float:
                    return (value - low) / (high - low) * width

                # The first of two equal conditions counts, as when it's loaded
                limits: dict[str, str] = {}
                for row in good:
                    limits.setdefault(row.text, row.states[i])
                for a, b, state in stretches(limits, low, high):
                    if state is not None:
                        thin = 2 if a == b else 0  # a single value: a mark that can be seen
                        line.create_rectangle(x(a) - thin, 2, x(b) + thin, 2 + height, fill=STATE_COLOURS[STATES[state]], outline="")
                line.create_rectangle(0, 2, width - 1, 2 + height, outline=c["muted"])
                # The numbers on two levels, leaving out those that don't fit
                ends = [-1.0, -1.0]
                for number in numbers:
                    text = line.create_text(x(number), 0, text=number_text(number), anchor="n", fill=c["fg"], font=("TkDefaultFont", 8))
                    x0, _, x1, tall = line.bbox(text)
                    shift = max(0, -x0) - max(0, x1 - width)
                    level = next((n for n, end in enumerate(ends) if x0 + shift > end + 2), None)
                    if level is None:
                        line.delete(text)
                        continue
                    ends[level] = x1 + shift
                    line.move(text, shift, 4 + height + level * tall)

        def insert(text: str) -> None:
            if not last or not last[0].winfo_exists():
                if not entries:
                    return
                last[:] = [entries[-1]]
            entry = last[0]
            if entry.selection_present():
                entry.delete("sel.first", "sel.last")
            before = entry.get()[:entry.index("insert")]
            space = " " if before and before[-1] not in " (" and text != ")" else ""
            entry.insert("insert", space + text + ("" if text in "()" else " "))
            entry.focus_set()

        def remove(row: RuleRow) -> None:
            rows[:] = [other for other in rows if other is not row]
            store(key, rows)
            show_again()

        def add() -> None:
            _, missing = problems([row.text for row in rows], domain)
            rows.append(RuleRow(shown_text(missing[0]) if missing else "", ["ok"] * len(Phase)))
            store(key, rows)
            show_again()

        def show_again() -> None:
            for child in right.winfo_children():
                child.destroy()
            refreshers.clear()
            build_table(key, rows)

        if not by_value:
            refreshers.extend([check, draw_lines])
            check()
            if rows and not rows[-1].text:
                entries[-1].focus_set()

    def selected() -> list[SignalKey]:
        """The signals selected, with those under the messages and boards selected"""
        found: list[SignalKey] = []
        items = list(tree.selection())
        while items:
            item = items.pop(0)
            if item in keys:
                found.append(keys[item])
            items[:0] = tree.get_children(item)
        return list(dict.fromkeys(found))

    def copy(_: tk.Event) -> str:
        chosen = selected()
        if len(chosen) != 1:
            note["text"] = "Tria un sol senyal per copiar"
            return "break"
        key = chosen[0]
        if key in wrong:
            note["text"] = f"Corregeix {key[1]} abans de copiar-lo"
        elif not rows_for(key) or (key not in edited and signal_of(key).Viewer.Limits is None):
            note["text"] = f"{key[1]} no té regles"
        else:
            clipboard[:] = [(key, [RuleRow(row.text, list(row.states)) for row in rows_for(key)])]
            note["text"] = f"Copiat: {key[1]}"
        return "break"

    def same_table(a: Signal, b: Signal) -> bool:
        if has_value_rows(a) and has_value_rows(b):
            return value_conditions(a) == value_conditions(b)
        return has_value_rows(a) == has_value_rows(b)

    def paste(_: tk.Event) -> str:
        if not clipboard:
            note["text"] = "Primer copia un senyal amb Ctrl+C"
            return "break"
        source, rows = clipboard[0]
        chosen = [key for key in selected() if key != source]
        targets = [key for key in chosen if same_table(signal_of(source), signal_of(key))]
        replaced = {key: rows_for(key) for key in targets}
        for key in targets:
            store(key, [RuleRow(row.text, list(row.states)) for row in rows])
        if targets:
            before_paste.update(replaced)  # after store(), which forgets the previous paste
        skipped = len(chosen) - len(targets)
        done = f"Enganxat a {len(targets)} {'senyal' if len(targets) == 1 else 'senyals'}" if targets else "No s'ha enganxat"
        if skipped:
            done += f" · {skipped} {'omès' if skipped == 1 else 'omesos'}: taula diferent"
        note["text"] = done if chosen else "Tria els senyals on enganxar"
        if shown and shown[0] in targets:
            show(shown[0])
        return "break"

    def undo(_: tk.Event) -> str:
        replaced = dict(before_paste)
        for key, rows in replaced.items():
            store(key, rows)
        note["text"] = "Desfet" if replaced else "No hi ha res per desfer"
        if shown and shown[0] in replaced:
            show(shown[0])
        return "break"

    def save() -> bool:
        """Whether it could be saved"""
        new = {key: limits_of(rows) for key, rows in edited.items()}
        try:
            save_limits(path, new)
        except (OSError, ValueError) as err:
            show_status(f"No s'ha pogut desar: {err}")
            return False
        for key, limits in new.items():
            signal_of(key).Viewer.Limits = limits  # used by every page from its next refresh
        edited.clear()
        before_paste.clear()
        show_status()
        return True

    def discard() -> None:
        if not messagebox.askyesno("Descarta", "Vols descartar tots els canvis sense desar?", parent=parent_frame):
            return
        edited.clear()
        before_paste.clear()
        wrong.clear()
        show_status()
        if shown:
            show(shown[0])

    def confirm_close() -> bool:
        if not edited:
            return True
        if wrong:
            return messagebox.askokcancel("Regles", "Hi ha regles per corregir, i no es poden desar. Vols tancar i perdre els canvis?",
                                          parent=parent_frame)
        answer = messagebox.askyesnocancel("Regles", f"Vols desar els canvis de les regles a {path}?", parent=parent_frame)
        return False if answer is None else (save() if answer else True)

    def on_select(_: tk.Event) -> None:
        # The last one clicked, when there are several
        key = keys.get(tree.focus()) if tree.focus() in tree.selection() else None
        if key is not None and [key] != shown:
            show(key)

    def recolour() -> None:
        if shown:
            show(shown[0])

    ttk.Label(right, text="Tria un senyal per veure o canviar les seves regles.", bootstyle="secondary").pack(anchor="w", pady=20)
    tree.bind("<<TreeviewSelect>>", on_select)
    # Tk's own names for Ctrl+C, V and Z, or Cmd on macOS
    for event, action in (("<<Copy>>", copy), ("<<Paste>>", paste), ("<<Undo>>", undo)):
        tree.bind(event, action)
    search.trace_add("write", populate)
    theme_listeners.append(recolour)
    closing_checks.append(confirm_close)
    populate()
    show_status()


def create_app():
    dark = read_settings().get("theme") == "dark"
    root = ttk.Window(themename=THEME_BASES[DARK_THEME if dark else LIGHT_THEME][0], iconphoto=str(ICONS_DIR / "app.png"))
    register_themes()
    apply_theme(dark)
    root.title("CANEM Viewer")
    width, height = min(px(1860), root.winfo_screenwidth() - 20), min(px(1045), root.winfo_screenheight() - 100)
    root.geometry(f"{width}x{height}")
    # Smaller than this, the signal tree in Gràfics and the last source in Font de dades get cut off
    root.minsize(min(px(1280), width), min(px(720), height))
    root.maxsize(10000, 10000)  # Tk's own limit is the main screen, which may be smaller than a second one
    # Lays out the whole page before painting: Tk would repaint it after each nested frame
    root.bind("<Configure>", lambda event: root.update_idletasks() if event.widget is root else None, add="+")

    ttk.Style().configure("TButton", focusthickness=0)

    # Carrega de dades
    schema_path = chosen_schema()
    dict_signals = signals_by_board(unwrap(get_schema(schema_path)))

    # Estructura de navegació
    mainmenu = {
        "Visualitzar": ("Traffic light", "Gràfics", "BMS", "SDC", "Dinàmica", "Temperatures", "Traces"),
        "Configuració": ("Font de dades", "Aparença", "Editar fitxers"),
    }

    primary_notebook = ttk.Notebook(root, padding=0)
    primary_notebook.pack(fill="both", expand=True, padx=10, pady=10)
    # The data being shown, in the corner next to the menus
    source_label = ttk.Label(root, font=("TkDefaultFont", 10, "bold"))
    source_label.place(relx=1.0, x=-20, y=14, anchor="ne")

    # Construcció dinàmica del menú i submenús
    for menu_title, submenus in mainmenu.items():
        primary_frame = ttk.Frame(primary_notebook)
        primary_notebook.add(primary_frame, text=menu_title)
        if menu_title == "Visualitzar":
            # Packed before the tabs, so it stays under every page of the menu
            refresh_bottom_bar = build_bottom_bar(primary_frame)

        secondary_notebook = ttk.Notebook(primary_frame)
        secondary_notebook.pack(fill="both", expand=True, padx=5, pady=5)

        for sub_title in submenus:
            sub_frame = ttk.Frame(secondary_notebook)
            secondary_notebook.add(sub_frame, text=sub_title)

            # Assignem el contingut específic directament en crear la pestanya
            if sub_title == "Traffic light":
                refresh_trafficlight = build_trafficlight(sub_frame, dict_signals)
            if sub_title == "Gràfics":
                refresh_grafics = build_grafics(sub_frame, dict_signals)
            if sub_title == "SDC":
                refresh_sdc = build_sdc(sub_frame, dict_signals)
            if sub_title == "Font de dades":
                build_sources(sub_frame)
                build_schema_choice(sub_frame, schema_path)
            if sub_title == "Aparença":
                build_appearance(sub_frame)
            if sub_title == "Editar fitxers":
                build_rules(sub_frame, dict_signals, schema_path)
            if sub_title == "Temperatures":
                build_temperatures(sub_frame, dict_signals)
            if sub_title == "Traces":
                refresh_traces = build_traces(sub_frame)

    def refresh_pages() -> None:
        refresh_bottom_bar()
        refresh_trafficlight()
        refresh_grafics()
        refresh_sdc()
        refresh_traces()

    def show_source() -> None:
        source_label["text"] = source.label()
        refresh_pages()

    # One timer for the whole app: it stores what the adapter received, moves
    # the timeline on while playing, then every page shows the time reached
    def tick() -> None:
        for ticker in source.tickers:
            try:
                ticker()
            except Exception as e:
                print(f"Error: {e}")
        try:
            refresh_pages()
        except Exception as e:
            print(f"Error: {e}")
        root.after(POLL_MS, tick)

    source.listeners.append(show_source)
    show_source()
    tick()
    return root


if __name__ == "__main__":
    app = create_app()
    app.mainloop()