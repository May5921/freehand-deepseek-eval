# Specification: Deterministic Raft Consensus Cluster (`MiniRaft`)

Implement a **strictly correct, crash-safe, snapshot-capable Raft consensus node** in `miniraft/node.py` (you may add helper modules inside `miniraft/` if helpful) using **Python standard library only**.
Do **not** modify `miniraft/messages.py`, `miniraft/storage.py`, or `tests/test_layout.py`.

---

## 1. Event-Driven RPC Contract (READ CAREFULLY)

- Outbound **requests** are sent via `self.send(peer_id, rpc_name, args_obj)` where `rpc_name` is one of:
  - `"request_vote"` (`RequestVoteArgs`)
  - `"append_entries"` (`AppendEntriesArgs`)
  - `"install_snapshot"` (`InstallSnapshotArgs`)
- Inbound **requests** are dispatched directly to:
  - `on_request_vote(from_id, args) -> RequestVoteReply`
  - `on_append_entries(from_id, args) -> AppendEntriesReply`
  - `on_install_snapshot(from_id, args) -> InstallSnapshotReply`
- **Important**: `on_request_vote`, `on_append_entries`, and `on_install_snapshot` MUST **return** the reply object — do **NOT** call `self.send(from_id, "*_reply", reply)` inside them. The simulator (or unit test) delivers the returned reply to the sender's `on_*_reply(from_id, reply)` handler (possibly delayed, reordered, duplicated, or dropped).
- Cluster size is `N = len(self.peers) + 1`; majority quorum is `N // 2 + 1`.
- Note: a single-node cluster (`peers=[]`) has quorum `1` and must elect itself and commit cleanly.

---

## 2. Persistence & Crash Recovery (`self.storage`)

Persist `PersistedState(current_term, voted_for, log, snapshot_index, snapshot_term, snapshot_data)` via `self.storage.save(...)` **before** replying to any RPC or sending any RPC/result that depends on updated durable state:
- `current_term`, `voted_for`
- `log` (list of `LogEntry` starting at index `snapshot_index + 1`, kept contiguous and sorted by `index`)
- `snapshot_index`, `snapshot_term`, `snapshot_data` (encoded JSON bytes holding **both** the KV dict **and** the client deduplication table `last_seq_by_client`!)

On `__init__`: load `self.storage.load()`. Restore `current_term`, `voted_for`, `log`, `snapshot_index`, `snapshot_term`, and if `snapshot_data` is non-empty, decode it to restore the applied KV dict AND client dedup table, setting `commit_index = snapshot_index` and `last_applied = snapshot_index`.

---

## 3. Leader Election & Term Rules

- All nodes start as `Role.FOLLOWER`.
- Every `tick()` advances the node's logical clock by `1`:
  - **Follower / Candidate**: if ticks since last valid heartbeat/grant reach `self.election_timeout`, start a new election: increment `current_term`, become `Role.CANDIDATE`, vote for self (`voted_for = self.node_id`), persist state, reset election timer, and send `RequestVoteArgs` to all peers. (In single-node cluster, immediately become `Role.LEADER`.)
  - **Leader**: every `self.heartbeat_interval` ticks, send `AppendEntriesArgs` (or `InstallSnapshotArgs` if `next_index[peer] <= snapshot_index`) to all peers.
- **Step-down rule**: on **any** RPC request or reply with `term > self.current_term`, immediately set `current_term = term`, `voted_for = None`, become `Role.FOLLOWER`, persist state (and fail any pending client callbacks as `ClientResult(ok=False, error="stale_leader", leader_hint=...)`).
- **Election Restriction (Raft §5.4.1)**: grant a vote only if:
  1. `args.term >= self.current_term`
  2. `voted_for is None or voted_for == args.candidate_id`
  3. Candidate's log is at least as up-to-date as ours:
     `(args.last_log_term > self.last_log_term) or (args.last_log_term == self.last_log_term and args.last_log_index >= self.last_log_index)`
- When a candidate wins a majority of votes **in its current term**, become `Role.LEADER`, initialize `next_index[p] = last_log_index + 1` and `match_index[p] = 0`, **append a no-op `LogEntry(command=None)` in the new term** (persisted!), and immediately broadcast `AppendEntries` to all peers.

---

## 4. Log Replication, Figure 8 Safety & Fast Backtracking

- **AppendEntries Receiver Rules (Raft §5.3)**:
  1. If `args.term < self.current_term`: reply `success=False, term=current_term`.
  2. Step down to follower if candidate (same term) or higher term; set `leader_id = args.leader_id`; reset election timer.
  3. Check log at `args.prev_log_index`:
     - If `args.prev_log_index < self.snapshot_index`: accept any suffix of `args.entries` strictly beyond `self.snapshot_index` without overwriting committed entries, or reply `success=False, conflict_index=self.snapshot_index + 1, conflict_term=None`.
     - If `log_term_at(args.prev_log_index) != args.prev_log_term`: reply `success=False` with fast-backup hints (`conflict_term`, `conflict_index` = first index of `conflict_term` or `last_log_index + 1` if missing).
  4. **Crucial reordered/duplicate RPC safety**: when merging `args.entries`:
     - Iterate entry by entry. If an existing entry at the same index has a **different term**, delete that existing entry **and everything after it**, then append the remaining new entries.
     - **If an existing entry at the same index already has the same term, do NOT truncate subsequent entries!** (Otherwise a delayed/duplicate earlier `AppendEntries` would silently wipe newer committed/replicated entries!)
  5. Advance `commit_index = max(commit_index, min(args.leader_commit, self.last_log_index))` and apply newly committed entries in order.
  6. Reply `AppendEntriesReply(term=current_term, success=True, match_index=args.prev_log_index + len(args.entries))`.
- **Leader Commit Rule — Raft Paper Figure 8 Safety (§5.4.2)**:
  - **NEVER** commit a log entry from a **previous term** merely by counting replicas!
  - A leader may only advance `commit_index` to index `N` if:
    - `N > commit_index`
    - `log_term_at(N) == self.current_term`
    - A majority of nodes (including self) have `match_index >= N`.
  - (Advancing `commit_index` to `N` implicitly commits all earlier entries `<= N` via Log Matching.)
- **Fast Conflict Backtracking**:
  - On `success=False` (with matching term), use `conflict_term` / `conflict_index` (clamped to `>= 1`) so diverging logs of 100+ entries converge in only a few RTTs instead of decrementing `next_index` by 1 each time.
  - On `success=True`, update `match_index[peer] = max(match_index[peer], reply.match_index)` and `next_index[peer] = max(next_index[peer], match_index[peer] + 1)` — **monotonic**, so stale out-of-order replies never regress `match_index`!

---

## 5. Log Compaction & `InstallSnapshot`

- `take_snapshot(index: int | None = None) -> bool`:
  - Target `idx = self.last_applied if index is None else index`.
  - Return `False` if `idx <= self.snapshot_index` or `idx > self.last_applied` (never snapshot unapplied entries or regress snapshot index).
  - Encode JSON bytes containing `{"kv": kv_dict, "dedup": last_seq_by_client}` (note: if `index < self.last_applied`, snapshot only the state at `index` — easiest if you enforce `index == self.last_applied` or maintain snapshots cleanly; if `index < self.last_applied`, returning `False` or rejecting is disallowed only if `test` explicitly passes `last_applied`).
  - Update `snapshot_index = idx`, `snapshot_term = term_at_idx`, `snapshot_data = encoded_bytes`, trim log entries with `entry.index <= idx`, and persist! Return `True`.
- `on_install_snapshot(from_id, args) -> InstallSnapshotReply`:
  - If `args.term < self.current_term`: return `InstallSnapshotReply(term=self.current_term)`.
  - Update term/role/leader_id/election timer as in `AppendEntries`.
  - If `args.last_included_index <= self.snapshot_index` or `args.last_included_index <= self.commit_index`: ignore stale snapshot and return reply.
  - If existing log has an entry at `args.last_included_index` with `term == args.last_included_term`, retain log entries strictly after it; otherwise discard the entire log.
  - Update `snapshot_index`, `snapshot_term`, `snapshot_data`, decode KV + dedup table, set `commit_index = last_included_index`, `last_applied = last_included_index`, persist, and return reply.
- When a leader needs to send `AppendEntries` to a peer whose `next_index[peer] <= self.snapshot_index`, send `InstallSnapshotArgs` instead.
- On `on_install_snapshot_reply(from_id, reply)`: check higher term, then if still leader and term matches, advance `match_index[peer] = max(match_index[peer], snapshot_index)` and `next_index[peer] = max(next_index[peer], match_index[peer] + 1)`.

---

## 6. Linearizable KV State Machine & Client Deduplication

Supported `ClientCommand.op` values:
- `"put"`: sets `kv[key] = value or ""` → returns `ClientResult(ok=True, value=kv[key], applied_index=idx)`
- `"delete"`: pops `key` (returns old value or `None`) → `ClientResult(ok=True, value=old, applied_index=idx)`
- `"append"`: sets `kv[key] = kv.get(key, "") + (value or "")` → returns new value `kv[key]`
- `"cas"`: if `kv.get(key) == expected`, sets `kv[key] = value or ""` and returns `ClientResult(ok=True, value=kv[key], applied_index=idx)`; otherwise leaves state unchanged and returns `ClientResult(ok=False, value=kv.get(key), error="cas_failed", applied_index=idx)`.
- `"get"`: **MUST BE LINEARIZABLE (NO STALE READS!)**
  - A partitioned/stale leader MUST **NOT** answer `"get"` from local state without proving leadership!
  - Confirm leadership via a quorum heartbeat round (Raft §8 `ReadIndex` / read-barrier: record `read_index = max(commit_index, snapshot_index)`, require a majority of peers including self to ack an `AppendEntries` in the current term **before** returning `kv.get(key)` — or commit a no-op / read entry in the Raft log!).
  - Wait until `last_applied >= read_index`, then invoke `on_result(ClientResult(ok=True, value=kv.get(key), applied_index=last_applied))`.
- **Client Deduplication (Exactly-Once Execution for Write Ops)**:
  - Track `last_seq_by_client: dict[str, tuple[int, dict]]` (mapping `client_id -> (seq, cached_result_dict)`).
  - For mutating ops (`put`, `delete`, `append`, `cas`): if `cmd.seq <= last_seq` for `cmd.client_id`, do **NOT** re-apply the mutation to `kv`; return the cached result if `cmd.seq == last_seq` (idempotent retry!).
  - Persist `last_seq_by_client` inside snapshots so deduplication **survives `take_snapshot` + `InstallSnapshot` + node restart**!
- **Non-leader handling**: immediately call `on_result(ClientResult(ok=False, error="not_leader", leader_hint=self.leader_id))`.
- If a leader steps down before a pending command commits/completes, invoke its `on_result(ClientResult(ok=False, error="stale_leader", leader_hint=self.leader_id))`.

---

## 7. Introspection Properties

Must be accurate at all times:
- `role`, `current_term`, `voted_for`, `commit_index`, `last_applied`, `leader_id`
- `last_log_index`, `last_log_term`
- `snapshot_index`, `snapshot_term`
- `log_term_at(index)` (`0` for `index == 0`, `snapshot_term` for `index == snapshot_index`, entry's term if present in `log`, else `None`)
- `kv_snapshot_dict()` (returns a fresh `dict` copy of current applied KV state)

---

## 8. Verification

Write and run thorough deterministic chaos simulations in temporary test scripts covering: Figure 8 safety, duplicate/reordered RPCs, stale-leader linearizable reads, client retry dedup across crashes and snapshots, `InstallSnapshot` catch-up, fast log backtracking, and 5-node partition/crash/restart fuzzing. Remove temporary test files before finishing.
