"""SQLite v1 schema and database helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    district TEXT NOT NULL,
    area_sqm REAL NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'private',
    created_by TEXT NOT NULL,
    owner_workspace TEXT NOT NULL,
    assigned_employee TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    employee TEXT NOT NULL,
    status TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    event_date TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def connect(db_path: str | Path = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_v1_db(conn: sqlite3.Connection) -> None:
    """Initialize a legacy v1 database (without protection_until)."""
    conn.executescript(SCHEMA_V1)
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('version', '1')"
    )
    conn.commit()


def migrate_db(conn: sqlite3.Connection) -> int:
    """Ensure the database schema is up to date and return the resulting version."""
    init_v1_db(conn)
    return 1
