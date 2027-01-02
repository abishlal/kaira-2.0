"""What the desk remembers: jobs, questions to the user, and a log. SQLite, saved to disk before anything happens.

A database from 2026 can hold more: tables for connected apps, and columns for pictures and builds. They are left as they are."""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,          -- made by Kaira, so handing a job over twice gives one job
    agent TEXT NOT NULL, text TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    turn INTEGER NOT NULL DEFAULT 0,   -- counts how often the agent got it; an old turn can no longer change anything
    tries INTEGER NOT NULL DEFAULT 0,  -- how often the agent stopped in the middle, without getting further
    answer TEXT,
    told TEXT NOT NULL DEFAULT '',     -- how the user heard the end: voice, telegram or user (they stopped it)
    created REAL NOT NULL, changed REAL NOT NULL, handed REAL);
CREATE TABLE IF NOT EXISTS asks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job INTEGER NOT NULL REFERENCES jobs(id),
    token TEXT NOT NULL UNIQUE,        -- what the buttons carry
    sure TEXT UNIQUE,                  -- the second button of a risky action, made by the first press
    action TEXT NOT NULL, params TEXT NOT NULL,
    before TEXT NOT NULL,              -- the facts the question was based on
    title TEXT NOT NULL, effect TEXT NOT NULL, fallback TEXT NOT NULL, risky INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,         -- of the four lines above and the details
    why TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', urgent INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'waiting', result TEXT,
    created REAL NOT NULL, expires REAL NOT NULL, decided REAL,
    message INTEGER, shown TEXT, settled INTEGER NOT NULL DEFAULT 0,   -- the card on Telegram, see bot.py
    old_message INTEGER, prompt INTEGER);
CREATE TABLE IF NOT EXISTS steps (      -- of a plan that the user said yes to, see plans.py
    id INTEGER PRIMARY KEY AUTOINCREMENT, ask INTEGER NOT NULL REFERENCES asks(id), n INTEGER NOT NULL,
    action TEXT NOT NULL, params TEXT NOT NULL, before TEXT NOT NULL, title TEXT NOT NULL,
    only_if TEXT NOT NULL, judged INTEGER NOT NULL DEFAULT 0,      -- what the agent has to find true first, and whether it did
    pause INTEGER NOT NULL, due REAL,                              -- seconds before it, and when that's over
    state TEXT NOT NULL DEFAULT 'todo', result TEXT, changed REAL NOT NULL, UNIQUE (ask, n));
CREATE VIEW IF NOT EXISTS changes AS   -- everything that was asked for, one by one, no matter whether it was part of a plan
    SELECT id AS ask, job, action, params, before, title, state, result, created, COALESCE(decided, created) AS at FROM asks WHERE action!='plan'
    UNION ALL SELECT asks.id, job, steps.action, steps.params, steps.before, steps.title, steps.state, steps.result, created, changed
    FROM steps JOIN asks ON asks.id=steps.ask;
CREATE TABLE IF NOT EXISTS memories (   -- what an agent keeps in mind, see memory.py
    id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
    words TEXT NOT NULL, job INTEGER,              -- the user's words that it comes from
    instead_of TEXT NOT NULL DEFAULT '',           -- the numbers of older lines
    state TEXT NOT NULL DEFAULT 'on',              -- on, replaced, forgotten or undone
    token TEXT NOT NULL UNIQUE, message INTEGER, settled INTEGER NOT NULL DEFAULT 0,   -- the message about it, and its button
    created REAL NOT NULL, used REAL, regular TEXT);   -- when the desk should begin something by itself, if the line is about that
CREATE TABLE IF NOT EXISTS links (      -- what the user sent, see movies.py. The address is deleted when it isn't needed any more
    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, site TEXT NOT NULL, file TEXT NOT NULL, forwarded INTEGER NOT NULL DEFAULT 0,
    key TEXT NOT NULL UNIQUE, created REAL NOT NULL,                   -- its name on the second server
    found TEXT NOT NULL DEFAULT '', looked REAL NOT NULL DEFAULT 0,    -- what is behind it, and since when that's known
    movie TEXT NOT NULL DEFAULT '', about TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '');   -- ready, short, asked, dropped or stopped
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ask INTEGER NOT NULL REFERENCES asks(id),
    text TEXT NOT NULL, answer TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, job INTEGER, ask INTEGER,
    event TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notices (   -- short news for the user on Telegram, without buttons
    id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, created REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
    key TEXT);                         -- made by Kaira, so that she can't say the same thing twice
CREATE TABLE IF NOT EXISTS letters (   -- what the user wrote to Kaira on Telegram
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE,   -- so a message that Telegram sends twice counts once
    text TEXT NOT NULL, quoted TEXT NOT NULL DEFAULT '',              -- the message that they replied to
    forwarded INTEGER NOT NULL DEFAULT 0,                             -- somebody else's words
    state TEXT NOT NULL DEFAULT 'new',                                -- new, taken, answered or lost
    warned INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, changed REAL NOT NULL);
"""
# Columns that came later. A desk that is already in use gets them at its next start.
ADDED = [("asks", "details", "TEXT NOT NULL DEFAULT ''"),   # more lines on the card, word for word
         ("asks", "begins", "REAL"),                            # a plan for later: not before this time
         ("asks", "because", "TEXT NOT NULL DEFAULT ''"),       # what the agent remembered when it made this plan
         ("asks", "think", "INTEGER NOT NULL DEFAULT 0"),       # the agent wants to look afterwards whether it helped
         ("asks", "always", "INTEGER NOT NULL DEFAULT 0"),      # 1: the user may allow it once and for all. 2: they did, so it needed no press. 3: and took it back
         ("asks", "head", "TEXT NOT NULL DEFAULT ''"), ("asks", "yes", "TEXT NOT NULL DEFAULT 'Yes'"), ("asks", "no", "TEXT NOT NULL DEFAULT 'No'"),   # its own words
         ("questions", "sent", "INTEGER NOT NULL DEFAULT 0"),   # didn't fit on the card, so it went out as its own message
         ("asks", "why_sent", "INTEGER NOT NULL DEFAULT 0"), ("asks", "note_sent", "INTEGER NOT NULL DEFAULT 0"),
         ("jobs", "owed", "INTEGER NOT NULL DEFAULT 0"),   # its end goes to Telegram at once, also if Kaira says it too
         ("jobs", "follow", "INTEGER NOT NULL DEFAULT 0"),   # Kaira keeps the user posted: 0 no, 1 yes, 2 it's over
         ("jobs", "greet", "TEXT NOT NULL DEFAULT ''"),      # the user's name
         ("jobs", "said", "TEXT NOT NULL DEFAULT ''"),       # what they said to Kaira, word for word
         ("jobs", "chat", "INTEGER NOT NULL DEFAULT 0"),     # they asked for it on Telegram
         ("jobs", "chain", "INTEGER NOT NULL DEFAULT 0"),    # how many jobs Kaira added by herself since the user's words
         ("jobs", "own", "INTEGER NOT NULL DEFAULT 0"),      # the desk itself wanted it, like the weekly report
         ("jobs", "topic", "TEXT NOT NULL DEFAULT ''"),      # what a job of the desk's own is about: trouble, updates or images
         ("jobs", "facts", "TEXT NOT NULL DEFAULT ''"),      # what the user hears if the agent can't say it better. Empty: they know it
         ("jobs", "due", "REAL"),                            # ...and when they hear it at the latest
         ("jobs", "quiet", "INTEGER NOT NULL DEFAULT 0"),    # the agent found nothing in it that the user has to hear
         ("jobs", "only", "TEXT"),                           # the few changes that it may ask for. Empty: all of the agent's
         ("jobs", "live", "INTEGER"), ("jobs", "live_shown", "TEXT"),   # her message about it
         ("memories", "regular", "TEXT"), ("notices", "key", "TEXT")]


class Store:
    def __init__(self, path: Path | str):
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")  # a finished save survives a power cut
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        for table, column, kind in ADDED:
            if column not in [c["name"] for c in self.all(f"PRAGMA table_info({table})")]:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._depth = 0

    @contextmanager
    def together(self):
        """Everything inside is saved, or nothing is. Never await in here."""
        if self._depth == 0:
            self._db.execute("BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield
        except BaseException:
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("ROLLBACK")
            raise
        self._depth -= 1
        if self._depth == 0:
            self._db.execute("COMMIT")

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self._db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def insert(self, table: str, **values) -> int:
        names, marks = ", ".join(values), ", ".join("?" * len(values))
        return self._db.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values())).lastrowid

    def update(self, table: str, row_id: int, **values) -> None:
        names = ", ".join(f"{k}=?" for k in values)
        self._db.execute(f"UPDATE {table} SET {names} WHERE id=?", (*values.values(), row_id))

    def delete(self, table: str, **where) -> None:
        self._db.execute(f"DELETE FROM {table} WHERE " + " AND ".join(f"{k}=?" for k in where), tuple(where.values()))

    def settle(self, ask: dict) -> None:
        """Its card is final, unless something changed while it was being sent."""
        self._db.execute("UPDATE asks SET settled=1 WHERE id=? AND state=? AND old_message IS NULL",
                         (ask["id"], ask["state"]))

    def forget_links(self, before: float) -> None:
        self._db.execute("UPDATE links SET url='' WHERE created<? AND url!=''", (before,))

    def forget_letters(self, before: float) -> None:
        self._db.execute("DELETE FROM letters WHERE state IN ('answered', 'lost') AND changed<?", (before,))

    def log(self, event: str, job: int | None = None, ask: int | None = None, detail: str = "") -> None:
        self.insert("log", at=time.time(), job=job, ask=ask, event=event, detail=detail)

    def notice(self, text: str) -> None:
        """News for the user on Telegram."""
        self.insert("notices", text=text, created=time.time())

    def get(self, key: str, default=None):
        row = self.one("SELECT value FROM kv WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        self._db.execute("INSERT INTO kv VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, json.dumps(value)))
