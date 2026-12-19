#!/usr/bin/env python3
"""Aggregate Freehand shard result JSON files into a Markdown report."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default="results")
    args = parser.parse_args()

    results_dir = Path(args.results_dir)
    rows: list[dict] = []
    for path in sorted(results_dir.rglob("result.json")):
        try:
            rows.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            continue

    rows.sort(key=lambda r: r.get("id", ""))
    total = len(rows)
    passed = sum(1 for r in rows if r.get("passed"))
    rate = (passed / total * 100.0) if total else 0.0
    avg_sec = (sum(float(r.get("duration_sec", 0.0)) for r in rows) / total) if total else 0.0
    statuses = Counter(r.get("status", "unknown") for r in rows)

    print("## Freehand Evaluation Summary\n")
    print(f"- **Total tasks**: {total}")
    print(f"- **Passed (Pass@1)**: {passed}/{total} ({rate:.1f}%)")
    print(f"- **Mean duration**: {avg_sec:.1f}s")
    if statuses:
        dist = ", ".join(f"`{k}`: {v}" for k, v in sorted(statuses.items()))
        print(f"- **Status breakdown**: {dist}")
    print()

    if rows:
        print("| Task | Category | Status | Duration (s) | Agent Exit | Verify Exit |")
        print("| --- | --- | --- | ---: | ---: | ---: |")
        for r in rows:
            print(
                f"| `{r.get('id')}` | {r.get('category', '')} | `{r.get('status')}` | "
                f"{r.get('duration_sec', 0):.1f} | {r.get('exit_code')} | {r.get('verify_exit_code')} |"
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
