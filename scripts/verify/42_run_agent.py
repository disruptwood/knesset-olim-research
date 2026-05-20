#!/usr/bin/env python
"""Wrapper for the Claude CLI invocation.

Usage:
    python 42_run_agent.py --batch quote:A,quote:B --mode quotes
    python 42_run_agent.py --batch anchor:X,anchor:Y --mode anchors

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
    "rate limit reached",
    "usage limit reached",
    "been rate limited",
    "rate_limit_exceeded",
    "anthropic-ratelimit",
    "claude ai usage limit",
)
RATE_LIMIT_RC = 42


def build_brief(batch: str, mode: str) -> str:
    out = subprocess.run(
        ["uv", "run", "python", str(VERIFY_DIR / "_build_batch_brief.py"),
         "--engine", "claude", "--batch", batch, "--mode", mode],
        check=True, capture_output=True, text=True,
    )
    return out.stdout


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", required=True, help="comma-sep task_ids")
    parser.add_argument("--mode", required=True, choices=["quotes", "anchors"])
    parser.add_argument("--model", default="claude-opus-4-6")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--max-turns", type=int, default=300, help="(not passed to claude; marker only)")
    args = parser.parse_args()

    uuid = f"claude-{int(time.time())}"
    prompt_path = VERIFY_DIR / "agent_prompt.md"
    if not prompt_path.exists():
        sys.exit(f"missing {prompt_path}")
    prompt_text = prompt_path.read_text()

    brief = build_brief(args.batch, args.mode)
    full_prompt = f"{prompt_text}\n\n---\n\n{brief}"

    env = os.environ.copy()
    env["AGENT_UUID"] = uuid

    # send prompt via stdin to avoid argv-size limits on huge briefs
    cmd = [
        "claude", "-p",
        "--model", args.model,
        "--effort", args.effort,
        "--allowedTools", "Read,Bash,WebFetch,WebSearch,Grep",
        "--permission-mode", "bypassPermissions",
        "--output-format", "stream-json",
        "--verbose",
    ]
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / f"{uuid}.jsonl"
    print(f"[run_agent claude] uuid={uuid} model={args.model} effort={args.effort} batch_size={len(args.batch.split(','))}", file=sys.stderr)
    print(f"[cmd] claude -p (prompt via stdin, {len(full_prompt)} chars)  log → {log_path}", file=sys.stderr)
    print("[waiting for first event from claude... opus high can take 30–60s before the first event]", file=sys.stderr)
    sys.stderr.flush()

    proc = subprocess.Popen(
        cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr,
        text=True, bufsize=1,
    )
    proc.stdin.write(full_prompt)
    proc.stdin.close()

    first_event = True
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
                print(line)
                continue
            if first_event:
                print(f"[first event received, type={ev.get('type')}]", file=sys.stderr)
                first_event = False
            t = ev.get("type")
            if t == "system" and ev.get("subtype") == "init":
                print(f"[claude init: model={ev.get('model')} session={ev.get('session_id')}]", file=sys.stderr)
            elif t == "assistant":
                for block in ev.get("message", {}).get("content", []):
                    bt = block.get("type")
                    if bt == "text":
                        print(block.get("text", ""), flush=True)
                    elif bt == "tool_use":
                        name = block.get("name", "?")
                        inp = block.get("input", {})
                        if name == "Bash":
                            print(f"[tool] Bash: {inp.get('command','')[:200]}", flush=True)
                        elif name in ("WebFetch", "WebSearch"):
                            print(f"[tool] {name}: {inp.get('url') or inp.get('query','')[:200]}", flush=True)
                        elif name == "Read":
                            print(f"[tool] Read: {inp.get('file_path','')}", flush=True)
                        else:
                            print(f"[tool] {name}", flush=True)
            elif t == "result":
                cost = ev.get("total_cost_usd")
                turns = ev.get("num_turns")
                dur = ev.get("duration_ms")
                print(f"\n[run_agent done] turns={turns} duration={dur}ms cost=${cost}", file=sys.stderr)
    rc = proc.wait()
    if rate_limit_hit:
        print(f"[exit {RATE_LIMIT_RC}] rate limit — backoff signaled to cron loop", file=sys.stderr)
        sys.exit(RATE_LIMIT_RC)
    sys.exit(rc)


if __name__ == "__main__":
    main()
