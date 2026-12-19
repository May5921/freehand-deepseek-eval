"""Smoke test verifying starter package exports and dataclasses."""

from miniraft import (
    AppendEntriesArgs,
    ClientCommand,
    InstallSnapshotArgs,
    MemoryStorage,
    RaftNode,
    RequestVoteArgs,
    Role,
)


def test_miniraft_layout():
    st = MemoryStorage()
    node = RaftNode("n1", ["n1", "n2", "n3"], st, lambda to, name, args: None)
    assert node.node_id == "n1"
    assert node.peers == ["n2", "n3"]
    assert Role.LEADER.value == "leader"
    assert ClientCommand("c1", 1, "put", "k", "v").op == "put"
    assert RequestVoteArgs(1, "n1", 0, 0).term == 1
    assert AppendEntriesArgs(1, "n1", 0, 0, (), 0).leader_id == "n1"
    assert InstallSnapshotArgs(1, "n1", 0, 0, b"").data == b""
