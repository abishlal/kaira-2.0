"""Paths, environment and user settings (persisted to /data/settings.json)."""

import json
import os
import threading
from pathlib import Path

DATA_DIR = Path(os.environ.get("KAIRA_DATA", "./data"))
WORKSPACE = Path(os.environ.get("KAIRA_WORKSPACE", "../workspace"))
MODELS_URL = os.environ.get("MODELS_URL", "http://localhost:9000")
STATIC_DIR = Path(os.environ.get("KAIRA_STATIC", "./static"))
WAKE_WORD = os.environ.get("KAIRA_WAKE_WORD", "hey_jarvis")

DATA_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACE.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = DATA_DIR / "settings.json"
MEMORY_FILE = WORKSPACE / "memory.md"
PERSONA_FILE = WORKSPACE / "CLAUDE.md"

DEFAULTS = {
    "mode": "wake",          # wake | handsfree | ptt
    "voice": "af_heart",
    "speed": 1.05,
    "barge_in": True,
    "city": os.environ.get("KAIRA_CITY", ""),
    "model": os.environ.get("KAIRA_MODEL", "haiku"),
    "wake_threshold": 0.5,
    "user_name": os.environ.get("KAIRA_USER_NAME", ""),
}

_TYPES = {
    "mode": lambda v: v if v in ("wake", "handsfree", "ptt") else None,
    "voice": lambda v: str(v)[:40],
    "speed": lambda v: min(max(float(v), 0.6), 1.6),
    "barge_in": bool,
    "city": lambda v: str(v).strip()[:80],
    "model": lambda v: v if v in ("haiku", "sonnet", "opus") else None,
    "wake_threshold": lambda v: min(max(float(v), 0.2), 0.95),
    "user_name": lambda v: str(v).strip()[:40],
}

_lock = threading.Lock()
_settings: dict | None = None


def get_settings() -> dict:
    global _settings
    with _lock:
        if _settings is None:
            stored = {}
            if SETTINGS_FILE.exists():
                try:
                    stored = json.loads(SETTINGS_FILE.read_text("utf-8"))
                except (OSError, ValueError):
                    stored = {}
            _settings = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}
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
        _settings = current
        SETTINGS_FILE.write_text(json.dumps(current, indent=2), "utf-8")
    return dict(current)
