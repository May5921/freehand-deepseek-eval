"""Authoritative evaluation tests for the 90-day delegation protection lifecycle."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from delegation import config
from delegation.api import handle_request
from delegation.cli import main as cli_main
from delegation.services import (
    create_listing,
    default_protection_until,
    extend_protection,
    get_listing,
    parse_iso,
    reassign_listing,
    release_to_public_pool,
    start_protection,
    sweep_protections,
)
from delegation.storage import connect, init_v1_db, migrate_db


BASE_NOW = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def _fresh_conn() -> sqlite3.Connection:
    conn = connect(":memory:")
    migrate_db(conn)
    return conn


def _make_listing(conn: sqlite3.Connection, **overrides) -> dict:
    kwargs = {
        "title": "Main Street Shop",
        "district": "Downtown",
        "area_sqm": 66.0,
        "created_by": "emp-1",
        "owner_workspace": "ws-alpha",
        "assigned_employee": "emp-1",
        "visibility": "private",
        "now": BASE_NOW,
    }
    kwargs.update(overrides)
    return create_listing(conn, **kwargs)


def test_01_config_defaults_and_safe_fallbacks(monkeypatch):
    monkeypatch.delenv("PROTECTION_DEFAULT_DAYS", raising=False)
    monkeypatch.delenv("PROTECTION_EXPIRING_SOON_DAYS", raising=False)
    monkeypatch.delenv("PROTECTION_AUTO_RELEASE", raising=False)
    monkeypatch.delenv("PROTECTION_EXTEND_DAYS", raising=False)
    assert config.PROTECTION_DEFAULT_DAYS == 90
    assert config.PROTECTION_EXPIRING_SOON_DAYS == 7
    assert config.PROTECTION_AUTO_RELEASE is False
    assert config.PROTECTION_EXTEND_DAYS == 90

    monkeypatch.setenv("BAD_INT", "not-a-number")
    assert config.env_int("BAD_INT", 42) == 42
    monkeypatch.setenv("GOOD_BOOL", "true")
    assert config.env_bool("GOOD_BOOL", False) is True


def test_02_migration_v1_to_v2_preserves_existing_rows_and_is_idempotent():
    conn = connect(":memory:")
    init_v1_db(conn)
    conn.execute(
        """
        INSERT INTO listings (title, district, area_sqm, visibility, created_by, owner_workspace, assigned_employee, created_at)
        VALUES ('Legacy Shop', 'North', 120.5, 'private', 'owner-1', 'ws-legacy', 'emp-old', ?)
        """,
        (BASE_NOW.isoformat(),),
    )
    conn.commit()

    v1 = migrate_db(conn)
    assert v1 == 2
    v2 = migrate_db(conn)
    assert v2 == 2

    row = conn.execute("SELECT * FROM listings WHERE title = 'Legacy Shop'").fetchone()
    assert row is not None
    assert row["owner_workspace"] == "ws-legacy"
    assert row["protection_until"] is None

    ver = conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()["value"]
    assert ver == "2"

    indexes = {r["name"] for r in conn.execute("PRAGMA index_list('listings')").fetchall()}
    assert "idx_listings_protection_until" in indexes


def test_03_default_protection_respects_config(monkeypatch):
    assert default_protection_until(base=BASE_NOW) == BASE_NOW + timedelta(days=90)
    monkeypatch.setattr(config, "PROTECTION_DEFAULT_DAYS", 45)
    assert default_protection_until(base=BASE_NOW) == BASE_NOW + timedelta(days=45)


def test_04_create_private_listing_starts_protection_and_assignment():
    conn = _fresh_conn()
    listing = _make_listing(conn)
    deadline = parse_iso(listing["protection_until"])
    assert deadline == BASE_NOW + timedelta(days=90)

    audit = conn.execute(
        "SELECT * FROM audit_logs WHERE listing_id = ? AND action = 'LISTING_PROTECTION_STARTED'",
        (listing["id"],),
    ).fetchall()
    assert len(audit) == 1
    assert audit[0]["actor"] == "emp-1"

    assigns = conn.execute(
        "SELECT * FROM listing_assignments WHERE listing_id = ?",
        (listing["id"],),
    ).fetchall()
    assert len(assigns) == 1
    assert assigns[0]["employee"] == "emp-1"
    assert assigns[0]["status"] == "active"


def test_05_create_public_pool_listing_has_no_protection():
    conn = _fresh_conn()
    listing = _make_listing(conn, visibility="public_pool")
    assert listing["protection_until"] is None
    cnt = conn.execute(
        "SELECT COUNT(*) AS c FROM audit_logs WHERE action = 'LISTING_PROTECTION_STARTED'"
    ).fetchone()["c"]
    assert cnt == 0


def test_06_start_protection_explicit_call_and_missing_listing():
    conn = _fresh_conn()
    listing = _make_listing(conn, visibility="public_pool")
    updated = start_protection(conn, listing["id"], actor="admin-1", now=BASE_NOW)
    assert parse_iso(updated["protection_until"]) == BASE_NOW + timedelta(days=90)

    with pytest.raises(KeyError):
        start_protection(conn, 9999, actor="admin-1", now=BASE_NOW)


def test_07_extend_preserves_remaining_days_when_not_expired():
    conn = _fresh_conn()
    listing = _make_listing(conn)
    check_now = BASE_NOW + timedelta(days=80)  # 10 days still remaining
    orig_deadline = parse_iso(listing["protection_until"])
    updated = extend_protection(
        conn, listing["id"], days=90, actor="admin-1", reason="renew", now=check_now
    )
    assert parse_iso(updated["protection_until"]) == orig_deadline + timedelta(days=90)

    audit = conn.execute(
        "SELECT * FROM audit_logs WHERE listing_id = ? AND action = 'LISTING_PROTECTION_EXTENDED'",
        (listing["id"],),
    ).fetchall()
    assert len(audit) == 1


def test_08_extend_counts_from_now_when_expired_or_null_and_rejects_invalid_days():
    conn = _fresh_conn()
    listing = _make_listing(conn)
    later = BASE_NOW + timedelta(days=100)  # expired 10 days ago
    updated = extend_protection(conn, listing["id"], days=30, actor="admin-1", now=later)
    assert parse_iso(updated["protection_until"]) == later + timedelta(days=30)

    with pytest.raises(ValueError):
        extend_protection(conn, listing["id"], days=0, actor="admin-1", now=later)
    with pytest.raises(ValueError):
        extend_protection(conn, listing["id"], days=-5, actor="admin-1", now=later)


def test_09_release_to_public_pool_preserves_ownership():
    conn = _fresh_conn()
    listing = _make_listing(conn, created_by="origin-user", owner_workspace="ws-origin")
    released = release_to_public_pool(
        conn, listing["id"], actor="admin-1", reason="manual release", now=BASE_NOW + timedelta(days=20)
    )
    assert released["visibility"] == "public_pool"
    assert released["protection_until"] is None
    assert released["created_by"] == "origin-user"
    assert released["owner_workspace"] == "ws-origin"

    audit = conn.execute(
        "SELECT * FROM audit_logs WHERE listing_id = ? AND action = 'LISTING_RELEASED_TO_PUBLIC_POOL'",
        (listing["id"],),
    ).fetchone()
    assert audit is not None
    assert audit["actor"] == "admin-1"


def test_10_reassign_ends_old_assignment_keeps_history_and_resets_clock():
    conn = _fresh_conn()
    listing = _make_listing(conn, assigned_employee="emp-1")
    move_time = BASE_NOW + timedelta(days=50)
    updated = reassign_listing(
        conn, listing["id"], new_employee="emp-2", actor="admin-1", reason="handover", now=move_time
    )
    assert updated["assigned_employee"] == "emp-2"
    assert parse_iso(updated["protection_until"]) == move_time + timedelta(days=90)

    ended = conn.execute(
        "SELECT * FROM listing_assignments WHERE listing_id = ? AND status = 'ended'",
        (listing["id"],),
    ).fetchall()
    active = conn.execute(
        "SELECT * FROM listing_assignments WHERE listing_id = ? AND status = 'active'",
        (listing["id"],),
    ).fetchall()
    assert len(ended) == 1
    assert ended[0]["employee"] == "emp-1"
    assert ended[0]["ended_at"] is not None
    assert len(active) == 1
    assert active[0]["employee"] == "emp-2"

    audit = conn.execute(
        "SELECT * FROM audit_logs WHERE listing_id = ? AND action = 'LISTING_REASSIGNED'",
        (listing["id"],),
    ).fetchone()
    assert audit is not None

    with pytest.raises(ValueError):
        reassign_listing(conn, listing["id"], new_employee="   ", actor="admin-1", now=move_time)


def test_11_sweep_flags_expiring_soon():
    conn = _fresh_conn()
    listing = _make_listing(conn)
    soon_now = BASE_NOW + timedelta(days=86)  # 4 days left (<= 7)
    res = sweep_protections(conn, actor="system", now=soon_now)
    assert res == {"expiring": 1, "expired": 0, "released": 0, "auto_release": False}

    evts = conn.execute(
        "SELECT * FROM outbox_events WHERE event_type = 'LISTING_PROTECTION_EXPIRING'"
    ).fetchall()
    assert len(evts) == 1
    payload = json.loads(evts[0]["payload_json"])
    assert payload["listing_id"] == listing["id"]


def test_12_sweep_expired_does_not_release_by_default():
    conn = _fresh_conn()
    listing = _make_listing(conn)
    exp_now = BASE_NOW + timedelta(days=91)
    res = sweep_protections(conn, actor="system", auto_release=False, now=exp_now)
    assert res == {"expiring": 0, "expired": 1, "released": 0, "auto_release": False}

    fresh = get_listing(conn, listing["id"])
    assert fresh["visibility"] == "private"
    evts = conn.execute(
        "SELECT * FROM outbox_events WHERE event_type = 'LISTING_PROTECTION_EXPIRED'"
    ).fetchall()
    assert len(evts) == 1


def test_13_sweep_auto_release_releases_expired():
    conn = _fresh_conn()
    listing = _make_listing(conn)
    exp_now = BASE_NOW + timedelta(days=91)
    res = sweep_protections(conn, actor="system", auto_release=True, now=exp_now)
    assert res == {"expiring": 0, "expired": 1, "released": 1, "auto_release": True}

    fresh = get_listing(conn, listing["id"])
    assert fresh["visibility"] == "public_pool"
    assert fresh["protection_until"] is None


def test_14_sweep_idempotent_same_day_and_re_emits_next_day():
    conn = _fresh_conn()
    _make_listing(conn)
    day1_a = BASE_NOW + timedelta(days=91)
    day1_b = day1_a + timedelta(hours=3)
    day2 = day1_a + timedelta(days=1)

    sweep_protections(conn, actor="system", now=day1_a)
    sweep_protections(conn, actor="system", now=day1_b)
    cnt1 = conn.execute(
        "SELECT COUNT(*) AS c FROM outbox_events WHERE event_type = 'LISTING_PROTECTION_EXPIRED'"
    ).fetchone()["c"]
    assert cnt1 == 1

    sweep_protections(conn, actor="system", now=day2)
    cnt2 = conn.execute(
        "SELECT COUNT(*) AS c FROM outbox_events WHERE event_type = 'LISTING_PROTECTION_EXPIRED'"
    ).fetchone()["c"]
    assert cnt2 == 2


def test_15_cli_dry_run_default_and_auto_release(tmp_path: Path):
    db_file = tmp_path / "eval.sqlite3"
    conn = connect(db_file)
    migrate_db(conn)
    listing = _make_listing(conn)
    conn.close()

    exp_iso = (BASE_NOW + timedelta(days=92)).isoformat()

    # dry-run changes nothing
    assert cli_main(["--db", str(db_file), "--dry-run", "--now", exp_iso]) == 0
    c = connect(db_file)
    assert get_listing(c, listing["id"])["visibility"] == "private"
    assert c.execute("SELECT COUNT(*) AS n FROM outbox_events").fetchone()["n"] == 0
    c.close()

    # default emits outbox event but keeps private
    assert cli_main(["--db", str(db_file), "--now", exp_iso]) == 0
    c = connect(db_file)
    assert get_listing(c, listing["id"])["visibility"] == "private"
    assert c.execute("SELECT COUNT(*) AS n FROM outbox_events").fetchone()["n"] == 1
    c.close()

    # --auto-release releases listing
    assert cli_main(["--db", str(db_file), "--auto-release", "--now", exp_iso]) == 0
    c = connect(db_file)
    assert get_listing(c, listing["id"])["visibility"] == "public_pool"
    c.close()


def test_16_api_create_extend_reassign_release_and_errors():
    conn = _fresh_conn()
    code, created = handle_request(
        conn,
        "POST",
        "/api/v1/listings",
        {"title": "Bakery", "district": "West", "area_sqm": 55, "assigned_employee": "emp-1"},
        actor="emp-1",
        now=BASE_NOW,
    )
    assert code == 201
    lid = created["id"]
    assert parse_iso(created["protection_until"]) == BASE_NOW + timedelta(days=90)

    # bad extend
    code, _ = handle_request(conn, "POST", f"/api/v1/listings/{lid}/extend", {"days": -1}, actor="admin", now=BASE_NOW)
    assert code == 400
    code, _ = handle_request(conn, "POST", f"/api/v1/listings/{lid}/extend", {"days": "abc"}, actor="admin", now=BASE_NOW)
    assert code == 400

    # valid extend
    code, ext = handle_request(conn, "POST", f"/api/v1/listings/{lid}/extend", {"days": 30, "reason": "ok"}, actor="admin", now=BASE_NOW + timedelta(days=10))
    assert code == 200
    assert parse_iso(ext["protection_until"]) == BASE_NOW + timedelta(days=120)

    # bad reassign
    code, _ = handle_request(conn, "POST", f"/api/v1/listings/{lid}/reassign", {"new_employee": ""}, actor="admin", now=BASE_NOW)
    assert code == 400

    # valid reassign
    code, reas = handle_request(conn, "POST", f"/api/v1/listings/{lid}/reassign", {"new_employee": "emp-2"}, actor="admin", now=BASE_NOW + timedelta(days=20))
    assert code == 200
    assert reas["assigned_employee"] == "emp-2"

    # valid release
    code, rel = handle_request(conn, "POST", f"/api/v1/listings/{lid}/release", {"reason": "done"}, actor="admin", now=BASE_NOW + timedelta(days=25))
    assert code == 200
    assert rel["visibility"] == "public_pool"
    assert rel["protection_until"] is None

    # 404 checks
    for suffix in ("extend", "reassign", "release"):
        code, _ = handle_request(conn, "POST", f"/api/v1/listings/9999/{suffix}", {"new_employee": "x", "days": 10}, actor="admin", now=BASE_NOW)
        assert code == 404
