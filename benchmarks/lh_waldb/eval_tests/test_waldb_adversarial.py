"""Adversarial frontier-level test suite for WalDB (18 strict tests)."""

from __future__ import annotations

import os
import random
import threading
import time
from pathlib import Path

import pytest

from waldb import (
    ConflictError,
    CorruptionError,
    SavepointError,
    TransactionClosedError,
    WalDB,
)


def _dict_oracle_apply(state: dict[str, str], ops: list[tuple[str, str, str | None]]) -> None:
    for kind, k, v in ops:
        if kind == "put":
            assert v is not None
            state[k] = v
        else:
            state.pop(k, None)


def test_01_basic_crud_empty_string_and_closed_txn(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        assert db.get("missing") is None
        v1 = db.put("a", "1")
        v2 = db.put("empty", "")
        assert v2 > v1
        assert db.get("a") == "1"
        assert db.get("empty") == ""  # distinct from None!
        db.delete("a")
        assert db.get("a") is None
        assert db.get("empty") == ""

        tx = db.begin()
        tx.put("x", "10")
        tx.commit()
        with pytest.raises(TransactionClosedError):
            tx.get("x")
        with pytest.raises(TransactionClosedError):
            tx.put("y", "20")
        with pytest.raises(TransactionClosedError):
            tx.commit()


def test_02_context_manager_commits_and_rolls_back_on_exception(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        with db.begin() as tx:
            tx.put("k", "ok")
        assert db.get("k") == "ok"

        with pytest.raises(RuntimeError, match="boom"):
            with db.begin() as tx:
                tx.put("k", "bad")
                tx.put("z", "bad")
                raise RuntimeError("boom")
        assert db.get("k") == "ok"
        assert db.get("z") is None


def test_03_snapshot_isolation_repeatable_read_and_ryow(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        db.put("a", "1")
        db.put("b", "2")

        t1 = db.begin()
        assert t1.get("a") == "1"
        t1.put("c", "own")

        t2 = db.begin()
        t2.put("a", "999")
        t2.delete("b")
        t2.put("d", "phantom")
        t2.commit()

        # t1 sees its own snapshot + own writes, NOT t2's changes
        assert t1.get("a") == "1"
        assert t1.get("b") == "2"
        assert t1.get("c") == "own"
        assert t1.get("d") is None
        assert t1.scan() == [("a", "1"), ("b", "2"), ("c", "own")]
        t1.commit()

        assert db.scan() == [("a", "999"), ("c", "own"), ("d", "phantom")]


def test_04_first_committer_wins_and_disjoint_commits_succeed(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        db.put("x", "0")
        db.put("y", "0")

        t1 = db.begin()
        t2 = db.begin()
        t1.put("x", "1")
        t2.put("y", "2")
        t1.commit()
        t2.commit()  # disjoint keys -> must succeed
        assert db.get("x") == "1"
        assert db.get("y") == "2"

        t3 = db.begin()
        t4 = db.begin()
        t3.put("x", "3")
        t4.delete("x")
        t3.commit()
        with pytest.raises(ConflictError):
            t4.commit()
        with pytest.raises(TransactionClosedError):
            t4.get("x")
        assert db.get("x") == "3"


def test_05_read_only_transaction_never_conflicts_or_bumps_version(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        v0 = db.put("k", "v0")
        tx_ro = db.begin()
        assert tx_ro.get("k") == "v0"

        v1 = db.put("k", "v1")
        assert v1 == v0 + 1

        wal_before = db.wal_path.stat().st_size if db.wal_path.exists() else 0
        v_ro = tx_ro.commit()
        wal_after = db.wal_path.stat().st_size if db.wal_path.exists() else 0
        assert v_ro <= v1
        assert wal_after == wal_before
        # Next write bumps from v1, not v1+1
        v2 = db.put("k", "v2")
        assert v2 == v1 + 1


def test_06_savepoints_nested_rollback_and_reuse(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        db.put("a", "0")
        db.put("b", "0")

        tx = db.begin()
        tx.put("a", "1")
        tx.savepoint("s1")
        tx.delete("b")
        tx.put("c", "temp")
        assert tx.get("b") is None
        assert tx.get("c") == "temp"

        tx.savepoint("s2")
        tx.put("a", "2")
        tx.put("d", "inner")

        # rollback to s2 preserves s1's edits
        tx.rollback_to("s2")
        assert tx.get("a") == "1"
        assert tx.get("b") is None
        assert tx.get("c") == "temp"
        assert tx.get("d") is None

        # rollback to s1 keeps s1 reusable and drops s2
        tx.rollback_to("s1")
        assert tx.get("a") == "1"
        assert tx.get("b") == "0"
        assert tx.get("c") is None
        with pytest.raises(SavepointError):
            tx.rollback_to("s2")

        # s1 can be rolled back to again
        tx.put("c", "second")
        tx.rollback_to("s1")
        assert tx.get("c") is None
        tx.commit()

        assert db.scan() == [("a", "1"), ("b", "0")]


def test_07_savepoint_shadowing_and_release(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        tx = db.begin()
        tx.put("k", "v1")
        tx.savepoint("sp")
        tx.put("k", "v2")
        tx.savepoint("sp")  # shadowed
        tx.put("k", "v3")

        tx.rollback_to("sp")  # reverts only to v2
        assert tx.get("k") == "v2"

        tx.put("k", "v4")
        tx.release_savepoint("sp")  # keeps v4, reveals outer sp
        assert tx.get("k") == "v4"

        tx.rollback_to("sp")  # now targets outer sp (v1)
        assert tx.get("k") == "v1"

        with pytest.raises(SavepointError):
            tx.release_savepoint("nope")
        tx.commit()
        assert db.get("k") == "v1"


def test_08_savepoint_rollback_removes_key_from_conflict_write_set(tmp_path: Path):
    """Critical SI subtlety: a write rolled back to a savepoint must NOT cause ConflictError!"""
    with WalDB.open(tmp_path / "db") as db:
        db.put("hot", "init")
        db.put("other", "init")

        t1 = db.begin()
        t2 = db.begin()

        t1.put("other", "mine")
        t1.savepoint("before_hot")
        t1.put("hot", "speculative")
        t1.rollback_to("before_hot")  # hot is no longer written by t1!

        t2.put("hot", "winner")
        t2.commit()

        # t1 must NOT conflict because its write to "hot" was rolled back!
        t1.commit()
        assert db.get("hot") == "winner"
        assert db.get("other") == "mine"


def test_09_savepoint_full_undo_makes_txn_read_only(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        v0 = db.put("k", "0")
        t1 = db.begin()
        t2 = db.begin()

        t1.savepoint("s")
        t1.put("k", "temp")
        t1.rollback_to("s")

        t2.put("k", "winner")
        v1 = t2.commit()
        assert v1 == v0 + 1
        # t1 has empty effective write set -> commits cleanly with no conflict
        t1.commit()
        assert db.get("k") == "winner"


def test_10_scan_bounds_limit_and_tombstones(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        for ch in ["a", "b", "c", "d", "e"]:
            db.put(ch, f"v-{ch}")
        db.delete("c")
        assert db.scan() == [("a", "v-a"), ("b", "v-b"), ("d", "v-d"), ("e", "v-e")]
        assert db.scan(start_key="b", end_key="e") == [("b", "v-b"), ("d", "v-d")]
        assert db.scan(start_key="b", limit=2) == [("b", "v-b"), ("d", "v-d")]
        assert db.scan(limit=0) == []


def test_11_durability_reopen_and_delete_persistence(tmp_path: Path):
    d = tmp_path / "db"
    db = WalDB.open(d)
    db.put("a", "1")
    db.put("b", "2")
    db.put("c", "")
    db.delete("b")
    db.close()

    with WalDB.open(d) as db2:
        assert db2.scan() == [("a", "1"), ("c", "")]
        assert db2.get("b") is None


def test_12_torn_write_and_corrupt_tail_recovery_truncates_wal(tmp_path: Path):
    d = tmp_path / "db"
    db = WalDB.open(d)
    db.put("k1", "v1")
    db.put("k2", "v2")
    good_size = db.wal_path.stat().st_size
    db.close()

    # Append partial garbage simulating a power-loss torn frame
    with open(d / "wal.log", "ab") as f:
        f.write(b"\xde\xad\xbe\xef\x00\x00\x00\x10half-written")
    assert (d / "wal.log").stat().st_size > good_size

    # Recovery must preserve k1/k2 AND truncate corrupt tail so future appends survive reopen
    db2 = WalDB.open(d)
    assert db2.scan() == [("k1", "v1"), ("k2", "v2")]
    db2.put("k3", "v3")
    db2.close()

    with WalDB.open(d) as db3:
        assert db3.scan() == [("k1", "v1"), ("k2", "v2"), ("k3", "v3")]


def test_13_truncated_last_record_recovers_prior_commits(tmp_path: Path):
    d = tmp_path / "db"
    db = WalDB.open(d)
    db.put("k1", "one")
    size_after_k1 = db.wal_path.stat().st_size
    db.put("k2", "two-much-longer-value-1234567890")
    total_size = db.wal_path.stat().st_size
    db.close()

    # Chop last record in half
    cut = size_after_k1 + (total_size - size_after_k1) // 2
    with open(d / "wal.log", "r+b") as f:
        f.truncate(cut)

    with WalDB.open(d) as db2:
        assert db2.get("k1") == "one"
        assert db2.get("k2") is None
        db2.put("k3", "three")

    with WalDB.open(d) as db3:
        assert db3.scan() == [("k1", "one"), ("k3", "three")]


def test_14_checkpoint_compacts_wal_and_survives_reopen(tmp_path: Path):
    d = tmp_path / "db"
    db = WalDB.open(d)
    for i in range(100):
        db.put("hot", f"val-{i}")
    size_before = db.wal_path.stat().st_size
    cp_ver = db.checkpoint()
    size_after = db.wal_path.stat().st_size
    assert cp_ver >= 100
    assert db.checkpoint_path.exists()
    assert size_after < size_before // 4

    db.put("after", "cp")
    db.close()

    with WalDB.open(d) as db2:
        assert db2.scan() == [("after", "cp"), ("hot", "val-99")]


def test_15_checkpoint_preserves_live_active_snapshot(tmp_path: Path):
    with WalDB.open(tmp_path / "db") as db:
        db.put("bal", "100")
        old_tx = db.begin()
        assert old_tx.get("bal") == "100"

        db.put("bal", "200")
        db.checkpoint()
        db.put("bal", "300")
        db.checkpoint()

        # old_tx MUST still see its pinned snapshot!
        assert old_tx.get("bal") == "100"
        old_tx.rollback()
        assert db.get("bal") == "300"


def test_16_corrupted_checkpoint_raises_corruption_error(tmp_path: Path):
    d = tmp_path / "db"
    db = WalDB.open(d)
    db.put("a", "1")
    db.checkpoint()
    db.close()

    raw = (d / "checkpoint.json").read_text(encoding="utf-8")
    (d / "checkpoint.json").write_text(raw.replace('"1"', '"TAMPERED"'), encoding="utf-8")

    with pytest.raises(CorruptionError):
        WalDB.open(d)


def test_17_concurrent_bank_transfers_preserve_total_balance(tmp_path: Path):
    """8 threads executing 40 atomic transfers each across 10 accounts."""
    d = tmp_path / "bank"
    n_accounts = 10
    init_bal = 1000
    expected_total = n_accounts * init_bal

    with WalDB.open(d) as db:
        with db.begin() as tx:
            for i in range(n_accounts):
                tx.put(f"acct:{i}", str(init_bal))

        errors: list[BaseException] = []

        def worker(tid: int) -> None:
            rng = random.Random(1000 + tid)
            for _ in range(40):
                src, dst = rng.sample(range(n_accounts), 2)
                amt = rng.randint(1, 50)
                while True:
                    tx = db.begin()
                    try:
                        s_bal = int(tx.get(f"acct:{src}") or "0")
                        d_bal = int(tx.get(f"acct:{dst}") or "0")
                        if s_bal >= amt:
                            tx.put(f"acct:{src}", str(s_bal - amt))
                            tx.put(f"acct:{dst}", str(d_bal + amt))
                        tx.commit()
                        break
                    except ConflictError:
                        continue
                    except BaseException as exc:
                        errors.append(exc)
                        return

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            assert not t.is_alive(), "deadlock detected in concurrent transfers"

        assert errors == [], f"unexpected worker errors: {errors}"
        total = sum(int(v) for _, v in db.scan(start_key="acct:", end_key="acct;"))
        assert total == expected_total

    with WalDB.open(d) as db2:
        total2 = sum(int(v) for _, v in db2.scan(start_key="acct:", end_key="acct;"))
        assert total2 == expected_total


def test_18_differential_fuzz_oracle_with_savepoints_checkpoints_and_reopens(tmp_path: Path):
    """400 deterministic randomized ops checked against a ground-truth reference model."""
    d = tmp_path / "fuzz"
    rng = random.Random(20261220)
    keys = [f"k{i:02d}" for i in range(25)]
    oracle: dict[str, str] = {}

    db = WalDB.open(d)
    for step in range(400):
        action = rng.choices(
            ["simple_tx", "savepoint_tx", "checkpoint", "reopen", "torn_reopen"],
            weights=[35, 35, 10, 10, 10],
        )[0]

        if action == "simple_tx":
            pending: list[tuple[str, str, str | None]] = []
            tx = db.begin()
            for _ in range(rng.randint(1, 6)):
                k = rng.choice(keys)
                if rng.random() < 0.7:
                    v = rng.choice(["", f"v{step}", f"long-{step}-" * 3])
                    tx.put(k, v)
                    pending.append(("put", k, v))
                else:
                    tx.delete(k)
                    pending.append(("del", k, None))
            if rng.random() < 0.75:
                tx.commit()
                _dict_oracle_apply(oracle, pending)
            else:
                tx.rollback()

        elif action == "savepoint_tx":
            tx = db.begin()
            snap_stack: list[tuple[str, dict[str, str]]] = []
            working = dict(oracle)
            for _ in range(rng.randint(2, 10)):
                sub = rng.choice(["put", "del", "sp", "rb", "rel"])
                if sub == "put":
                    k = rng.choice(keys)
                    v = f"s{step}-{rng.randint(0, 99)}"
                    tx.put(k, v)
                    working[k] = v
                elif sub == "del":
                    k = rng.choice(keys)
                    tx.delete(k)
                    working.pop(k, None)
                elif sub == "sp":
                    name = rng.choice(["a", "b", "c"])
                    tx.savepoint(name)
                    snap_stack.append((name, dict(working)))
                elif sub == "rb" and snap_stack:
                    name = rng.choice([n for n, _ in snap_stack])
                    tx.rollback_to(name)
                    for i in range(len(snap_stack) - 1, -1, -1):
                        if snap_stack[i][0] == name:
                            working = dict(snap_stack[i][1])
                            snap_stack = snap_stack[: i + 1]
                            break
                elif sub == "rel" and snap_stack:
                    name = rng.choice([n for n, _ in snap_stack])
                    tx.release_savepoint(name)
                    for i in range(len(snap_stack) - 1, -1, -1):
                        if snap_stack[i][0] == name:
                            snap_stack = snap_stack[:i]
                            break
                assert tx.scan() == sorted(working.items())
            if rng.random() < 0.7:
                tx.commit()
                oracle = working
            else:
                tx.rollback()

        elif action == "checkpoint":
            db.checkpoint()

        elif action == "reopen":
            db.close()
            db = WalDB.open(d)

        elif action == "torn_reopen":
            db.close()
            with open(d / "wal.log", "ab") as f:
                f.write(rng.randbytes(rng.randint(1, 23)))
            db = WalDB.open(d)

        assert db.scan() == sorted(oracle.items()), f"oracle mismatch at step {step} ({action})"

    db.close()
