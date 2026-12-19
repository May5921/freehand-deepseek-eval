#!/usr/bin/env python3
"""Run Freehand tasks in isolated Docker containers and record results."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def run_cmd(cmd: list[str], timeout: int | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def ensure_freehand_bin() -> str:
    check = run_cmd(["which", "freehand"])
    if check.returncode == 0 and check.stdout.strip():
        return check.stdout.strip()
    raise SystemExit("freehand binary not found in PATH")


def run_single_task(
    task: dict,
    *,
    model: str,
    api_base: str,
    api_key_env: str,
    timeout_sec: int,
    out_dir: Path,
    freehand_bin: str,
) -> dict:
    task_id = task["id"]
    image = task.get("image", "python:3.12-slim")
    container_name = f"fh-eval-{task_id}-{os.getpid()}".replace("/", "-")[:60]
    task_out = out_dir / task_id
    task_out.mkdir(parents=True, exist_ok=True)

    result: dict = {
        "id": task_id,
        "category": task.get("category", "uncategorized"),
        "image": image,
        "model": model,
        "passed": False,
        "status": "unknown",
        "duration_sec": 0.0,
        "exit_code": None,
        "verify_exit_code": None,
    }

    start = time.monotonic()
    try:
        # 1. Start isolated container keeping it alive for setup, agent, and verify
        pull_free_dir = task_out / "work"
        pull_free_dir.mkdir(exist_ok=True)

        create = run_cmd(
            [
                "docker", "run", "-d", "--rm",
                "--name", container_name,
                "-w", "/workspace",
                image,
                "sleep", str(timeout_sec + 300),
            ],
            timeout=180,
        )
        if create.returncode != 0:
            result["status"] = "container_error"
            (task_out / "docker_error.log").write_text(create.stderr or create.stdout, encoding="utf-8")
            return result

        # 2. Ensure /workspace exists and run setup script
        setup_cmd = "mkdir -p /workspace && " + task.get("setup", "true")
        setup = run_cmd(["docker", "exec", container_name, "sh", "-lc", setup_cmd], timeout=120)
        if setup.returncode != 0:
            result["status"] = "setup_error"
            (task_out / "setup_error.log").write_text(setup.stderr or setup.stdout, encoding="utf-8")
            return result

        # 3. Run Freehand on host pointed at the container via a strict wrapper prompt,
        #    OR inside the container. Here we pass a docker-exec instruction wrapper so
        #    the API key never enters the task container environment.
        wrapped_prompt = (
            f"You are solving a task inside an isolated Docker container named '{container_name}'. "
            f"Do NOT modify files on the host machine. Run all inspection, edits, and tests inside the container "
            f"using `docker exec {container_name} sh -lc '<command>'`.\n\n"
            f"Task:\n{task['prompt']}"
        )

        env = os.environ.copy()
        if not env.get(api_key_env):
            result["status"] = "missing_api_key"
            return result

        fh_cmd = [
            freehand_bin,
            "--provider", "openai-chat",
            "--api-base", api_base,
            "--api-key-env", api_key_env,
            "--model", model,
            "-p", wrapped_prompt,
        ]

        try:
            proc = run_cmd(fh_cmd, timeout=timeout_sec, env=env)
            result["exit_code"] = proc.returncode
            (task_out / "agent_stdout.log").write_text(proc.stdout, encoding="utf-8")
            (task_out / "agent_stderr.log").write_text(proc.stderr, encoding="utf-8")
        except subprocess.TimeoutExpired as exc:
            result["status"] = "timeout"
            (task_out / "agent_stdout.log").write_text((exc.stdout or "") if isinstance(exc.stdout, str) else "", encoding="utf-8")
            (task_out / "agent_stderr.log").write_text((exc.stderr or "") if isinstance(exc.stderr, str) else "", encoding="utf-8")

        # 4. Run verifier inside the isolated container
        verify = run_cmd(
            ["docker", "exec", container_name, "sh", "-lc", task["verify"]],
            timeout=120,
        )
        result["verify_exit_code"] = verify.returncode
        (task_out / "verify_stdout.log").write_text(verify.stdout, encoding="utf-8")
        (task_out / "verify_stderr.log").write_text(verify.stderr, encoding="utf-8")

        if verify.returncode == 0:
            result["passed"] = True
            result["status"] = "passed"
        elif result["status"] != "timeout":
            result["status"] = "failed"
    finally:
        result["duration_sec"] = round(time.monotonic() - start, 2)
        run_cmd(["docker", "rm", "-f", container_name], timeout=30)
        (task_out / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tasks", required=True, help="Path to tasks JSON file")
    parser.add_argument("--model", required=True, help="Model ID for the OpenAI-compatible API")
    parser.add_argument("--api-base", default="https://api.deepseek.com/v1")
    parser.add_argument("--api-key-env", default="DEEPSEEK_API_KEY")
    parser.add_argument("--timeout-sec", type=int, default=300)
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--num-shards", type=int, default=1)
    parser.add_argument("--out-dir", default="results")
    args = parser.parse_args()

    all_tasks = json.loads(Path(args.tasks).read_text(encoding="utf-8"))
    shard_tasks = [t for i, t in enumerate(all_tasks) if i % args.num_shards == args.shard_index]

    out_dir = Path(args.out_dir) / f"shard-{args.shard_index}"
    out_dir.mkdir(parents=True, exist_ok=True)

    if not shard_tasks:
        print(f"No tasks assigned to shard {args.shard_index}/{args.num_shards}")
        return 0

    freehand_bin = ensure_freehand_bin()
    results = []
    for task in shard_tasks:
        print(f"=== Running {task['id']} ===", flush=True)
        res = run_single_task(
            task,
            model=args.model,
            api_base=args.api_base,
            api_key_env=args.api_key_env,
            timeout_sec=args.timeout_sec,
            out_dir=out_dir,
            freehand_bin=freehand_bin,
        )
        print(f"-> {res['id']}: {res['status']} ({res['duration_sec']}s)", flush=True)
        results.append(res)

    summary_path = out_dir / "shard_results.json"
    summary_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
