"""Deterministic RaftNode starter skeleton — implement SPEC.md completely."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .messages import (
    AppendEntriesArgs,
    AppendEntriesReply,
    ClientCommand,
    ClientResult,
    InstallSnapshotArgs,
    InstallSnapshotReply,
    LogEntry,
    RequestVoteArgs,
    RequestVoteReply,
    Role,
)
from .storage import MemoryStorage

SendFn = Callable[[str, str, Any], None]
# Signature: send(to_node_id, rpc_name, args_obj)
# Valid rpc_name values:
#   "request_vote"           -> args: RequestVoteArgs
#   "append_entries"         -> args: AppendEntriesArgs
#   "install_snapshot"       -> args: InstallSnapshotArgs
#   "request_vote_reply"     -> args: RequestVoteReply
#   "append_entries_reply"   -> args: AppendEntriesReply
#   "install_snapshot_reply" -> args: InstallSnapshotReply
# (Replies must be sent back to the sender using the matching reply rpc_name.)


class RaftNode:
    """Event-driven deterministic Raft node with KV state machine and snapshots."""

    def __init__(
        self,
        node_id: str,
        peers: list[str],
        storage: MemoryStorage,
        send: SendFn,
        *,
        election_timeout: int = 10,
        heartbeat_interval: int = 2,
    ) -> None:
        self.node_id = node_id
        self.peers = [p for p in peers if p != node_id]
        self.storage = storage
        self.send = send
        self.election_timeout = election_timeout
        self.heartbeat_interval = heartbeat_interval

    # ---- Introspection properties required by simulator/tests ----
    @property
    def role(self) -> Role:
        raise NotImplementedError

    @property
    def current_term(self) -> int:
        raise NotImplementedError

    @property
    def voted_for(self) -> str | None:
        raise NotImplementedError

    @property
    def commit_index(self) -> int:
        raise NotImplementedError

    @property
    def last_applied(self) -> int:
        raise NotImplementedError

    @property
    def leader_id(self) -> str | None:
        raise NotImplementedError

    @property
    def last_log_index(self) -> int:
        raise NotImplementedError

    @property
    def last_log_term(self) -> int:
        raise NotImplementedError

    @property
    def snapshot_index(self) -> int:
        raise NotImplementedError

    @property
    def snapshot_term(self) -> int:
        raise NotImplementedError

    def log_term_at(self, index: int) -> int | None:
        """Return term at log index (0 if index==0; snapshot_term if index==snapshot_index; None if compacted or missing)."""
        raise NotImplementedError

    def kv_snapshot_dict(self) -> dict[str, str]:
        """Return a copy of the currently applied KV state machine dict."""
        raise NotImplementedError

    # ---- Discrete logical clock ----
    def tick(self) -> None:
        """Advance node logical clock by 1 tick."""
        raise NotImplementedError

    # ---- Inbound RPC dispatchers ----
    def on_request_vote(self, from_id: str, args: RequestVoteArgs) -> RequestVoteReply:
        raise NotImplementedError

    def on_request_vote_reply(self, from_id: str, reply: RequestVoteReply) -> None:
        raise NotImplementedError

    def on_append_entries(self, from_id: str, args: AppendEntriesArgs) -> AppendEntriesReply:
        raise NotImplementedError

    def on_append_entries_reply(self, from_id: str, reply: AppendEntriesReply) -> None:
        raise NotImplementedError

    def on_install_snapshot(self, from_id: str, args: InstallSnapshotArgs) -> InstallSnapshotReply:
        raise NotImplementedError

    def on_install_snapshot_reply(self, from_id: str, reply: InstallSnapshotReply) -> None:
        raise NotImplementedError

    # ---- Client interface & compaction ----
    def submit(self, cmd: ClientCommand, on_result: Callable[[ClientResult], None]) -> None:
        """Handle a client command. Invoke on_result(ClientResult) immediately if not leader, or once safely linearizable/applied."""
        raise NotImplementedError

    def take_snapshot(self, index: int | None = None) -> bool:
        """Compact log up to `index` (default: self.last_applied). Returns True if a snapshot was created."""
        raise NotImplementedError
