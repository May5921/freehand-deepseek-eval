"""Core domain services for listings."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def create_listing(
    conn: sqlite3.Connection,
    *,
    title: str,
    district: str,
    area_sqm: float,
    created_by: str,
    owner_workspace: str,
    assigned_employee: str | None = None,
    visibility: str = "private",
    now: datetime | None = None,
) -> dict:
    ts = iso(now or utcnow())
    if not title or not district:
        raise ValueError("title and district are required")
    if float(area_sqm) <= 0:
        raise ValueError("area_sqm must be positive")
    cur = conn.execute(
        """
        INSERT INTO listings (title, district, area_sqm, visibility, created_by, owner_workspace, assigned_employee, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (title, district, float(area_sqm), visibility, created_by, owner_workspace, assigned_employee, ts),
    )
    listing_id = int(cur.lastrowid)
    conn.commit()
    return get_listing(conn, listing_id)


def get_listing(conn: sqlite3.Connection, listing_id: int) -> dict:
    row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
    if row is None:
        raise KeyError(f"listing {listing_id} not found")
    return dict(row)
