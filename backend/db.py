"""SQLite storage: conversation history, reminders, long-term memory facts and settings."""

import difflib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

FACT_CATEGORIES = ("identity", "work", "preferences", "people", "routines", "other")


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", " ".join(text.lower().split()))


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
                    id INTEGER PRIMARY KEY, ts REAL NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY, created REAL NOT NULL, text TEXT NOT NULL,
                    due TEXT, done INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY, text TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'other',
                    source TEXT NOT NULL DEFAULT 'conversation', created REAL NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                """
            )
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(reminders)")}
            if "notified" not in cols:  # added with reminder alerts
                self._conn.execute("ALTER TABLE reminders ADD COLUMN notified INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # ---------- key/value (settings, flags) ----------
    def get_kv(self, key: str, default=None):
        rows = self._rows("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_kv(self, key: str, value) -> None:
        self._exec("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (key, json.dumps(value)))

    # ---------- messages ----------
    def add_message(self, role: str, text: str) -> None:
        self._exec("INSERT INTO messages (ts, role, text) VALUES (?, ?, ?)", (time.time(), role, text))

    def recent_messages(self, limit: int = 40) -> list[dict]:
        rows = self._rows("SELECT id, ts, role, text FROM messages ORDER BY id DESC LIMIT ?", (limit,))
        return list(reversed(rows))

    def clear_messages(self) -> None:
        self._exec("DELETE FROM messages")

    # ---------- reminders ----------
    def add_reminder(self, text: str, due: str | None) -> int:
        cur = self._exec("INSERT INTO reminders (created, text, due) VALUES (?, ?, ?)", (time.time(), text, due))
        return int(cur.lastrowid)

    def list_reminders(self, include_done: bool = False) -> list[dict]:
        where = "" if include_done else "WHERE done = 0"
        return self._rows(f"SELECT id, text, due, done FROM reminders {where} ORDER BY COALESCE(due, '9999'), id")

    def complete_reminder(self, rid: int) -> bool:
        return self._exec("UPDATE reminders SET done = 1 WHERE id = ? AND done = 0", (rid,)).rowcount > 0

    def due_reminders(self, now_iso: str) -> list[dict]:
        """Open reminders whose due time has passed and whose alert hasn't been confirmed yet."""
        return self._rows(
            "SELECT id, text, due FROM reminders WHERE done = 0 AND notified = 0 AND due IS NOT NULL AND due <= ?"
            " ORDER BY due",
            (now_iso,),
        )

    def mark_notified(self, rid: int) -> None:
        self._exec("UPDATE reminders SET notified = 1 WHERE id = ?", (rid,))

    def snooze_reminder(self, rid: int, due_iso: str) -> bool:
        return self._exec(
            "UPDATE reminders SET due = ?, notified = 0 WHERE id = ? AND done = 0", (due_iso, rid)
        ).rowcount > 0

    def delete_reminder(self, rid: int) -> bool:
        return self._exec("DELETE FROM reminders WHERE id = ?", (rid,)).rowcount > 0

    # ---------- long-term memory ----------
    def list_facts(self) -> list[dict]:
        return self._rows(
            "SELECT id, text, category, source, created, updated FROM facts ORDER BY category, updated DESC"
        )

    def get_fact(self, fid: int) -> dict | None:
        rows = self._rows("SELECT id, text, category, source, created, updated FROM facts WHERE id = ?", (fid,))
        return rows[0] if rows else None

    def add_fact(self, text: str, category: str = "other", source: str = "conversation") -> int:
        now = time.time()
        cur = self._exec(
            "INSERT INTO facts (text, category, source, created, updated) VALUES (?, ?, ?, ?, ?)",
            (text.strip(), category if category in FACT_CATEGORIES else "other", source, now, now),
        )
        return int(cur.lastrowid)

    def update_fact(self, fid: int, text: str | None = None, category: str | None = None) -> bool:
        fact = self.get_fact(fid)
        if not fact:
            return False
        new_text = text.strip() if text and text.strip() else fact["text"]
        new_cat = category if category in FACT_CATEGORIES else fact["category"]
        self._exec("UPDATE facts SET text = ?, category = ?, updated = ? WHERE id = ?",
                   (new_text, new_cat, time.time(), fid))
        return True

    def delete_fact(self, fid: int) -> bool:
        return self._exec("DELETE FROM facts WHERE id = ?", (fid,)).rowcount > 0

    def similar_facts(self, text: str, threshold: float = 0.5) -> list[tuple[float, dict]]:
        """Facts whose wording is close to `text`, best match first."""
        target = _normalize(text)
        scored = []
        for fact in self.list_facts():
            ratio = difflib.SequenceMatcher(None, target, _normalize(fact["text"])).ratio()
            if ratio >= threshold:
                scored.append((round(ratio, 2), fact))
        return sorted(scored, key=lambda s: -s[0])

    def search_facts(self, query: str, limit: int = 10) -> list[dict]:
        words = [w for w in _normalize(query).split() if len(w) > 2]
        if not words:
            return self.list_facts()[:limit]
        scored = []
        for fact in self.list_facts():
            hay = _normalize(fact["text"] + " " + fact["category"])
            hits = sum(1 for w in words if w in hay)
            if hits:
                scored.append((hits, fact))
        return [f for _, f in sorted(scored, key=lambda s: -s[0])[:limit]]

    # ---------- maintenance ----------
    def backup_to(self, dest: Path) -> None:
        """Consistent online copy, safe while Kaira keeps writing."""
        target = sqlite3.connect(dest)
        try:
            with self._lock:
                self._conn.backup(target)
        finally:
            target.close()
