"""Typed RPC and state-machine message definitions for MiniRaft."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Role(str, Enum):
    FOLLOWER = "follower"
    CANDIDATE = "candidate"
    LEADER = "leader"


@dataclass(frozen=True)
class LogEntry:
    index: int
    term: int
    command: dict[str, Any] | None = None  # None for internal no-op entries


@dataclass(frozen=True)
class RequestVoteArgs:
    term: int
    candidate_id: str
    last_log_index: int
    last_log_term: int


@dataclass(frozen=True)
class RequestVoteReply:
    term: int
    vote_granted: bool


@dataclass(frozen=True)
class AppendEntriesArgs:
    term: int
    leader_id: str
    prev_log_index: int
    prev_log_term: int
    entries: tuple[LogEntry, ...]
    leader_commit: int


@dataclass(frozen=True)
class AppendEntriesReply:
    term: int
    success: bool
    match_index: int = 0
    conflict_term: int | None = None
    conflict_index: int | None = None


@dataclass(frozen=True)
class InstallSnapshotArgs:
    term: int
    leader_id: str
    last_included_index: int
    last_included_term: int
    data: bytes


@dataclass(frozen=True)
class InstallSnapshotReply:
    term: int


@dataclass(frozen=True)
class ClientCommand:
    client_id: str
    seq: int
    op: str  # "get" | "put" | "delete" | "append" | "cas"
    key: str
    value: str | None = None
    expected: str | None = None  # used only by "cas"


@dataclass(frozen=True)
class ClientResult:
    ok: bool
    value: str | None = None
    error: str | None = None  # "not_leader" | "stale_leader" | "failed"
    leader_hint: str | None = None
    applied_index: int = 0
