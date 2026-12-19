#!/usr/bin/env python3
"""Summarize Harbor Terminal-Bench trial outputs (Freehand vs Pi)."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path


def parse_trial(result_path: Path) -> dict | None:
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    task_name = data.get("task_name") or result_path.parent.name
    # Strip org prefix if present (e.g. terminal-bench/wal-recovery-ordering)
    task_id = task_name.split("/")[-1]

    agent_info = data.get("agent_info") or {}
    harness = agent_info.get("name") or data.get("agent") or "unknown"
    if "freehand" in str(harness).lower():
        harness = "freehand"
    elif "pi" in str(harness).lower():
        harness = "pi"

    verifier_result = data.get("verifier_result") or {}
    rewards = verifier_result.get("rewards") or {}
    reward = rewards.get("reward")
    if reward is None:
        reward = verifier_result.get("reward")

    passed = False
    if isinstance(reward, (int, float)):
        passed = reward >= 1.0
    elif isinstance(reward, bool):
        passed = reward

    # Extract timing and token/cost if present
    agent_exec = data.get("agent_execution") or {}
    duration = agent_exec.get("duration_sec") or data.get("duration_sec")

    agent_result = data.get("agent_result") or {}
    n_input = agent_result.get("n_input_tokens")
    n_output = agent_result.get("n_output_tokens")
    cost_usd = agent_result.get("cost_usd")

    exc = data.get("exception_info")
    status = "passed" if passed else ("error" if exc else "failed")

    return {
        "task_id": task_id,
        "harness": harness,
        "passed": passed,
        "reward": reward,
        "status": status,
        "duration_sec": duration,
        "n_input_tokens": n_input,
        "n_output_tokens": n_output,
        "cost_usd": cost_usd,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default="tb-results")
    args = parser.parse_args()

    root = Path(args.results_dir)
    rows: list[dict] = []
    for path in sorted(root.rglob("result.json")):
        # Skip job-level result.json which lacks task_name/verifier_result
        parsed = parse_trial(path)
        if not parsed:
            continue
        if parsed["reward"] is None and parsed["status"] == "failed" and path.parent.name.startswith("tb-"):
            continue
        rows.append(parsed)

    # Deduplicate by (task_id, harness) keeping the latest
    dedup: dict[tuple[str, str], dict] = {}
    for r in rows:
        dedup[(r["task_id"], r["harness"])] = r
    rows = list(dedup.values())

    by_harness: dict[str, list[dict]] = defaultdict(list)
    by_task: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        by_harness[r["harness"]].append(r)
        by_task[r["task_id"]][r["harness"]] = r

    harnesses = sorted(by_harness.keys())

    print("## Terminal-Bench 4 (Harbor) Summary: Freehand vs Pi\n")
    if not rows:
        print("No trial `result.json` files found. Check individual job logs for errors.")
        return 0

    print("| Harness | Total | Passed | Pass Rate | Mean Cost (USD) |")
    print("| --- | ---: | ---: | ---: | ---: |")
    for h in harnesses:
        hr = by_harness[h]
        total = len(hr)
        passed = sum(1 for r in hr if r["passed"])
        rate = (passed / total * 100.0) if total else 0.0
        costs = [float(r["cost_usd"]) for r in hr if isinstance(r.get("cost_usd"), (int, float))]
        avg_cost = f"${sum(costs)/len(costs):.4f}" if costs else "-"
        print(f"| `{h}` | {total} | {passed}/{total} | {rate:.1f}% | {avg_cost} |")
    print()

    cols = " | ".join(f"`{h}`" for h in harnesses)
    sep = " | ".join("---" for _ in harnesses)
    print("### Side-by-Side Task Results\n")
    print(f"| Task | {cols} |")
    print(f"| --- | {sep} |")
    for task_id in sorted(by_task.keys()):
        cells = []
        for h in harnesses:
            r = by_task[task_id].get(h)
            if not r:
                cells.append("-")
            else:
                reward_str = f"r={r['reward']}" if r["reward"] is not None else "r=?"
                cells.append(f"`{r['status']}` ({reward_str})")
        print(f"| `{task_id}` | {' | '.join(cells)} |")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
