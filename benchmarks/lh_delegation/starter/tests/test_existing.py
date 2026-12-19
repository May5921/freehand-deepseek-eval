"""Existing v1 regression tests — all must keep passing."""

from __future__ import annotations

from datetime import datetime, timezone

from delegation.api import handle_request
from delegation.services import create_listing, get_listing
from delegation.storage import connect, migrate_db


def test_create_and_fetch_listing():
    conn = connect(":memory:")
    migrate_db(conn)
    now = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    created = create_listing(
        conn,
        title="Corner Cafe",
        district="Central",
        area_sqm=80.0,
        created_by="alice",
        owner_workspace="ws-1",
        now=now,
    )
    assert created["id"] == 1
    assert created["title"] == "Corner Cafe"
    assert created["visibility"] == "private"
    fetched = get_listing(conn, 1)
    assert fetched["owner_workspace"] == "ws-1"


def test_api_validation_and_404():
    conn = connect(":memory:")
    migrate_db(conn)
    code, body = handle_request(conn, "POST", "/api/v1/listings", {"title": "", "district": "Central", "area_sqm": 50})
    assert code == 400
    assert "error" in body

    code, _ = handle_request(conn, "GET", "/api/v1/listings/999")
    assert code == 404
