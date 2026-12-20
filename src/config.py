"""
config.py
---------
Laedt config/settings.json und stellt Pfade bereit.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "config" / "settings.json"
SONGS_DIR = ROOT / "songs"
STATE_PATH = ROOT / "config" / "published.json"
OUTPUT_DIR = ROOT / "assets" / "output"


def load_settings() -> dict:
    return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))


def resolve(path_str: str) -> Path:
    """Relative Pfade aus settings.json beziehen sich auf das Repo."""
    p = Path(path_str)
    return p if p.is_absolute() else ROOT / p
