#!/usr/bin/env python3
"""Aggregate Freehand vs Pi evaluation result JSON files into a Markdown report."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default="results")
    args = parser.parse_args()

    results_dir = Path(args.results_dir)
    rows: list[dict] = []
    for path in sorted(results_dir.rglob("result.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data.setdefault("harness", "freehand")
            rows.append(data)
        except Exception:
            continue

    by_harness: dict[str, list[dict]] = defaultdict(list)
    by_task: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        h = r["harness"]
        by_harness[h].append(r)
        by_task[r["id"]][h] = r

    harnesses = sorted(by_harness.keys())

    print("## Evaluation Summary: Freehand vs Pi\n")
    if harnesses:
        print("| Harness | Total | Passed (Pass@1) | Mean Duration (s) | Status Breakdown |")
        print("| --- | ---: | ---: | ---: | --- |")
        for h in harnesses:
            h_rows = by_harness[h]
            total = len(h_rows)
            passed = sum(1 for r in h_rows if r.get("passed"))
            rate = (passed / total * 100.0) if total else 0.0
            avg_sec = (sum(float(r.get("duration_sec", 0.0)) for r in h_rows) / total) if total else 0.0
            statuses = Counter(r.get("status", "unknown") for r in h_rows)
            dist = ", ".join(f"`{k}`: {v}" for k, v in sorted(statuses.items()))
            print(f"| `{h}` | {total} | {passed}/{total} ({rate:.1f}%) | {avg_sec:.1f} | {dist} |")
        print()

    if by_task and harnesses:
        cols = " | ".join(f"`{h}`" for h in harnesses)
        sep = " | ".join("---" for _ in harnesses)
        print("### Side-by-Side Task Results\n")
        print(f"| Task | Category | {cols} |")
        print(f"| --- | --- | {sep} |")
        for task_id in sorted(by_task.keys()):
            sample = next(iter(by_task[task_id].values()))
            cells = []
            for h in harnesses:
                r = by_task[task_id].get(h)
                if not r:
                    cells.append("-")
                else:
                    cells.append(f"`{r.get('status')}` ({r.get('duration_sec', 0):.1f}s)")
            print(f"| `{task_id}` | {sample.get('category', '')} | {' | '.join(cells)} |")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
