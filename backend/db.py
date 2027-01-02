"""SQLite storage: the conversation, what Kaira remembers about the user, and the settings.

A database from before 2027 can also hold tables for reminders and notes. They are left as they are, so that the older Kaira on the
branch feat/agents can still use them.
"""

import difflib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

KEEP_MESSAGES = 200


def _normalize(text: str) -> str:
    return " ".join(re.sub(r"[.,;:!?'\"()-]+", "", text.lower()).split())


def same_words(one: str, other: str) -> bool:
    return _normalize(one) == _normalize(other)


class DB:
    def __init__(self, path: Path):
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, ts REAL NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
                    private INTEGER NOT NULL DEFAULT 0   -- 1: an old answer about the user's mail, which Claude must not see
                );
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY, text TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'other',
                    source TEXT NOT NULL DEFAULT 'conversation', created REAL NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                """
            )
            if "private" not in {r[1] for r in self._conn.execute("PRAGMA table_info(messages)")}:   # a very old database
                self._conn.execute("ALTER TABLE messages ADD COLUMN private INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()
        self.trim_messages()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # ---------- key/value (settings) ----------
    def get_kv(self, key: str, default=None):
        rows = self._rows("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_kv(self, key: str, value) -> None:
        self._exec("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (key, json.dumps(value)))

    # ---------- the conversation ----------
    def add_message(self, role: str, text: str) -> None:
        self._exec("INSERT INTO messages (ts, role, text) VALUES (?, ?, ?)", (time.time(), role, text))
        self.trim_messages()

    def recent_messages(self, limit: int = 40) -> list[dict]:
        rows = self._rows("SELECT id, ts, role, text FROM messages WHERE private = 0 ORDER BY id DESC LIMIT ?", (limit,))
        return list(reversed(rows))

    def trim_messages(self, keep: int = KEEP_MESSAGES) -> None:
        """Older lines are of no use to anyone: after a restart Kaira knows the last 40, and her page shows as many."""
        self._exec("DELETE FROM messages WHERE id <= (SELECT id FROM messages ORDER BY id DESC LIMIT 1 OFFSET ?)", (keep,))

    def clear_messages(self) -> None:
        self._exec("DELETE FROM messages")

    # ---------- what she remembers ----------
    def list_facts(self) -> list[dict]:
        return self._rows("SELECT id, text, created, updated FROM facts ORDER BY id")

    def get_fact(self, fid: int) -> dict | None:
        rows = self._rows("SELECT id, text, created, updated FROM facts WHERE id = ?", (fid,))
        return rows[0] if rows else None

    def add_fact(self, text: str) -> int:
        now = time.time()
        return int(self._exec("INSERT INTO facts (text, created, updated) VALUES (?, ?, ?)", (text, now, now)).lastrowid)

    def update_fact(self, fid: int, text: str) -> bool:
        return self._exec("UPDATE facts SET text = ?, updated = ? WHERE id = ?", (text, time.time(), fid)).rowcount > 0

    def delete_fact(self, fid: int) -> bool:
        return self._exec("DELETE FROM facts WHERE id = ?", (fid,)).rowcount > 0

    def clear_facts(self) -> None:
        self._exec("DELETE FROM facts")

    def similar_facts(self, text: str, threshold: float) -> list[tuple[float, dict]]:
        """Facts whose wording is close to `text`, best match first."""
        target = _normalize(text)
        scored = [(difflib.SequenceMatcher(None, target, _normalize(fact["text"])).ratio(), fact) for fact in self.list_facts()]
        return sorted([s for s in scored if s[0] >= threshold], key=lambda s: -s[0])

    # ---------- maintenance ----------
    def backup_to(self, dest: Path) -> None:
        """Consistent online copy, safe while Kaira keeps writing."""
        target = sqlite3.connect(dest)
        try:
            with self._lock:
                self._conn.backup(target)
        finally:
            target.close()
