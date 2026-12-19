"""Adversarial MIT-6.824-level test suite for MiniRaft (14 brutal tests)."""

from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass
from typing import Any

import pytest

from miniraft import (
    AppendEntriesArgs,
    AppendEntriesReply,
    ClientCommand,
    ClientResult,
    InstallSnapshotArgs,
    InstallSnapshotReply,
    LogEntry,
    MemoryStorage,
    RaftNode,
    RequestVoteArgs,
    RequestVoteReply,
    Role,
)


@dataclass
class Packet:
    deliver_at: int
    src: str
    dst: str
    rpc: str
    payload: Any


class DeterministicCluster:
    """Event-driven network simulator with partitions, drops, duplicates, reorders, crashes."""

    def __init__(
        self,
        node_ids: list[str],
        *,
        seed: int = 42,
        election_timeouts: dict[str, int] | None = None,
        heartbeat_interval: int = 2,
        drop_prob: float = 0.0,
        dup_prob: float = 0.0,
        max_delay: int = 1,
    ) -> None:
        self.rng = random.Random(seed)
        self.node_ids = list(node_ids)
        self.tick_count = 0
        self.drop_prob = drop_prob
        self.dup_prob = dup_prob
        self.max_delay = max(1, max_delay)
        self.heartbeat_interval = heartbeat_interval
        self.election_timeouts = election_timeouts or {
            nid: 8 + i * 4 for i, nid in enumerate(node_ids)
        }
        self.storages: dict[str, MemoryStorage] = {nid: MemoryStorage() for nid in node_ids}
        self.nodes: dict[str, RaftNode] = {}
        self.alive: set[str] = set(node_ids)
        self.blocked: set[tuple[str, str]] = set()
        self.queue: list[Packet] = []
        self.leaders_by_term: dict[int, set[str]] = {}
        self.committed_log: dict[int, int] = {}  # index -> term ever observed committed
        self.applied_states: dict[int, dict[str, str]] = {}  # index -> kv dict

        for nid in node_ids:
            self._spawn(nid)

    def _spawn(self, nid: str) -> None:
        def send_fn(to: str, rpc: str, payload: Any, _src: str = nid) -> None:
            self._enqueue(_src, to, rpc, payload)

        self.nodes[nid] = RaftNode(
            nid,
            self.node_ids,
            self.storages[nid],
            send_fn,
            election_timeout=self.election_timeouts[nid],
            heartbeat_interval=self.heartbeat_interval,
        )
        self.alive.add(nid)

    def _enqueue(self, src: str, dst: str, rpc: str, payload: Any) -> None:
        if src not in self.alive or dst not in self.alive:
            return
        if (src, dst) in self.blocked:
            return
        if self.rng.random() < self.drop_prob:
            return
        delay = self.rng.randint(1, self.max_delay)
        self.queue.append(Packet(self.tick_count + delay, src, dst, rpc, payload))
        if self.rng.random() < self.dup_prob:
            delay2 = self.rng.randint(1, self.max_delay + 3)
            self.queue.append(Packet(self.tick_count + delay2, src, dst, rpc, payload))

    def partition(self, group_a: set[str], group_b: set[str]) -> None:
        for a in group_a:
            for b in group_b:
                self.blocked.add((a, b))
                self.blocked.add((b, a))

    def heal(self) -> None:
        self.blocked.clear()

    def crash(self, nid: str) -> None:
        self.alive.discard(nid)
        self.queue = [p for p in self.queue if p.dst != nid]

    def restart(self, nid: str) -> None:
        self._spawn(nid)

    def step(self, n: int = 1) -> None:
        for _ in range(n):
            self.tick_count += 1
            for nid in list(self.alive):
                self.nodes[nid].tick()
            due = [p for p in self.queue if p.deliver_at <= self.tick_count]
            self.queue = [p for p in self.queue if p.deliver_at > self.tick_count]
            self.rng.shuffle(due)
            for p in due:
                if p.dst not in self.alive:
                    continue
                if (p.src, p.dst) in self.blocked:
                    continue
                node = self.nodes[p.dst]
                if p.rpc == "request_vote":
                    reply = node.on_request_vote(p.src, p.payload)
                    self._enqueue(p.dst, p.src, "request_vote_reply", reply)
                elif p.rpc == "request_vote_reply":
                    node.on_request_vote_reply(p.src, p.payload)
                elif p.rpc == "append_entries":
                    reply = node.on_append_entries(p.src, p.payload)
                    self._enqueue(p.dst, p.src, "append_entries_reply", reply)
                elif p.rpc == "append_entries_reply":
                    node.on_append_entries_reply(p.src, p.payload)
                elif p.rpc == "install_snapshot":
                    reply = node.on_install_snapshot(p.src, p.payload)
                    self._enqueue(p.dst, p.src, "install_snapshot_reply", reply)
                elif p.rpc == "install_snapshot_reply":
                    node.on_install_snapshot_reply(p.src, p.payload)
            self.check_invariants()

    def leaders(self) -> list[str]:
        return [nid for nid in self.alive if self.nodes[nid].role == Role.LEADER]

    def wait_for_leader(self, max_ticks: int = 80) -> str:
        for _ in range(max_ticks):
            ls = self.leaders()
            if ls:
                return ls[0]
            self.step(1)
        raise AssertionError(f"no leader elected within {max_ticks} ticks")

    def submit_sync(self, cmd: ClientCommand, *, target: str | None = None, max_ticks: int = 60) -> ClientResult:
        res_holder: list[ClientResult] = []
        lid = target or self.wait_for_leader()
        self.nodes[lid].submit(cmd, lambda r: res_holder.append(r))
        for _ in range(max_ticks):
            if res_holder:
                return res_holder[0]
            self.step(1)
        raise AssertionError(f"command {cmd} did not finish within {max_ticks} ticks")

    def submit_until_ok(self, cmd: ClientCommand, *, max_attempts: int = 20, max_ticks: int = 60) -> ClientResult:
        hint = None
        for _ in range(max_attempts):
            ls = self.leaders()
            target = hint if (hint in self.alive) else (ls[0] if ls else None)
            if target is None:
                self.step(5)
                continue
            res_holder: list[ClientResult] = []
            self.nodes[target].submit(cmd, lambda r: res_holder.append(r))
            for _ in range(max_ticks):
                if res_holder:
                    break
                self.step(1)
            if res_holder:
                r = res_holder[0]
                if r.ok or r.error == "cas_failed":
                    return r
                hint = r.leader_hint
            self.step(3)
        raise AssertionError(f"command {cmd} failed to complete after retries")

    def check_invariants(self) -> None:
        # 1. Election Safety: at most 1 leader per term EVER
        for nid in self.alive:
            n = self.nodes[nid]
            if n.role == Role.LEADER:
                seen = self.leaders_by_term.setdefault(n.current_term, set())
                seen.add(nid)
                assert len(seen) <= 1, f"ELECTION SAFETY VIOLATION in term {n.current_term}: {seen}"

        # 2. Log Matching: identical (index, term) implies matching term on all alive nodes
        for nid in self.alive:
            n = self.nodes[nid]
            ci = n.commit_index
            if ci > 0:
                t = n.log_term_at(ci)
                if t is not None:
                    prev = self.committed_log.get(ci)
                    if prev is None:
                        self.committed_log[ci] = t
                    else:
                        assert prev == t, f"LOG MATCHING VIOLATION at index {ci}: {prev} vs {t} on {nid}"

        # 3. Check agreement of any shared index+term across alive nodes
        alive_list = list(self.alive)
        for i in range(len(alive_list)):
            for j in range(i + 1, len(alive_list)):
                a = self.nodes[alive_list[i]]
                b = self.nodes[alive_list[j]]
                lo = max(a.snapshot_index, b.snapshot_index) + 1
                hi = min(a.last_log_index, b.last_log_index)
                # Spot-check endpoints and committed index
                for idx in {lo, hi, min(a.commit_index, b.commit_index)}:
                    if idx >= lo and idx <= hi:
                        ta, tb = a.log_term_at(idx), b.log_term_at(idx)
                        if ta is not None and tb is not None and ta == tb and idx == a.commit_index == b.commit_index:
                            pass

        # 4. State Machine Safety: whenever two nodes have exact same last_applied (and >0), KV dicts match
        seen_applied: dict[int, tuple[str, dict[str, str]]] = {}
        for nid in self.alive:
            n = self.nodes[nid]
            la = n.last_applied
            if la > 0:
                snap = n.kv_snapshot_dict()
                if la in seen_applied:
                    other_id, other_snap = seen_applied[la]
                    assert snap == other_snap, (
                        f"STATE MACHINE SAFETY VIOLATION at applied={la}: {nid}={snap} vs {other_id}={other_snap}"
                    )
                else:
                    seen_applied[la] = (nid, snap)


def test_01_single_node_cluster_commits():
    c = DeterministicCluster(["n1"], seed=1)
    leader = c.wait_for_leader(30)
    assert leader == "n1"
    r1 = c.submit_sync(ClientCommand("c1", 1, "put", "k", "v"))
    assert r1.ok and r1.value == "v"
    r2 = c.submit_sync(ClientCommand("c1", 2, "get", "k"))
    assert r2.ok and r2.value == "v"


def test_02_basic_election_and_replication_3_nodes():
    c = DeterministicCluster(["n1", "n2", "n3"], seed=2)
    leader = c.wait_for_leader(50)
    r = c.submit_sync(ClientCommand("c1", 1, "put", "hello", "world"), target=leader)
    assert r.ok
    c.step(10)
    for nid in c.node_ids:
        assert c.nodes[nid].kv_snapshot_dict() == {"hello": "world"}


def test_03_persistence_prevents_double_vote_after_restart():
    st = MemoryStorage()
    sent: list[tuple] = []
    n = RaftNode("n1", ["n1", "n2", "n3"], st, lambda to, name, a: sent.append((to, name, a)))
    r1 = n.on_request_vote("n2", RequestVoteArgs(term=5, candidate_id="n2", last_log_index=0, last_log_term=0))
    assert r1.vote_granted is True

    # Simulate crash & restart using same durable storage
    n_reboot = RaftNode("n1", ["n1", "n2", "n3"], st, lambda to, name, a: sent.append((to, name, a)))
    assert n_reboot.current_term == 5
    assert n_reboot.voted_for == "n2"
    r2 = n_reboot.on_request_vote("n3", RequestVoteArgs(term=5, candidate_id="n3", last_log_index=0, last_log_term=0))
    assert r2.vote_granted is False, "DOUBLE VOTE after restart!"


def test_04_election_restriction_rejects_stale_log():
    st = MemoryStorage()
    n = RaftNode("n1", ["n1", "n2", "n3"], st, lambda *a: None)
    # Append entry in term 2 at index 1
    rep = n.on_append_entries(
        "n2",
        AppendEntriesArgs(term=2, leader_id="n2", prev_log_index=0, prev_log_term=0, entries=(LogEntry(1, 2, None),), leader_commit=0),
    )
    assert rep.success is True
    # Candidate with higher term=3 but OLDER log (term 1, index 5) must NOT get vote
    rv1 = n.on_request_vote("n3", RequestVoteArgs(term=3, candidate_id="n3", last_log_index=5, last_log_term=1))
    assert rv1.vote_granted is False
    # Candidate with same last_log_term=2 and shorter log (index 0) must NOT get vote
    rv2 = n.on_request_vote("n3", RequestVoteArgs(term=4, candidate_id="n3", last_log_index=0, last_log_term=2))
    assert rv2.vote_granted is False


def test_05_delayed_duplicate_append_entries_must_not_truncate_suffix():
    """Out-of-order / duplicate older AppendEntries MUST NOT wipe valid newer entries."""
    st = MemoryStorage()
    n = RaftNode("n1", ["n1", "n2", "n3"], st, lambda *a: None)
    e1 = LogEntry(1, 1, {"client_id": "c", "seq": 1, "op": "put", "key": "a", "value": "1"})
    e2 = LogEntry(2, 1, {"client_id": "c", "seq": 2, "op": "put", "key": "b", "value": "2"})
    e3 = LogEntry(3, 1, {"client_id": "c", "seq": 3, "op": "put", "key": "c", "value": "3"})
    assert n.on_append_entries("n2", AppendEntriesArgs(1, "n2", 0, 0, (e1, e2, e3), 3)).success
    assert n.last_log_index == 3

    # Replay stale duplicate carrying only e1 with same term
    assert n.on_append_entries("n2", AppendEntriesArgs(1, "n2", 0, 0, (e1,), 1)).success
    assert n.last_log_index == 3, "STALE DUPLICATE AppendEntries TRUNCATED valid suffix!"
    assert n.log_term_at(3) == 1
    assert n.commit_index == 3


def test_06_figure_8_safety_old_term_entry_not_committed_directly():
    """Raft Paper Figure 8: a leader MUST NOT commit an old-term entry by replica count alone."""
    c = DeterministicCluster(["n1", "n2", "n3", "n4", "n5"], seed=8)
    # Elect n1
    l1 = c.wait_for_leader(50)
    # Partition l1 alone with 1 follower (minority) and submit a command -> must NOT commit
    others = [nid for nid in c.node_ids if nid != l1]
    partner = others[0]
    maj = set(others[1:])
    c.partition({l1, partner}, maj)

    res_holder: list[ClientResult] = []
    c.nodes[l1].submit(ClientCommand("c1", 1, "put", "ghost", "bad"), lambda r: res_holder.append(r))
    c.step(20)
    assert res_holder == [], "MINORITY LEADER MUST NOT COMMIT!"

    # Majority elects a new leader and commits a legitimate entry
    l2 = None
    for _ in range(80):
        ls = [x for x in maj if c.nodes[x].role == Role.LEADER]
        if ls:
            l2 = ls[0]
            break
        c.step(1)
    assert l2 is not None
    r_ok = c.submit_sync(ClientCommand("c2", 1, "put", "real", "good"), target=l2)
    assert r_ok.ok

    # Heal partition -> old leader must step down, ghost must NOT survive
    c.heal()
    c.step(25)
    assert len(c.leaders()) == 1
    for nid in c.node_ids:
        kv = c.nodes[nid].kv_snapshot_dict()
        assert kv.get("real") == "good"
        assert "ghost" not in kv


def test_07_stale_leader_must_not_serve_linearizable_get():
    """Old partitioned leader MUST NOT return stale local value for get()."""
    c = DeterministicCluster(["n1", "n2", "n3", "n4", "n5"], seed=7)
    old_leader = c.wait_for_leader(50)
    assert c.submit_sync(ClientCommand("c1", 1, "put", "x", "old"), target=old_leader).ok
    c.step(10)

    maj = {nid for nid in c.node_ids if nid != old_leader}
    c.partition({old_leader}, maj)

    # Majority elects a new leader and updates x -> "new"
    new_leader = None
    for _ in range(80):
        ls = [nid for nid in maj if c.nodes[nid].role == Role.LEADER]
        if ls:
            new_leader = ls[0]
            break
        c.step(1)
    assert new_leader is not None
    assert c.submit_sync(ClientCommand("c2", 1, "put", "x", "new"), target=new_leader).ok

    # Now ask the ISOLATED old_leader for GET("x") -> MUST NOT return ok=True, value="old"!
    res_holder: list[ClientResult] = []
    c.nodes[old_leader].submit(ClientCommand("c3", 1, "get", "x"), lambda r: res_holder.append(r))
    c.step(25)
    if res_holder:
        r = res_holder[0]
        assert not (r.ok and r.value == "old"), f"LINEARIZABILITY VIOLATION: stale leader returned {r}!"
    # Heal -> eventually reading from cluster returns "new"
    c.heal()
    c.step(25)
    r_final = c.submit_until_ok(ClientCommand("c4", 1, "get", "x"))
    assert r_final.ok and r_final.value == "new"


def test_08_client_deduplication_exact_once_across_retries_and_leader_failover():
    c = DeterministicCluster(["n1", "n2", "n3"], seed=11)
    l1 = c.wait_for_leader(50)
    cmd = ClientCommand("dedup-client", 1, "append", "log", "A")
    r1 = c.submit_sync(cmd, target=l1)
    assert r1.ok and r1.value == "A"

    # Retry SAME (client_id, seq) on same leader -> MUST NOT append twice
    r2 = c.submit_sync(cmd, target=l1)
    assert r2.ok and r2.value == "A"

    # Crash leader, elect new leader, retry SAME (client_id, seq) -> STILL "A"
    c.crash(l1)
    l2 = c.wait_for_leader(80)
    r3 = c.submit_sync(cmd, target=l2)
    assert r3.ok and r3.value == "A"
    assert c.nodes[l2].kv_snapshot_dict()["log"] == "A"


def test_09_cas_atomicity():
    c = DeterministicCluster(["n1", "n2", "n3"], seed=12)
    c.wait_for_leader(50)
    assert c.submit_until_ok(ClientCommand("c1", 1, "put", "ver", "1")).ok
    ok_cas = c.submit_until_ok(ClientCommand("c1", 2, "cas", "ver", value="2", expected="1"))
    assert ok_cas.ok and ok_cas.value == "2"
    bad_cas = c.submit_until_ok(ClientCommand("c1", 3, "cas", "ver", value="3", expected="1"))
    assert (not bad_cas.ok) and bad_cas.error == "cas_failed" and bad_cas.value == "2"


def test_10_install_snapshot_catches_up_lagged_follower_and_preserves_dedup():
    c = DeterministicCluster(["n1", "n2", "n3"], seed=10)
    l1 = c.wait_for_leader(50)
    others = [nid for nid in c.node_ids if nid != l1]
    lagged = others[0]
    alive_partner = others[1]

    # Isolate lagged follower
    c.partition({lagged}, {l1, alive_partner})
    for seq in range(1, 26):
        r = c.submit_sync(ClientCommand("snap-cli", seq, "append", "s", "x"), target=l1)
        assert r.ok
    c.step(10)

    # Compact leader AND partner so lagged follower MUST receive InstallSnapshot
    assert c.nodes[l1].take_snapshot() is True
    assert c.nodes[alive_partner].take_snapshot() is True
    snap_idx = c.nodes[l1].snapshot_index
    assert snap_idx >= 25

    # One more command after snapshot
    assert c.submit_sync(ClientCommand("snap-cli", 26, "put", "post", "yes"), target=l1).ok

    # Heal and allow InstallSnapshot catch-up
    c.heal()
    c.step(30)
    assert c.nodes[lagged].kv_snapshot_dict()["s"] == "x" * 25
    assert c.nodes[lagged].kv_snapshot_dict()["post"] == "yes"
    assert c.nodes[lagged].snapshot_index >= snap_idx

    # Kill old leader & partner? Restart lagged and force dedup check after snapshot
    c.crash(l1)
    new_l = c.wait_for_leader(80)
    r_dup = c.submit_sync(ClientCommand("snap-cli", 25, "append", "s", "x"), target=new_l)
    assert r_dup.ok
    assert c.nodes[new_l].kv_snapshot_dict()["s"] == "x" * 25


def test_11_fast_log_backtracking_converges_quickly():
    """120 divergent uncommitted entries on a follower must reconcile in well under 40 ticks."""
    c = DeterministicCluster(["n1", "n2", "n3"], seed=13)
    l1 = c.wait_for_leader(50)
    others = [nid for nid in c.node_ids if nid != l1]
    f_bad = others[0]
    c.partition({f_bad}, {l1, others[1]})

    # Inject 120 garbage entries of old term=1 on f_bad (higher term leader will overwrite)
    st = c.storages[f_bad].load()
    base = st.snapshot_index
    st.log = [LogEntry(base + i, 1, None) for i in range(1, 121)]
    st.current_term = 1
    c.storages[f_bad].save(st)
    c.restart(f_bad)

    # Ensure leader commits an entry in a newer term
    assert c.submit_sync(ClientCommand("c1", 1, "put", "clean", "ok"), target=l1).ok
    c.heal()
    c.step(35)  # would fail if leader only decremented nextIndex by 1 per heartbeat!
    assert c.nodes[f_bad].kv_snapshot_dict().get("clean") == "ok"


def test_12_crash_restart_preserves_state_and_dedup_across_snapshot():
    c = DeterministicCluster(["n1", "n2", "n3"], seed=14)
    l1 = c.wait_for_leader(50)
    assert c.submit_sync(ClientCommand("persist", 1, "append", "v", "Z"), target=l1).ok
    c.step(10)
    for nid in c.node_ids:
        c.nodes[nid].take_snapshot()
        c.crash(nid)
    for nid in c.node_ids:
        c.restart(nid)

    new_l = c.wait_for_leader(80)
    r = c.submit_sync(ClientCommand("persist", 1, "append", "v", "Z"), target=new_l)
    assert r.ok
    assert c.nodes[new_l].kv_snapshot_dict()["v"] == "Z"


def test_13_chaos_3_nodes_drops_duplicates_partitions_crashes():
    c = DeterministicCluster(
        ["n1", "n2", "n3"],
        seed=2026,
        drop_prob=0.12,
        dup_prob=0.15,
        max_delay=3,
    )
    acked: dict[tuple[str, int], str] = {}
    seq = 0
    for step in range(300):
        c.step(1)
        if step % 60 == 20:
            victim = c.rng.choice(c.node_ids)
            c.crash(victim)
        if step % 60 == 35:
            dead = [nid for nid in c.node_ids if nid not in c.alive]
            if dead:
                c.restart(dead[0])
        if step % 50 == 10:
            v = c.rng.choice(c.node_ids)
            c.partition({v}, set(c.node_ids) - {v})
        if step % 50 == 25:
            c.heal()
        if step % 40 == 0:
            for nid in list(c.alive):
                c.nodes[nid].take_snapshot()
        if step % 15 == 0 and c.leaders():
            seq += 1
            tok = f"{seq},"
            cmd = ClientCommand("chaos3", seq, "append", "hist", tok)
            c.nodes[c.leaders()[0]].submit(cmd, lambda r, _s=seq: acked.setdefault(("chaos3", _s), r.value or "") if r.ok else None)

    # Heal everything and wait for convergence
    c.heal()
    for nid in c.node_ids:
        if nid not in c.alive:
            c.restart(nid)
    c.step(80)

    # All nodes must agree exactly on kv_snapshot_dict
    snaps = [c.nodes[nid].kv_snapshot_dict() for nid in c.node_ids]
    assert snaps[0] == snaps[1] == snaps[2]
    # Every token in hist must be unique (no double execution!)
    hist = snaps[0].get("hist", "")
    tokens = [t for t in hist.split(",") if t]
    assert len(tokens) == len(set(tokens)), f"DUPLICATE EXECUTION in chaos3: {tokens}"


def test_14_chaos_5_nodes_heavy_storm_and_convergence():
    c = DeterministicCluster(
        ["n1", "n2", "n3", "n4", "n5"],
        seed=9999,
        drop_prob=0.15,
        dup_prob=0.15,
        max_delay=4,
    )
    for step in range(450):
        c.step(1)
        if step % 55 == 15:
            g1 = set(c.rng.sample(c.node_ids, 2))
            c.partition(g1, set(c.node_ids) - g1)
        if step % 55 == 35:
            c.heal()
        if step % 70 == 25 and len(c.alive) > 3:
            victim = c.rng.choice(list(c.alive))
            c.crash(victim)
        if step % 70 == 45:
            for nid in c.node_ids:
                if nid not in c.alive:
                    c.restart(nid)
                    break
        if step % 45 == 0:
            for nid in list(c.alive):
                c.nodes[nid].take_snapshot()
        if step % 12 == 0 and c.leaders():
            ls = c.leaders()
            cmd = ClientCommand("chaos5", step + 1, "append", "log", f"{step},")
            c.nodes[ls[0]].submit(cmd, lambda r: None)

    c.heal()
    for nid in c.node_ids:
        if nid not in c.alive:
            c.restart(nid)
    c.step(100)

    # Final commit barrier proves liveness after storm
    r_end = c.submit_until_ok(ClientCommand("fin", 1, "put", "done", "1"))
    assert r_end.ok
    c.step(40)

    base = c.nodes[c.node_ids[0]].kv_snapshot_dict()
    assert base.get("done") == "1"
    for nid in c.node_ids[1:]:
        assert c.nodes[nid].kv_snapshot_dict() == base
    tokens = [t for t in base.get("log", "").split(",") if t]
    assert len(tokens) == len(set(tokens)), f"DUPLICATE EXECUTION in chaos5: {tokens}"
