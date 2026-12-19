"""Starter skeleton for WalDB — implement the full specification in SPEC.md."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from .errors import TransactionClosedError


class Transaction:
    """Snapshot-isolation transaction handle (stub)."""

    def __init__(self, db: WalDB) -> None:
        self._db = db
        self._closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise TransactionClosedError("transaction is already closed")

    def get(self, key: str) -> str | None:
        self._ensure_open()
        raise NotImplementedError

    def put(self, key: str, value: str) -> None:
        self._ensure_open()
        raise NotImplementedError

    def delete(self, key: str) -> None:
        self._ensure_open()
        raise NotImplementedError

    def scan(
        self,
        start_key: str | None = None,
        end_key: str | None = None,
        limit: int | None = None,
    ) -> list[tuple[str, str]]:
        self._ensure_open()
        raise NotImplementedError

    def savepoint(self, name: str) -> None:
        self._ensure_open()
        raise NotImplementedError

    def rollback_to(self, name: str) -> None:
        self._ensure_open()
        raise NotImplementedError

    def release_savepoint(self, name: str) -> None:
        self._ensure_open()
        raise NotImplementedError

    def commit(self) -> int:
        self._ensure_open()
        raise NotImplementedError

    def rollback(self) -> None:
        self._ensure_open()
        self._closed = True

    def __enter__(self) -> Transaction:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._closed:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()


class WalDB:
    """Crash-safe MVCC transactional key-value store (stub)."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.wal_path = self.data_dir / "wal.log"
        self.checkpoint_path = self.data_dir / "checkpoint.json"

    @classmethod
    def open(cls, data_dir: str | Path) -> WalDB:
        return cls(data_dir)

    def begin(self) -> Transaction:
        return Transaction(self)

    def checkpoint(self) -> int:
        raise NotImplementedError

    def get(self, key: str) -> str | None:
        with self.begin() as tx:
            return tx.get(key)

    def put(self, key: str, value: str) -> int:
        with self.begin() as tx:
            tx.put(key, value)
            return tx.commit()

    def delete(self, key: str) -> int:
        with self.begin() as tx:
            tx.delete(key)
            return tx.commit()

    def scan(
        self,
        start_key: str | None = None,
        end_key: str | None = None,
        limit: int | None = None,
    ) -> list[tuple[str, str]]:
        with self.begin() as tx:
            return tx.scan(start_key=start_key, end_key=end_key, limit=limit)

    def close(self) -> None:
        pass

    def __enter__(self) -> WalDB:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
