"""Smoke test verifying package layout and exception exports."""

from waldb import ConflictError, CorruptionError, SavepointError, TransactionClosedError, WalDB


def test_exports_and_dir_creation(tmp_path):
    db = WalDB.open(tmp_path / "db")
    assert db.data_dir.exists()
    assert db.wal_path.name == "wal.log"
    assert db.checkpoint_path.name == "checkpoint.json"
    db.close()
    assert issubclass(ConflictError, Exception)
    assert issubclass(CorruptionError, Exception)
    assert issubclass(SavepointError, Exception)
    assert issubclass(TransactionClosedError, Exception)
