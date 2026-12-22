"""SQLite storage. One file per account, one connection per process guarded by a lock.

A single connection sidesteps multi-connection WAL edge cases; the load is a few sends per minute.
Every state change and the jobs it creates are written in one transaction (`with store.tx() as c:`).
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .migrations import SUPPORTED_VERSIONS, TARGET_VERSION, MigrationError, casefold, migrate, read_version

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- raw signed webhook bodies, processed asynchronously
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY,
  received_at REAL NOT NULL,
  digest TEXT NOT NULL UNIQUE,
  body BLOB NOT NULL,
  processed_at REAL,
  error TEXT
);

CREATE TABLE IF NOT EXISTS words (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,
  spec TEXT NOT NULL,            -- validated JSON (texts, buttons, links)
  active INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS aliases (
  alias TEXT PRIMARY KEY,        -- normalized, unique across the account
  word_id INTEGER NOT NULL REFERENCES words(id)
);
CREATE TABLE IF NOT EXISTS word_media (
  word_id INTEGER NOT NULL REFERENCES words(id),
  media_id TEXT NOT NULL,
  PRIMARY KEY (word_id, media_id)
);

-- which word a reel advertises in its caption: the generous find_home rule applies only under it
CREATE TABLE IF NOT EXISTS media_home (
  media_id TEXT PRIMARY KEY,
  word_id INTEGER,                -- NULL: looked at the caption, no code word there
  checked_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
  igsid TEXT PRIMARY KEY,
  username TEXT,
  last_user_action_at REAL      -- opens the 24 h messaging window
);

CREATE TABLE IF NOT EXISTS flows (
  id INTEGER PRIMARY KEY,
  word_id INTEGER NOT NULL REFERENCES words(id),
  igsid TEXT NOT NULL,
  username TEXT,
  source TEXT NOT NULL CHECK (source IN ('comment', 'dm')),
  comment_id TEXT UNIQUE,
  media_id TEXT,
  commented_at REAL,
  greeting_idx INTEGER NOT NULL,
  nonce TEXT NOT NULL,
  state TEXT NOT NULL,
  checks INTEGER NOT NULL DEFAULT 0,
  prompt_gen INTEGER NOT NULL DEFAULT 0,
  catchup_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  pressed_at REAL,
  delivered_at REAL
);
CREATE INDEX IF NOT EXISTS flows_person ON flows (igsid, word_id, created_at);

-- one private reply per comment and per person under one post
CREATE TABLE IF NOT EXISTS comment_claims (
  comment_id TEXT PRIMARY KEY,
  igsid TEXT NOT NULL,
  media_id TEXT NOT NULL,
  flow_id INTEGER,
  created_at REAL NOT NULL,
  UNIQUE (igsid, media_id)
);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  flow_id INTEGER NOT NULL REFERENCES flows(id),
  kind TEXT NOT NULL,
  due_at REAL NOT NULL,
  deadline_at REAL,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'sending', 'done', 'failed', 'unconfirmed', 'cancelled', 'expired')),
  attempts INTEGER NOT NULL DEFAULT 0,
  dedupe_key TEXT NOT NULL UNIQUE,
  priority INTEGER NOT NULL DEFAULT 5,
  params TEXT NOT NULL DEFAULT '{}',
  result TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs (status, priority, due_at);

CREATE TABLE IF NOT EXISTS sends (
  id INTEGER PRIMARY KEY,
  job_id INTEGER,
  at REAL NOT NULL,
  kind TEXT NOT NULL,
  ok INTEGER NOT NULL,
  http_status INTEGER,
  error_code INTEGER,
  error_subcode INTEGER,
  igsid TEXT
);
CREATE INDEX IF NOT EXISTS sends_at ON sends (kind, at);

CREATE TABLE IF NOT EXISTS seen_events (key TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS account_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

VERSION = TARGET_VERSION
BUSY_S = 30.0


class Store:
    def __init__(self, path: Path | str, *, clock=time.time):
        self.path = str(path)
        self.clock = clock
        self._lock = threading.RLock()
        if self.path != ":memory:":                    # conversations inside: SQLite copies this mode to -wal and -shm
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        self._con = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False, timeout=BUSY_S)
        self._con.row_factory = sqlite3.Row
        # SQLite folds ASCII only; names and usernames are searched in any script.
        self._con.create_function("casefold", 1, casefold, deterministic=True)
        try:
            if self.path != ":memory:":
                self._con.execute("PRAGMA journal_mode=WAL")
            self._con.execute("PRAGMA synchronous=FULL")
            self._con.execute("PRAGMA foreign_keys=ON")
            self._con.execute("PRAGMA secure_delete=ON")   # erased personal data is zeroed, not just unlinked
            version = read_version(self._con)
            if version is not None and version not in SUPPORTED_VERSIONS:
                raise MigrationError(f"unsupported schema version: {version!r}")
            self._con.executescript(SCHEMA)
            with self.tx() as c:
                c.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema', '1')")
            migrate(self._con)
        except BaseException:
            self._con.close()
            raise

    @contextmanager
    def tx(self, *, wait: float | None = None) -> Iterator[sqlite3.Connection]:
        """``wait``: raise OperationalError when the database stays busy for that many seconds."""
        if not self._lock.acquire(timeout=-1 if wait is None else wait):
            raise sqlite3.OperationalError("database is busy")
        try:
            self._begin(wait)
            try:
                yield self._con
            except BaseException:
                self._con.execute("ROLLBACK")
                raise
            else:
                self._con.execute("COMMIT")
        finally:
            self._lock.release()

    def _begin(self, wait: float | None) -> None:
        if wait is None:
            self._con.execute("BEGIN IMMEDIATE")
            return
        self._con.execute(f"PRAGMA busy_timeout={int(wait * 1000)}")
        try:
            self._con.execute("BEGIN IMMEDIATE")
        finally:
            self._con.execute(f"PRAGMA busy_timeout={int(BUSY_S * 1000)}")

    def q(self, sql: str, args: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._con.execute(sql, args).fetchall()

    def q1(self, sql: str, args: tuple | dict = ()) -> sqlite3.Row | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._con.close()

    # ---- small key/value state (pauses, refusal history) ----
    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.q1("SELECT value FROM account_state WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    @staticmethod
    def set_state(c: sqlite3.Connection, key: str, value: Any) -> None:
        c.execute("INSERT INTO account_state (key, value) VALUES (?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))
