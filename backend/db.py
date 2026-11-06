"""SQLite storage for conversation history and reminders."""

import sqlite3
import threading
import time
from pathlib import Path


class DB:
    def __init__(self, path: Path):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, ts REAL NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY, created REAL NOT NULL, text TEXT NOT NULL,
                    due TEXT, done INTEGER NOT NULL DEFAULT 0
                );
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

    # messages
    def add_message(self, role: str, text: str) -> None:
        self._exec("INSERT INTO messages (ts, role, text) VALUES (?, ?, ?)", (time.time(), role, text))

    def recent_messages(self, limit: int = 40) -> list[dict]:
        rows = self._rows("SELECT id, ts, role, text FROM messages ORDER BY id DESC LIMIT ?", (limit,))
        return list(reversed(rows))

    def clear_messages(self) -> None:
        self._exec("DELETE FROM messages")

    # reminders
    def add_reminder(self, text: str, due: str | None) -> int:
        cur = self._exec("INSERT INTO reminders (created, text, due) VALUES (?, ?, ?)", (time.time(), text, due))
        return int(cur.lastrowid)

    def list_reminders(self, include_done: bool = False) -> list[dict]:
        where = "" if include_done else "WHERE done = 0"
        return self._rows(f"SELECT id, text, due, done FROM reminders {where} ORDER BY COALESCE(due, '9999'), id")

    def complete_reminder(self, rid: int) -> bool:
        return self._exec("UPDATE reminders SET done = 1 WHERE id = ? AND done = 0", (rid,)).rowcount > 0

    def due_reminders(self, now_iso: str) -> list[dict]:
        """Open reminders whose due time has passed and that haven't been announced yet."""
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
