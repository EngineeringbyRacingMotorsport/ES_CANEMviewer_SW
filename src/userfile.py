"""
Files each user keeps in their app-data folder (derived signals, dashboards),
read and written so that a crash or a file that can't be read never loses what
was in it.
"""

import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")


## The user's folder for the app's files
def app_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "CANEMviewer"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "CANEMviewer"
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "canemviewer"


## The file's contents through `parse` (`empty` if there's no file), or None and
## a warning if it can't be read or parsed, after moving it aside. `parse` raises
## ValueError, KeyError or TypeError for contents it can't use. Raises OSError if
## the file can't be moved aside, so it's never written over. `what` names the
## contents in the messages, e.g. "els senyals derivats".
def read_json(path: Path, parse: Callable[[Any], T], empty: T, what: str) -> tuple[T | None, str | None]:
    if not path.exists():
        return empty, None
    try:
        return parse(json.loads(path.read_text(encoding="utf-8"))), None
    except (OSError, ValueError, KeyError, TypeError):
        backup = path.with_name(path.name + ".bak")
        try:
            os.replace(path, backup)
        except OSError as err:
            raise OSError(f"No s'han pogut llegir {what} de {path}, ni apartar el fitxer ({err}).") from None
        return None, (f"No s'han pogut llegir {what} de {path}. "
                      f"El fitxer s'ha desat com a {backup} i es comença sense cap.")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written aside first, so a crash never leaves half a file
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(f.name, path)
    except OSError:
        os.remove(f.name)
        raise
