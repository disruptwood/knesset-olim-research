#!/usr/bin/env python
"""Wrapper for the Codex CLI invocation.

Usage:
    python 42_run_agent_codex.py --batch bill:X,vote:Y:Z --mode bill-and-votes
    python 42_run_agent_codex.py --batch anchor:X,anchor:Y --mode anchors

The agent's stdout is streamed to the terminal without buffering.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VERIFY_DIR = REPO / "scripts" / "verify"
LOGS_DIR = REPO / "data" / "interim" / "agent_logs"

RATE_LIMIT_PATTERNS = (
    "hit your usage limit",
    "quota exceeded",
    "rate_limit_exceeded",
    "rate limit reached",
    "insufficient_quota",
    "usage limit reached",
)
RATE_LIMIT_RC = 42


def build_brief(batch: str, mode: str) -> str:
    out = subprocess.run(
        ["uv", "run", "python", str(VERIFY_DIR / "_build_batch_brief.py"),
         "--engine", "codex", "--batch", batch, "--mode", mode],
        check=True, capture_output=True, text=True,
    )
    return out.stdout


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", required=True)
    parser.add_argument("--mode", required=True, choices=["bill-and-votes", "anchors", "orders"])
    parser.add_argument("--model", default="gpt-5.5")
    parser.add_argument("--effort", default="medium")
    args = parser.parse_args()

    uuid = f"codex-{int(time.time())}"
    prompt_path = VERIFY_DIR / "agent_prompt_codex.md"
    if not prompt_path.exists():
        sys.exit(f"missing {prompt_path}")
    prompt_text = prompt_path.read_text()

    brief = build_brief(args.batch, args.mode)
    full_prompt = f"{prompt_text}\n\n---\n\n{brief}"

    env = os.environ.copy()
    env["AGENT_UUID"] = uuid

    cmd = [
        "codex", "exec",
        "--dangerously-bypass-approvals-and-sandbox",
        "-c", f'model_reasoning_effort="{args.effort}"',
        "-c", "tools.web_search=true",
        "-m", args.model,
        "--skip-git-repo-check",
        "--color", "never",
        "--json",
        full_prompt,
    ]
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / f"{uuid}.jsonl"
    print(f"[run_agent codex] uuid={uuid} model={args.model} effort={args.effort} batch_size={len(args.batch.split(','))}", file=sys.stderr)
    print(f"[cmd] codex exec --json ... <{len(full_prompt)} chars>  log → {log_path}", file=sys.stderr)
    sys.stderr.flush()

    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, bufsize=1)
    rate_limit_hit = False
    with open(log_path, "w") as logf:
        for line in proc.stdout:
            logf.write(line)
            logf.flush()
            line = line.strip()
            if not line:
                continue
            lc = line.lower()
            if any(p in lc for p in RATE_LIMIT_PATTERNS):
                rate_limit_hit = True
                print(f"[RATE LIMIT DETECTED] {line[:300]}", file=sys.stderr)
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                # codex sometimes prints non-JSON banner lines before stream starts
                print(line)
                continue
            t = ev.get("type")
            if t == "thread.started":
                print(f"[codex thread: {ev.get('thread_id')}]", file=sys.stderr)
            elif t == "item.completed":
                item = ev.get("item", {})
                it = item.get("type")
                if it == "agent_message":
                    print(item.get("text", ""), flush=True)
                elif it == "function_call":
                    name = item.get("name", "?")
                    args_str = item.get("arguments", "")[:200]
                    print(f"[tool] {name}: {args_str}", flush=True)
                elif it == "command_execution":
                    cmd_s = item.get("command", "")[:200]
                    print(f"[shell] {cmd_s}", flush=True)
                elif it == "reasoning":
                    # skip noisy reasoning summaries
                    pass
            elif t == "turn.completed":
                u = ev.get("usage", {})
                print(f"\n[turn done] in={u.get('input_tokens')} cached={u.get('cached_input_tokens')} out={u.get('output_tokens')} reasoning={u.get('reasoning_output_tokens')}", file=sys.stderr)
    rc = proc.wait()
    if rate_limit_hit:
        print(f"[exit {RATE_LIMIT_RC}] rate limit — backoff signaled to cron loop", file=sys.stderr)
        sys.exit(RATE_LIMIT_RC)
    sys.exit(rc)


if __name__ == "__main__":
    main()
