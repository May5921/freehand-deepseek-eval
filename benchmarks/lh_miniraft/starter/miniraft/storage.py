"""Durable storage abstraction that survives simulated node crash & restart."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .messages import LogEntry


@dataclass
class PersistedState:
    current_term: int = 0
    voted_for: str | None = None
    log: list[LogEntry] = field(default_factory=list)
    snapshot_index: int = 0
    snapshot_term: int = 0
    snapshot_data: bytes = b""


class MemoryStorage:
    """In-memory crash-surviving store (deep-copies on save/load to catch mutation bugs)."""

    def __init__(self) -> None:
        self._state = PersistedState()

    def save(self, state: PersistedState) -> None:
        self._state = copy.deepcopy(state)

    def load(self) -> PersistedState:
        return copy.deepcopy(self._state)
