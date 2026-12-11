"""SQLite storage. Plain sqlite3 keeps the schema portable to Postgres later."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS countries (code TEXT PRIMARY KEY, name TEXT NOT NULL, flag TEXT);
CREATE TABLE IF NOT EXISTS languages (code TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS categories (id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT);
CREATE TABLE IF NOT EXISTS channels (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  name_key TEXT NOT NULL,
  alt_names TEXT,
  country TEXT,
  network TEXT,
  website TEXT,
  logo TEXT,
  is_nsfw INTEGER NOT NULL DEFAULT 0,
  closed TEXT,
  in_api INTEGER NOT NULL DEFAULT 0,
  search_text TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_channels_country ON channels(country);
CREATE INDEX IF NOT EXISTS ix_channels_namekey ON channels(name_key, country);
CREATE TABLE IF NOT EXISTS channel_languages (
  channel_id TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  language_code TEXT NOT NULL,
  PRIMARY KEY (channel_id, language_code)
);
CREATE INDEX IF NOT EXISTS ix_cl_lang ON channel_languages(language_code);
CREATE TABLE IF NOT EXISTS channel_categories (
  channel_id TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  category_id TEXT NOT NULL,
  PRIMARY KEY (channel_id, category_id)
);
CREATE INDEX IF NOT EXISTS ix_cc_cat ON channel_categories(category_id);
CREATE TABLE IF NOT EXISTS streams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  url TEXT NOT NULL,
  url_key TEXT NOT NULL UNIQUE,
  title TEXT,
  feed TEXT,
  epg_id TEXT,
  quality TEXT,
  labels TEXT,
  user_agent TEXT,
  referrer TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_streams_channel ON streams(channel_id, active);
CREATE TABLE IF NOT EXISTS hidden_channels (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  stats TEXT,
  error TEXT
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL") if str(path) != ":memory:" else None
    conn.executescript(SCHEMA)
    conn.executescript(EPG_SCHEMA)
    migrate(conn)
    return conn

EPG_SCHEMA = """
CREATE TABLE IF NOT EXISTS programmes (
  channel_id TEXT NOT NULL,
  start TEXT NOT NULL,
  stop TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT,
  category TEXT,
  icon TEXT,
  PRIMARY KEY (channel_id, start)
);
CREATE INDEX IF NOT EXISTS ix_prog_time ON programmes(channel_id, stop);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def migrate(conn: sqlite3.Connection) -> None:
    """Additive column migrations for databases created by earlier versions."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(streams)")}
    for col, ddl in [
        ("check_status", "TEXT NOT NULL DEFAULT 'unknown'"), ("http_code", "INTEGER"), ("cors_ok", "INTEGER"),
        ("latency_ms", "INTEGER"), ("checked_at", "TEXT"), ("check_error", "TEXT"),
        ("play_status", "TEXT NOT NULL DEFAULT 'unknown'"), ("play_error", "TEXT"), ("played_at", "TEXT"),
    ]:
        if col not in have:
            conn.execute(f"ALTER TABLE streams ADD COLUMN {col} {ddl}")
    conn.commit()
