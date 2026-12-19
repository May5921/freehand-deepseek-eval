# Task Specification: 90-Day Listing Delegation & Protection Lifecycle

Extend the `delegation` package in this repository to implement the complete, production-grade 90-day delegation protection lifecycle across **6 layers**: config, storage migration, services, CLI, HTTP API, and audit/outbox events.

Do **not** break any existing tests in `tests/test_existing.py`.

---

## 1. Configuration (`delegation/config.py`)

Expose these module-level settings in `delegation/config.py` (using `env_int` / `env_bool` safe fallbacks so invalid values fall back to the default without raising) and include all 4 keys in `delegation.load_config()`:

| Constant / env var | Type | Default |
| --- | --- | --- |
| `PROTECTION_DEFAULT_DAYS` | `int` | `90` |
| `PROTECTION_EXPIRING_SOON_DAYS` | `int` | `7` |
| `PROTECTION_AUTO_RELEASE` | `bool` | `False` |
| `PROTECTION_EXTEND_DAYS` | `int` | `90` |

Note: `services.py` and `cli.py` must read live values (or re-read from `delegation.config` attributes so monkeypatching `config.PROTECTION_*` works cleanly in tests).

---

## 2. Schema Migration (`delegation/storage.py`)

Update `migrate_db(conn) -> int` so it:
- Safely initializes v1 schema if the database is empty.
- Upgrades an existing **v1** database to **v2** **without losing any existing rows**:
  - Adds column `protection_until TEXT` (nullable) to `listings` if not already present.
  - Adds index `idx_listings_protection_until` on `listings(protection_until)`.
  - Sets `schema_meta` key `'version'` to `'2'`.
- Is **idempotent** (calling `migrate_db(conn)` repeatedly on an already-v2 DB succeeds cleanly and returns `2`).
- Returns `2`.

---

## 3. Domain Services (`delegation/services.py`)

Keep `create_listing` and `get_listing` backward compatible. All timestamps stored in SQLite must be UTC ISO-8601 strings (use existing `iso()` / `parse_iso()` / `utcnow()`).

### 3.1 `default_protection_until(base: datetime | None = None) -> datetime`
- Returns `(base or utcnow()) + timedelta(days=config.PROTECTION_DEFAULT_DAYS)` as a timezone-aware UTC `datetime`.

### 3.2 `start_protection(conn, listing_id: int, *, actor: str, now: datetime | None = None) -> dict`
- Raises `KeyError` if `listing_id` does not exist.
- Sets `protection_until = iso(default_protection_until(base=now))`.
- Inserts an `audit_logs` row with `action = "LISTING_PROTECTION_STARTED"`, `listing_id = listing_id`, `actor = actor`.
- Commits and returns the updated listing dict.

### 3.3 `create_listing(...)` update
- When creating a listing with `visibility == "private"`, automatically start the protection clock (`protection_until = iso(default_protection_until(base=now))`) and insert an `audit_logs` row with `action = "LISTING_PROTECTION_STARTED"` (`actor = created_by`).
- When creating a listing with `visibility == "public_pool"`, leave `protection_until = None` and do **not** log `LISTING_PROTECTION_STARTED`.
- If a listing is created via `create_listing` (or `POST /api/v1/listings`) with `assigned_employee` set (non-empty), also insert an initial `listing_assignments` row with `status = "active"`, `employee = assigned_employee`, `changed_by = created_by`.

### 3.4 `extend_protection(conn, listing_id: int, *, days: int | None = None, actor: str, reason: str = "", now: datetime | None = None) -> dict`
- Raises `KeyError` if `listing_id` does not exist.
- Effective days = `config.PROTECTION_EXTEND_DAYS` if `days is None` else `int(days)`.
- Raises `ValueError` if effective `days <= 0`.
- Let `ts_now = now or utcnow()` (UTC-aware).
- If the listing's current `protection_until` is non-null AND strictly in the future (`current_dt > ts_now`), set new deadline to `current_dt + timedelta(days=effective_days)` (preserving remaining days).
- Otherwise (null or expired `<= ts_now`), set new deadline to `ts_now + timedelta(days=effective_days)`.
- Inserts an `audit_logs` row with `action = "LISTING_PROTECTION_EXTENDED"`, `listing_id = listing_id`, `actor = actor`, `reason = reason`.
- Commits and returns the updated listing dict.

### 3.5 `release_to_public_pool(conn, listing_id: int, *, actor: str, reason: str = "", now: datetime | None = None) -> dict`
- Raises `KeyError` if `listing_id` does not exist.
- Sets `visibility = "public_pool"` and `protection_until = None`.
- **Must preserve** `created_by` and `owner_workspace` unchanged.
- Inserts an `audit_logs` row with `action = "LISTING_RELEASED_TO_PUBLIC_POOL"`, `listing_id = listing_id`, `actor = actor`, `reason = reason`.
- Commits and returns the updated listing dict.

### 3.6 `reassign_listing(conn, listing_id: int, *, new_employee: str, actor: str, reason: str = "", now: datetime | None = None) -> dict`
- Raises `KeyError` if `listing_id` does not exist.
- Raises `ValueError` if `not new_employee or not str(new_employee).strip()`.
- Inside a single commit/transaction:
  - Marks all existing `listing_assignments` rows for `listing_id` with `status = "active"` as `status = "ended"` and sets `ended_at = iso(ts_now)`.
  - Inserts a new `listing_assignments` row with `listing_id = listing_id`, `employee = new_employee.strip()`, `status = "active"`, `changed_by = actor`, `reason = reason`, `created_at = iso(ts_now)`, `ended_at = None`.
  - Updates `listings`: `assigned_employee = new_employee.strip()` and `protection_until = iso(default_protection_until(base=ts_now))`.
  - Inserts an `audit_logs` row with `action = "LISTING_REASSIGNED"`, `listing_id = listing_id`, `actor = actor`, `reason = reason`.
- Returns the updated listing dict.

### 3.7 `sweep_protections(conn, *, actor: str = "system", auto_release: bool | None = None, now: datetime | None = None) -> dict`
- Let `ts_now = now or utcnow()` (UTC-aware) and `today = ts_now.astimezone(timezone.utc).date().isoformat()`.
- Effective `auto_release` = `bool(auto_release)` if `auto_release is not None` else `bool(config.PROTECTION_AUTO_RELEASE)`.
- `soon_cutoff = ts_now + timedelta(days=config.PROTECTION_EXPIRING_SOON_DAYS)`.
- Inspects every listing where `protection_until IS NOT NULL`:
  - **Expiring soon** (`ts_now < deadline <= soon_cutoff`):
    - Increment `expiring`.
    - Insert `outbox_events` row with `event_type = "LISTING_PROTECTION_EXPIRING"`, `event_date = today`, `payload_json` containing at least `listing_id` and `protection_until` — **ONLY IF** no row already exists for `(listing_id, event_type, event_date)` (same-day idempotency).
  - **Expired** (`deadline <= ts_now`):
    - Increment `expired`.
    - Insert `outbox_events` row with `event_type = "LISTING_PROTECTION_EXPIRED"`, `event_date = today`, `payload_json` containing at least `listing_id` and `protection_until` — **ONLY IF** no row already exists for `(listing_id, event_type, event_date)` (same-day idempotency).
    - If effective `auto_release` is `True`: call `release_to_public_pool(conn, listing_id, actor=actor, reason="auto-released after protection expired", now=ts_now)` and increment `released`.
- Returns `{"expiring": int, "expired": int, "released": int, "auto_release": bool}`.
- Note: if `sweep_protections` is called a second time on the **same UTC calendar day**, no duplicate `outbox_events` rows may be created for the same `(listing_id, event_type, event_date)`. On a *different* UTC calendar day, a new reminder event **should** be created for still-expired/expiring listings.

---

## 4. CLI (`delegation/cli.py`)

Support:
```text
python -m delegation.cli --db <path> [--dry-run] [--auto-release] [--now <iso-datetime>]
```
- Runs `migrate_db(conn)` first.
- If `--dry-run`: prints a summary containing counts of expiring and expired listings; modifies **NO** listings, writes **NO** `outbox_events`, writes **NO** `audit_logs`, and exits with code `0`.
- Otherwise: calls `sweep_protections(conn, auto_release=True if args.auto_release else None, now=parsed_now)`, prints the result summary, and exits with code `0`.

---

## 5. HTTP API (`delegation/api.py`)

Extend `handle_request(conn, method, path, payload=None, *, actor="anonymous", now=None) -> tuple[int, dict]`:

- `POST /api/v1/listings` → `201`, listing dict (with `protection_until` automatically started when `visibility == "private"`); `400` on invalid input.
- `GET /api/v1/listings/<id>` → `200`, listing dict; `404` if missing.
- `POST /api/v1/listings/<id>/extend`
  - Payload: `{"days": 90, "reason": "..."}` (`days` optional; `reason` optional)
  - Returns `200`, updated listing dict; `400` on invalid `days` (e.g. `<= 0` or non-integer); `404` if missing.
- `POST /api/v1/listings/<id>/reassign`
  - Payload: `{"new_employee": "bob", "reason": "..."}` (`reason` optional)
  - Returns `200`, updated listing dict; `400` if `new_employee` missing/empty; `404` if missing.
- `POST /api/v1/listings/<id>/release`
  - Payload: `{"reason": "..."}` (optional)
  - Returns `200`, updated listing dict; `404` if missing.

---

## 6. Verification

Run `python -m pytest` to confirm `tests/test_existing.py` passes, and test all layers (migration from v1 with pre-existing rows, all 6 service functions + edge cases, same-day & next-day sweep idempotency, CLI flags, and all 5 HTTP endpoints). Clean up any temporary files you create before finishing.
