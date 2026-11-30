"""Search settings (settings.json). Read fresh for every search, so edits apply without restarting the app."""
from __future__ import annotations

import json
from pathlib import Path

SETTINGS_FILE = Path(__file__).resolve().parent / "settings.json"


def load() -> dict:
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
