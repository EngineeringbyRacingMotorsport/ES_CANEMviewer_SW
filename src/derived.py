"""
Derived signals: formulas saved with a name, such as `Pbat = iVout * iIout`,
picked from the Gràfics tree like real signals. Each user has their own, in a
file in their app-data folder.
"""

import json
import os
import sys
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from .formula import Formula, FormulaError, check_name, names_used, resolve
from .schema import Schema

FILE_VERSION = 1


@dataclass(frozen=True)
class Derived:
    name: str
    formula: str
    unit: str = ""


## The user's derived signals file. CANEM_DERIVATS points elsewhere, e.g. to try
## the app without touching the real one.
def default_path() -> Path:
    if override := os.environ.get("CANEM_DERIVATS"):
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "CANEMviewer" / "derivats.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "CANEMviewer" / "derivats.json"
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "canemviewer" / "derivats.json"


class DerivedStore:
    """The user's derived signals, kept in step with their file"""

    def __init__(self, path: Path, schema: Schema) -> None:
        self.path = path
        self.schema = schema
        self._items: dict[str, Derived] = {}
        # Called after every change with (old name, new name): (None, new) when
        # added, (old, None) when deleted
        self.listeners: list[Callable[[str | None, str | None], None]] = []

    def load(self) -> str | None:
        """Reads the file. Returns a warning to show the user, if it couldn't be
        read: it's then moved aside, never overwritten. If it can't even be moved
        aside, nothing is saved until it can be read."""
        try:
            items, warning = self._read()
        except OSError as err:
            self._items = {}
            return f"{err} No es desarà cap senyal derivat fins que es pugui llegir."
        self._items = items if items is not None else {}
        return warning

    def items(self) -> list[Derived]:
        return sorted(self._items.values(), key=lambda d: d.name.lower())

    def get(self, name: str) -> Derived | None:
        return self._items.get(name)

    def resolve(self, text: str) -> Formula:
        return resolve(text, self.schema, self._definitions(self._items))

    def error(self, name: str) -> str | None:
        """Why a saved derived signal can't be drawn, None if it can"""
        try:
            self.resolve(self._items[name].formula)
        except FormulaError as err:
            return str(err)
        return None

    def dependents(self, name: str) -> list[str]:
        return self._dependents(self._items, name)

    def save(self, item: Derived, old_name: str | None = None) -> str | None:
        """Adds `item`, or replaces `old_name` with it. Raises FormulaError if it
        can't be saved, OSError if the file can't be read or written. Returns a
        warning to show, if the file had to be moved aside first."""
        items, warning = self._latest()
        check_name(item.name, self.schema, (n for n in items if n != old_name))
        if old_name is not None and old_name != item.name:
            if users := self._dependents(items, old_name):
                raise FormulaError(f"No es pot canviar el nom de {old_name}: el fan servir {', '.join(users)}")
        items.pop(old_name or item.name, None)
        items[item.name] = item
        resolve(item.formula, self.schema, self._definitions(items))
        self._write(items)
        self._notify(old_name, item.name)
        return warning

    def delete(self, name: str) -> str | None:
        """Like save()"""
        items, warning = self._latest()
        if users := self._dependents(items, name):
            raise FormulaError(f"No es pot esborrar {name}: el fan servir {', '.join(users)}")
        items.pop(name, None)
        self._write(items)
        self._notify(name, None)
        return warning

    def _notify(self, old: str | None, new: str | None) -> None:
        for listener in list(self.listeners):
            listener(old, new)

    @staticmethod
    def _definitions(items: dict[str, Derived]) -> dict[str, str]:
        return {name: item.formula for name, item in items.items()}

    @staticmethod
    def _dependents(items: dict[str, Derived], name: str) -> list[str]:
        users = []
        for other in sorted(items.values(), key=lambda d: d.name.lower()):
            try:
                if other.name != name and name in names_used(other.formula):
                    users.append(other.name)
            except FormulaError:
                pass
        return users

    def _latest(self) -> tuple[dict[str, Derived], str | None]:
        """What the file holds now, as another copy of the app may have changed
        it; or, if it had to be moved aside, what this copy holds, with the
        warning. Raises OSError if it can't be read nor moved aside."""
        items, warning = self._read()
        return dict(items if items is not None else self._items), warning

    def _read(self) -> tuple[dict[str, Derived] | None, str | None]:
        """The file's derived signals ({} if there's no file), or None and a
        warning if it can't be read, after moving it aside. Raises OSError if it
        can't be moved aside, so it's never written over."""
        if not self.path.exists():
            return {}, None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != FILE_VERSION:
                raise ValueError("unknown format")
            items = {}
            for entry in data["derived"]:
                item = Derived(entry["name"], entry["formula"], entry.get("unit", ""))
                if not all(isinstance(v, str) for v in (item.name, item.formula, item.unit)):
                    raise ValueError("not text")
                items[item.name] = item
            return items, None
        except (OSError, ValueError, KeyError, TypeError):
            backup = self.path.with_name(self.path.name + ".bak")
            try:
                os.replace(self.path, backup)
            except OSError as err:
                raise OSError(f"No s'han pogut llegir els senyals derivats de {self.path}, "
                              f"ni apartar el fitxer ({err}).") from None
            return None, (f"No s'han pogut llegir els senyals derivats de {self.path}. "
                          f"El fitxer s'ha desat com a {backup} i es comença sense cap.")

    def _write(self, items: dict[str, Derived]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": FILE_VERSION, "derived": [asdict(d) for d in sorted(items.values(), key=lambda d: d.name.lower())]}
        # Written aside first, so a crash never leaves half a file
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, suffix=".tmp", delete=False) as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.replace(f.name, self.path)
        except OSError:
            os.remove(f.name)
            raise
        self._items = items
