"""Public exception hierarchy for WalDB."""


class WalDBError(Exception):
    """Base error for WalDB."""


class ConflictError(WalDBError):
    """Raised on commit when a write-write conflict violates Snapshot Isolation."""


class TransactionClosedError(WalDBError):
    """Raised when operating on an already committed or aborted transaction."""


class SavepointError(WalDBError):
    """Raised when referencing an unknown or invalid savepoint."""


class CorruptionError(WalDBError):
    """Raised on irrecoverable on-disk corruption (e.g. bad checkpoint metadata)."""
