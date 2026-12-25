"""Paths, environment and user settings (stored in SQLite, cached in memory)."""

import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from db import DB

log = logging.getLogger("kaira.config")

DATA_DIR = Path(os.environ.get("KAIRA_DATA", "./data"))
WORKSPACE = Path(os.environ.get("KAIRA_WORKSPACE", "../workspace"))
MODELS_URL = os.environ.get("MODELS_URL", "http://localhost:9000")
STATIC_DIR = Path(os.environ.get("KAIRA_STATIC", "./static"))
WAKE_WORD = os.environ.get("KAIRA_WAKE_WORD", "hey_jarvis")

DATA_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACE.mkdir(parents=True, exist_ok=True)
BACKUP_DIR = DATA_DIR / "backups"
LEGACY_SETTINGS_FILE = DATA_DIR / "settings.json"
LEGACY_MEMORY_FILE = WORKSPACE / "memory.md"
PERSONA_FILE = WORKSPACE / "CLAUDE.md"

DEFAULTS = {
    "mode": "wake",          # wake | handsfree | ptt
    "voice": os.environ.get("TTS_VOICE", "en_US-ryan-medium"),
    "speed": 1.05,
    "barge_in": True,
    "city": os.environ.get("KAIRA_CITY", ""),
    "model": os.environ.get("KAIRA_MODEL", "haiku"),
    "wake_threshold": 0.5,
    "user_name": os.environ.get("KAIRA_USER_NAME", ""),
    "briefing_enabled": True,
    "briefing_time": "07:30",
    "briefing_days": [0, 1, 2, 3, 4, 5, 6],  # Monday = 0
}


def _hhmm(v) -> str | None:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(v).strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def _weekdays(v) -> list[int] | None:
    if not isinstance(v, list):
        return None
    return sorted({int(d) for d in v if 0 <= int(d) <= 6})

_TYPES = {
    "mode": lambda v: v if v in ("wake", "handsfree", "ptt") else None,
    "voice": lambda v: str(v)[:40],
    "speed": lambda v: min(max(float(v), 0.6), 1.6),
    "barge_in": bool,
    "city": lambda v: str(v).strip()[:80],
    "model": lambda v: v if v in ("haiku", "sonnet", "opus") else None,
    "wake_threshold": lambda v: min(max(float(v), 0.2), 0.95),
    "user_name": lambda v: str(v).strip()[:40],
    "briefing_enabled": bool,
    "briefing_time": _hhmm,
    "briefing_days": _weekdays,
}

_lock = threading.Lock()
_db: "DB | None" = None
_settings: dict | None = None


def init(db: "DB") -> None:
    """Attach the settings store and run one-time imports from the old file-based storage."""
    global _db, _settings
    _db, _settings = db, None
    _import_legacy_settings(db)
    _import_legacy_memory(db)


def get_settings() -> dict:
    global _settings
    with _lock:
        if _settings is None:
            stored = (_db.get_kv("settings", {}) if _db else {}) or {}
            _settings = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}
            _settings["voice"] = DEFAULTS["voice"]  # one voice is built in (TTS_VOICE); drop older saved choices
        return dict(_settings)


def update_settings(patch: dict) -> dict:
    current = get_settings()
    for key, value in patch.items():
        if key not in _TYPES:
            continue
        try:
            coerced = _TYPES[key](value)
        except (TypeError, ValueError):
            continue
        if coerced is not None:
            current[key] = coerced
    global _settings
    with _lock:
        if _db:
            _db.set_kv("settings", current)  # single atomic SQLite write
        _settings = current
    return dict(current)


def _import_legacy_settings(db: "DB") -> None:
    if not LEGACY_SETTINGS_FILE.exists() or db.get_kv("settings") is not None:
        return
    try:
        stored = json.loads(LEGACY_SETTINGS_FILE.read_text("utf-8"))
        db.set_kv("settings", {k: v for k, v in stored.items() if k in DEFAULTS})
        LEGACY_SETTINGS_FILE.rename(LEGACY_SETTINGS_FILE.with_suffix(".json.imported"))
        log.info("imported settings.json into the database")
    except (OSError, ValueError) as e:
        log.warning("could not import settings.json: %s", e)


def _import_legacy_memory(db: "DB") -> None:
    if not LEGACY_MEMORY_FILE.exists() or db.get_kv("memory_imported"):
        return
    count = 0
    for line in LEGACY_MEMORY_FILE.read_text("utf-8").splitlines():
        fact = line.strip().lstrip("-*").strip()
        if fact and not db.similar_facts(fact, threshold=0.9):
            db.add_fact(fact, "other", source="import")
            count += 1
    db.set_kv("memory_imported", True)
    try:
        LEGACY_MEMORY_FILE.rename(LEGACY_MEMORY_FILE.with_name("memory.md.imported"))
    except OSError as e:
        log.warning("imported memory.md but could not rename it: %s", e)
    log.info("imported %d facts from memory.md", count)
