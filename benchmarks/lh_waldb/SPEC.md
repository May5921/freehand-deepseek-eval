# Specification: Crash-Safe MVCC Transactional Key-Value Store (`WalDB`)

Implement the complete `waldb` package using **Python standard library only**. Do **not** modify `waldb/errors.py` or break `tests/test_layout.py`.

Everything must reside inside `data_dir`, specifically using:
- `self.wal_path = self.data_dir / "wal.log"`
- `self.checkpoint_path = self.data_dir / "checkpoint.json"`

---

## 1. Data Model & Basic Semantics

- Keys and values are UTF-8 `str`.
- **Empty string `""` is a valid value**, distinct from deletion / missing key (`None`).
- All public methods on `WalDB` (`open`, `begin`, `get`, `put`, `delete`, `scan`, `checkpoint`, `close`) and `Transaction` (`get`, `put`, `delete`, `scan`, `savepoint`, `rollback_to`, `release_savepoint`, `commit`, `rollback`) must match the starter signatures in `waldb/store.py`.
- `WalDB.open(data_dir)` creates `data_dir` if missing and recovers state from `checkpoint.json` (if present) followed by `wal.log` (if present).
- Calling any operation on an already committed or rolled-back `Transaction` must raise `TransactionClosedError`.
- `Transaction.__exit__` commits if exiting normally and rolls back if an exception propagates (never masking the original exception).

---

## 2. Binary Framed WAL (`wal.log`) with CRC32 Integrity

- Use a **framed, checksummed binary record format** (e.g., magic header + length + CRC32 + payload).
- Every committed write transaction must be durably written and flushed/fsynced to `wal.log` **before** `commit()` returns.
- Read-only transactions and rolled-back transactions must **not** leave committed effects in `wal.log`.
- **Crash / torn-write / tail-corruption recovery** on `WalDB.open(data_dir)`:
  - Replay every valid, checksum-verified record sequentially.
  - Stop cleanly at the first incomplete frame (torn write) **or** record with invalid magic/length/CRC32 at the tail.
  - **Truncate `wal.log` to the exact byte offset of the end of the last valid record** so that subsequent appends after recovery do **not** hit the corrupted bytes on a future reopen!
  - Uncommitted transactions (even if partial/prepare records were written to the WAL) must be completely invisible after recovery.
- If `checkpoint.json` exists and is malformed JSON / fails integrity validation (e.g. bad checksum or missing required structure), `WalDB.open(data_dir)` must raise `CorruptionError`.

---

## 3. Snapshot Isolation (MVCC) Transactions

- Maintain a monotonically increasing integer commit version (`version`, starting at `0` for an empty DB; each committed write transaction increments the version by `1` and returns the new `int` commit version from `commit()`).
- Committing a **read-only transaction** (or one whose net write set is empty after savepoint rollbacks!) must succeed without conflict, must **not** raise `ConflictError`, and returns the current version (or snapshot version) without bumping the commit version.
- Each `Transaction` captures a consistent **point-in-time snapshot** (`snapshot_version`) when `begin()` is called:
  - **Repeatable Reads**: reads see only values committed at `version <= snapshot_version`, regardless of concurrent commits happening after `begin()`.
  - **Read-Your-Own-Writes**: `get()` and `scan()` observe this transaction's own uncommitted `put()` and `delete()` operations immediately.
  - **First-Committer-Wins Conflict Detection**: on `commit()`, if ANY key in the transaction's **effective write set** (keys currently modified by this transaction — including `delete`s, even deleting a non-existent key if another txn wrote it, and **excluding** keys whose edits were completely undone by `rollback_to`!) was committed by another transaction at some version `> snapshot_version`, raise `ConflictError` and **mark the transaction closed/aborted** (applying zero writes).
- `scan(start_key=None, end_key=None, limit=None) -> list[tuple[str, str]]`:
  - Returns **lexicographically sorted** `(key, value)` pairs visible to the transaction.
  - Half-open range: `start_key <= key` (if `start_key` is not `None`) and `key < end_key` (if `end_key` is not `None`).
  - Deleted keys (tombstones) are excluded.
  - If `limit is not None`: if `limit <= 0`, return `[]`; otherwise return at most `limit` pairs.

---

## 4. Nested Savepoints

- `tx.savepoint(name: str)` pushes a named savepoint onto the transaction's savepoint stack (capturing the current pending writes **and** write-set state).
  - **Shadowing / duplicate names allowed**: calling `savepoint("s")` twice pushes a second `"s"` frame; `rollback_to("s")` and `release_savepoint("s")` target the **most recent** (topmost) `"s"`.
- `tx.rollback_to(name: str)`:
  - Raises `SavepointError` if `name` is not currently on the stack (without closing the transaction).
  - Restores the transaction's pending writes, deletes, **and effective write set** to the exact state when that savepoint was created.
  - Discards all savepoints created **after** that savepoint, while **keeping** the named savepoint itself on the stack (so it can be rolled back to again!).
  - Crucially: if a key `k` was untouched before `savepoint("s")`, then modified via `put(k, ...)` or `delete(k)` after `"s"`, and then `rollback_to("s")` is called, `k` MUST **not** remain in the transaction's effective write set (so a concurrent commit to `k` must **not** trigger a spurious `ConflictError`!).
- `tx.release_savepoint(name: str)`:
  - Raises `SavepointError` if `name` is not currently on the stack (without closing the transaction).
  - Removes the topmost `name` savepoint **and** any savepoints nested after it, while **keeping** all writes made after `name` in the transaction.

---

## 5. Checkpointing & Log Compaction (`checkpoint() -> int`)

- Writes a complete, **atomic** snapshot of the latest committed state to `self.checkpoint_path` (`checkpoint.json`) via write-temp-file + `flush` + `os.fsync` + `os.replace`.
- `checkpoint.json` must include version metadata and an integrity checksum (e.g. SHA-256 over the serialized state) so tampering/corruption is detected on `open()` with `CorruptionError`.
- Truncates / compacts `wal.log` after the checkpoint is atomically durable (so `wal.log` becomes empty or tiny after `checkpoint()`).
- Returns the checkpointed commit version (`int`).
- **Live Snapshot Preservation**: an already-open transaction created *before* `db.checkpoint()` must **still** be able to read its consistent `snapshot_version` (do not garbage-collect MVCC versions still pinned by active transactions!).
- After `checkpoint()` + subsequent new writes + `close()` + `open()`, all checkpointed data AND all post-checkpoint committed data must be intact.

---

## 6. Thread Safety & Concurrency

- Protect internal MVCC state, savepoint/commit critical sections, WAL writes, and checkpointing with proper locking (`threading.RLock` or similar) so multiple threads sharing one `WalDB` instance can execute concurrent `begin()` / `get()` / `put()` / `delete()` / `scan()` / `commit()` / `rollback()` / `checkpoint()` calls safely with:
  - **Zero lost updates**
  - **Zero dirty reads**
  - **Zero deadlocks**
  - Strict atomic conservation invariants under retry-on-`ConflictError` loops.

---

## 7. Verification

Run `python3 -m pytest` to confirm `tests/test_layout.py` passes, and write thorough temporary tests exercising torn-write tail truncation, savepoint rollback write-set removal, checkpoint + pinned snapshots + corruption detection, 8-thread bank transfers, and randomized state-machine checks against a dict oracle. Remove any temporary test files before finishing.
