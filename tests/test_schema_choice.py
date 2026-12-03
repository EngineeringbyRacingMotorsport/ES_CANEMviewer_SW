"""
Checks which signals file the app starts with: the one chosen in the settings,
or the default when it can't be used.

Run from the project root: python -m tests.test_schema_choice
"""

import json
import os
import tempfile
from pathlib import Path
from src.gui import SCHEMA_PATH, check_schema, chosen_schema


def test_chosen_schema(folder: Path) -> None:
    settings = folder / "settings.json"
    os.environ["CANEM_SETTINGS"] = str(settings)
    # Valid, but without the signals the app always shows
    small = folder / "small.json"
    small.write_text('{"FormatVersion": 1, "Messages": {}}', encoding="utf-8")

    assert chosen_schema() == SCHEMA_PATH  # nothing chosen yet
    for chosen, used in (("EM06CAN.json", "EM06CAN.json"), ("gone.json", SCHEMA_PATH), (str(small), SCHEMA_PATH), (5, SCHEMA_PATH)):
        settings.write_text(json.dumps({"schema": chosen}), encoding="utf-8")
        assert chosen_schema() == used, chosen


if __name__ == "__main__":
    for path in Path().glob("*.json"):
        check_schema(str(path))
    with tempfile.TemporaryDirectory() as folder:
        test_chosen_schema(Path(folder))
    print("OK")
