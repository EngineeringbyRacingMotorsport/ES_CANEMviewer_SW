"""Markers of the Traces tab: moments with a name, kept in a small file next to
the recording they were made on."""

from .userfile import write_json
from dataclasses import dataclass
from pathlib import Path
import json


@dataclass(eq=False)
class MarkFile:
    """The markers' file of a recording"""

    path: Path
    zero_ms: int | None = 0  # the recording's first frame, on the app's zero; None until it comes
    readable: bool = True  # a file that can't be read is never overwritten


def mark_path(recording: str) -> Path:
    return Path(recording + ".marques.json")


@dataclass(eq=False)
class Mark:
    ms: int
    name: str
    file: MarkFile | None  # None: only for this session


class Marks:
    """The markers of a connection or of an opened log, by time"""

    def __init__(self) -> None:
        self.items: list[Mark] = []
        self.file: MarkFile | None = None  # where new ones go
        self.error: str | None = None
        self._made = 0  # for the names

    ## An opened log: reads its markers
    @classmethod
    def of_log(cls, recording: str) -> "Marks":
        marks = cls()
        marks.file = MarkFile(mark_path(recording))
        try:
            data = json.loads(marks.file.path.read_text(encoding="utf-8"))
            if data["version"] != 1:
                raise ValueError(f"versió {data['version']}")
            marks.items = sorted((Mark(int(m["ms"]), str(m["name"]), marks.file) for m in data["marks"]), key=lambda m: m.ms)
            marks._made = len(marks.items)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            marks.items = []
            marks.file.readable = False
            marks.error = f"No s'han pogut llegir les marques de {marks.file.path.name}, i les noves no s'hi desaran: {e}"
        return marks

    ## A recording starts: any markers of a file it replaces go with it
    def start_recording(self, recording: str) -> None:
        self.file = MarkFile(mark_path(recording), None)
        self.error = None
        try:
            self.file.path.unlink(missing_ok=True)
        except OSError as e:
            self.error = f"No s'han pogut treure les marques anteriors: {e}"

    def stop_recording(self) -> None:
        self.file = None

    ## The recording's first frame has come: its markers can be placed on it
    def set_zero(self, zero_ms: int) -> None:
        if self.file is not None and self.file.zero_ms is None:
            self.file.zero_ms = zero_ms
            if any(mark.file is self.file for mark in self.items):
                self._save(self.file)

    def add(self, ms: int, in_file: bool = True) -> Mark:
        self._made += 1
        mark = Mark(ms, f"Marca {self._made}", self.file if in_file else None)
        self.items.append(mark)
        self.items.sort(key=lambda m: m.ms)
        self._save(mark.file)
        return mark

    def rename(self, mark: Mark, name: str) -> None:
        mark.name = name
        self._save(mark.file)

    def remove(self, mark: Mark) -> None:
        self.items.remove(mark)
        self._save(mark.file)

    def _save(self, file: MarkFile | None) -> None:
        if file is None or not file.readable or file.zero_ms is None:
            return
        zero = file.zero_ms
        try:
            write_json(file.path, {
                "version": 1,
                "marks": [{"ms": max(0, m.ms - zero), "name": m.name} for m in self.items if m.file is file],
            })
            self.error = None
        except OSError as e:
            self.error = f"No s'han pogut desar les marques: {e}"
