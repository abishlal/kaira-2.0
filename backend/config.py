"""Paths, environment and user settings (stored in SQLite, cached in memory)."""

import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from db import DB

DATA_DIR = Path(os.environ.get("KAIRA_DATA", "./data"))
WORKSPACE = Path(os.environ.get("KAIRA_WORKSPACE", "../workspace"))
MODELS_URL = os.environ.get("MODELS_URL", "http://localhost:9000")
STATIC_DIR = Path(os.environ.get("KAIRA_STATIC", "./static"))
DESK_SOCKET = os.environ.get("DESK_SOCKET", "")  # the socket file of the desk (see desk/); empty = no Friday
MODEL = os.environ.get("KAIRA_MODEL") or "haiku"
# Claude Code flag: leave out the connectors of the user's claude.ai account (Gmail, Docs and so on)
OWN_TOOLS_ONLY = {"strict-mcp-config": None}

DATA_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACE.mkdir(parents=True, exist_ok=True)
BACKUP_DIR = DATA_DIR / "backups"
PERSONA_FILE = Path(os.environ.get("KAIRA_PERSONA") or WORKSPACE / "CLAUDE.md")   # packed into the image for a server

DEFAULTS = {
    "user_name": os.environ.get("KAIRA_USER_NAME", ""),
    "voice": os.environ.get("TTS_VOICE", "en_US-ryan-medium"),
    "speed": 1.05,
    "barge_in": True,
}
_TYPES = {
    "user_name": lambda v: str(v).strip()[:40],
    "voice": lambda v: str(v)[:40],
    "speed": lambda v: min(max(float(v), 0.6), 1.6),
    "barge_in": bool,
}

_lock = threading.Lock()
_db: "DB | None" = None
_settings: dict | None = None


def init(db: "DB") -> None:
    """Attach the settings store."""
    global _db, _settings
    _db, _settings = db, None


def _stored() -> dict:
    return (_db.get_kv("settings", {}) if _db else {}) or {}


def get_settings() -> dict:
    global _settings
    with _lock:
        if _settings is None:
            _settings = {**DEFAULTS, **{k: v for k, v in _stored().items() if k in DEFAULTS}}
            _settings["voice"] = DEFAULTS["voice"]  # one voice is built in (TTS_VOICE); drop older saved choices
        return dict(_settings)


def update_settings(patch: dict) -> dict:
    current = get_settings()
    for key, value in patch.items():
        if key not in _TYPES:
            continue
        try:
            current[key] = _TYPES[key](value)
        except (TypeError, ValueError):
            continue
    global _settings
    with _lock:
        if _db:
            _db.set_kv("settings", {**_stored(), **current})  # settings of an older Kaira stay in there, for the way back
        _settings = current
    return dict(current)
