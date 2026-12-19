#!/usr/bin/env python3
"""Run one trial of the MiniRaft MIT-6.824-level benchmark (Freehand vs Pi)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

PRICE_INPUT_MISS = 0.15
PRICE_CACHE_HIT = 0.003
PRICE_OUTPUT = 0.60


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    timeout: int | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def ensure_bin(name: str) -> str:
    check = run_cmd(["which", name])
    if check.returncode == 0 and check.stdout.strip():
        return check.stdout.strip()
    raise SystemExit(f"{name} binary not found in PATH")


def ensure_pi_models_config(api_base: str, api_key_env: str, model: str) -> None:
    cfg_dir = Path.home() / ".pi" / "agent"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "providers": {
            "custom": {
                "baseUrl": api_base.rstrip("/"),
                "api": "openai-completions",
                "apiKey": f"${api_key_env}",
                "models": [
                    {
                        "id": model,
                        "name": model,
                        "contextWindow": 1000000,
                        "maxTokens": 65536,
                        "input": ["text"],
                        "reasoning": True,
                        "compat": {
                            "requiresReasoningContentOnAssistantMessages": True,
                            "thinkingFormat": "deepseek",
                        },
                    }
                ],
            }
        }
    }
    (cfg_dir / "models.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def parse_pytest_counts(output: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "errors": 0}
    for k, pat in (("passed", r"(\d+)\s+passed"), ("failed", r"(\d+)\s+failed"), ("errors", r"(\d+)\s+errors?")):
        m = re.findall(pat, output)
        if m:
            counts[k] = int(m[-1])
    counts["total"] = counts["passed"] + counts["failed"] + counts["errors"]
    return counts


def parse_diff_stats(work_dir: Path) -> dict[str, int]:
    status = run_cmd(["git", "status", "--porcelain"], cwd=work_dir, timeout=15)
    numstat = run_cmd(["git", "diff", "--numstat"], cwd=work_dir, timeout=15)
    added = deleted = 0
    files: set[str] = set()
    for line in numstat.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            if parts[0].isdigit():
                added += int(parts[0])
            if parts[1].isdigit():
                deleted += int(parts[1])
            files.add(parts[2])
    for line in status.stdout.splitlines():
        if len(line) >= 4:
            fname = line[3:].strip()
            if fname:
                files.add(fname)
            if line[:2] == "??" and (work_dir / fname).is_file():
                try:
                    added += len((work_dir / fname).read_text(encoding="utf-8", errors="ignore").splitlines())
                except Exception:
                    pass
    return {"files_changed": len(files), "lines_added": added, "lines_deleted": deleted}


def parse_pi_metrics(stdout: str) -> dict[str, int | float | None]:
    turns = tool_calls = tin = tcache = tout = 0
    saw_usage = False
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except Exception:
            continue
        etype = evt.get("type", "")
        if etype in ("tool_execution_start", "tool_call"):
            tool_calls += 1
        if etype == "turn_end":
            turns += 1
            msg = evt.get("message") or {}
            u = msg.get("usage") or evt.get("usage")
            if isinstance(u, dict):
                saw_usage = True
                tin += int(u.get("input") or u.get("input_tokens") or u.get("prompt_tokens") or 0)
                tcache += int(u.get("cacheRead") or u.get("cached_tokens") or u.get("cache_read_input_tokens") or 0)
                tout += int(u.get("output") or u.get("output_tokens") or u.get("completion_tokens") or 0)
    cost = (tin * PRICE_INPUT_MISS + tcache * PRICE_CACHE_HIT + tout * PRICE_OUTPUT) / 1e6 if saw_usage else None
    return {
        "turns": turns or None,
        "tool_calls": tool_calls or None,
        "uncached_input_tokens": tin if saw_usage else None,
        "cached_tokens": tcache if saw_usage else None,
        "output_tokens": tout if saw_usage else None,
        "cost_usd": round(cost, 6) if cost is not None else None,
    }


def parse_freehand_metrics() -> dict[str, int | float | None]:
    turns = tool_calls = tin = tcache = tout = None
    state_root = Path.home() / ".freehand"
    if state_root.exists():
        metas = sorted(state_root.rglob("meta.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if metas:
            try:
                m = json.loads(metas[0].read_text(encoding="utf-8"))
                turns = m.get("turns")
                tool_calls = m.get("tool_calls")
                raw_in = m.get("input_tokens", m.get("n_input_tokens"))
                tcache = m.get("cached_tokens", m.get("n_cache_tokens")) or 0
                tout = m.get("output_tokens", m.get("n_output_tokens"))
                if isinstance(raw_in, (int, float)):
                    tin = max(0, int(raw_in) - int(tcache))
            except Exception:
                pass
    cost = None
    if isinstance(tin, int) and isinstance(tout, int):
        cost = (tin * PRICE_INPUT_MISS + int(tcache or 0) * PRICE_CACHE_HIT + tout * PRICE_OUTPUT) / 1e6
    return {
        "turns": turns,
        "tool_calls": tool_calls,
        "uncached_input_tokens": tin,
        "cached_tokens": tcache,
        "output_tokens": tout,
        "cost_usd": round(cost, 6) if cost is not None else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--harness", choices=["freehand", "pi"], required=True)
    parser.add_argument("--trial", type=int, default=1)
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--api-base", default="https://api.deepseek.com/v1")
    parser.add_argument("--api-key-env", default="DEEPSEEK_API_KEY")
    parser.add_argument("--timeout-sec", type=int, default=1200)
    parser.add_argument("--out-dir", default="results")
    args = parser.parse_args()

    bench_dir = Path("benchmarks/lh_miniraft").resolve()
    starter_dir = bench_dir / "starter"
    spec_text = (bench_dir / "SPEC.md").read_text(encoding="utf-8")
    eval_test_src = bench_dir / "eval_tests" / "test_miniraft_adversarial.py"

    work_dir = Path("/tmp") / f"miniraft-{args.harness}-t{args.trial}"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    shutil.copytree(starter_dir, work_dir)
    run_cmd(["git", "init", "-b", "main"], cwd=work_dir)
    run_cmd(["git", "config", "user.email", "eval@example.com"], cwd=work_dir)
    run_cmd(["git", "config", "user.name", "eval"], cwd=work_dir)
    run_cmd(["git", "add", "."], cwd=work_dir)
    run_cmd(["git", "commit", "-m", "miniraft starter"], cwd=work_dir)

    out_dir = Path(args.out_dir) / args.harness / f"trial-{args.trial}"
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.harness == "pi":
        ensure_pi_models_config(args.api_base, args.api_key_env, args.model)
    harness_bin = ensure_bin(args.harness)

    prompt = (
        f"You are working in the repository root ({work_dir}). "
        f"Implement the full MiniRaft specification below using Python standard library only. "
        f"Write thorough deterministic chaos simulation tests (Figure 8, stale leader reads, reordered/duplicate RPCs, "
        f"InstallSnapshot catch-up, client dedup across snapshots and crashes, fast backtracking, 3- and 5-node packet storms), "
        f"debug until rock solid, and remove temporary test files before finishing.\n\n"
        f"{spec_text}"
    )

    if args.harness == "freehand":
        cmd = [
            harness_bin, "--provider", "openai-chat",
            "--api-base", args.api_base, "--api-key-env", args.api_key_env,
            "--model", args.model, "-p", prompt,
        ]
    else:
        cmd = [
            harness_bin, "-p", "--no-session", "--mode", "json",
            "--provider", "custom", "--model", args.model, prompt,
        ]

    env = os.environ.copy()
    agent_stdout = agent_stderr = ""
    exit_code = None
    timed_out = False

    t0 = time.monotonic()
    try:
        proc = run_cmd(cmd, cwd=work_dir, timeout=args.timeout_sec, env=env)
        exit_code = proc.returncode
        agent_stdout = proc.stdout or ""
        agent_stderr = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        agent_stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        agent_stderr = exc.stderr if isinstance(exc.stderr, str) else ""
    agent_duration = round(time.monotonic() - t0, 2)

    (out_dir / "agent_stdout.log").write_text(agent_stdout, encoding="utf-8")
    (out_dir / "agent_stderr.log").write_text(agent_stderr, encoding="utf-8")

    diff_stats = parse_diff_stats(work_dir)
    metrics = parse_pi_metrics(agent_stdout) if args.harness == "pi" else parse_freehand_metrics()

    # Copy authoritative hidden adversarial chaos suite AFTER agent finishes
    verify_dir = work_dir / "tests"
    verify_dir.mkdir(exist_ok=True)
    shutil.copy2(eval_test_src, verify_dir / "test_miniraft_adversarial.py")

    layout = run_cmd([sys.executable, "-m", "pytest", "-q", "tests/test_layout.py"], cwd=work_dir, timeout=60)
    adv = run_cmd([sys.executable, "-m", "pytest", "-q", "--tb=short", "tests/test_miniraft_adversarial.py"], cwd=work_dir, timeout=180)

    (out_dir / "pytest_layout.log").write_text(layout.stdout + "\n" + layout.stderr, encoding="utf-8")
    (out_dir / "pytest_adversarial.log").write_text(adv.stdout + "\n" + adv.stderr, encoding="utf-8")

    adv_counts = parse_pytest_counts(adv.stdout + "\n" + adv.stderr)
    passed_all = (layout.returncode == 0 and adv.returncode == 0 and adv_counts["total"] == 14)

    result = {
        "harness": args.harness,
        "trial": args.trial,
        "model": args.model,
        "passed": passed_all,
        "status": "passed" if passed_all else ("timeout" if timed_out else "failed"),
        "agent_duration_sec": agent_duration,
        "exit_code": exit_code,
        "eval_passed": adv_counts["passed"],
        "eval_failed": adv_counts["failed"],
        "eval_errors": adv_counts["errors"],
        "eval_total": adv_counts["total"],
        **diff_stats,
        **metrics,
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    shutil.rmtree(work_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
