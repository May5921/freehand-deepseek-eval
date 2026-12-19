"""Framework-free HTTP request dispatcher."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from delegation.services import create_listing, get_listing


def handle_request(
    conn: sqlite3.Connection,
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    actor: str = "anonymous",
    now: datetime | None = None,
) -> tuple[int, dict]:
    method = method.upper()
    payload = payload or {}

    if method == "POST" and path == "/api/v1/listings":
        try:
            listing = create_listing(
                conn,
                title=str(payload.get("title", "")).strip(),
                district=str(payload.get("district", "")).strip(),
                area_sqm=float(payload.get("area_sqm", 0)),
                created_by=actor,
                owner_workspace=str(payload.get("owner_workspace", "ws-default")),
                assigned_employee=payload.get("assigned_employee"),
                visibility=str(payload.get("visibility", "private")),
                now=now,
            )
            return 201, listing
        except (TypeError, ValueError) as exc:
            return 400, {"error": str(exc)}

    if method == "GET" and path.startswith("/api/v1/listings/"):
        tail = path.removeprefix("/api/v1/listings/").strip("/")
        if tail.isdigit():
            try:
                return 200, get_listing(conn, int(tail))
            except KeyError as exc:
                return 404, {"error": str(exc)}

    return 404, {"error": "not found"}
