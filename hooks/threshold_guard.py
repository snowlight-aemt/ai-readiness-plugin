#!/usr/bin/env python3
"""Threshold guard: stop Claude when tool calls or token usage run away.

Runs on PostToolUse and PostToolUseFailure. Counts fresh tokens
(input + cache_creation + output) from the session transcript and stops Claude when:
  - loop:      tool calls in the last 60s  > GUARD_MAX_CALLS_PER_MIN   (default 30)
  - burn_rate: fresh tokens in the last 60s > GUARD_MAX_TOKENS_PER_MIN (default 150000)
The session total is left to cost-gate.sh.

Each alert is also appended to the audit log (GUARD_AUDIT_PATH, default ~/.claude/audit.jsonl)
as a "type": "alert" line. Per-session state lives in ${CLAUDE_PLUGIN_DATA:-$TMPDIR}/threshold-guard.
"""
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime

WINDOW = 60          # seconds for per-minute metrics
COOLDOWN = 60        # seconds before the same per-minute alert may fire again
SEEN_IDS_KEPT = 200  # recent message ids kept to dedupe streamed transcript lines


def limits_from_env():
    return {
        "calls_per_min": int(os.environ.get("GUARD_MAX_CALLS_PER_MIN", 30)),
        "tokens_per_min": int(os.environ.get("GUARD_MAX_TOKENS_PER_MIN", 150_000)),
    }


def new_state():
    return {"offset": 0, "seen_ids": [], "recent_tokens": [], "calls": [], "last_alert": {}}


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def ingest_transcript(path, state):
    """Read transcript lines added since the last call and add their fresh tokens."""
    if not path or not os.path.isfile(path):
        return
    with open(path, "rb") as f:
        f.seek(state["offset"])
        chunk = f.read()
    end = chunk.rfind(b"\n")
    if end < 0:
        return
    state["offset"] += end + 1
    seen = state["seen_ids"]
    for raw in chunk[:end].splitlines():
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("type") != "assistant":
            continue
        msg = e.get("message") or {}
        usage, mid = msg.get("usage"), msg.get("id") or e.get("requestId")
        if not usage or mid in seen:
            continue
        seen.append(mid)
        fresh = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "output_tokens"))
        try:
            state["recent_tokens"].append([_epoch(e["timestamp"]), fresh])
        except (KeyError, ValueError):
            pass
    del seen[:-SEEN_IDS_KEPT]


def evaluate(state, now, limits):
    """Return the alerts to raise now, and record them in state."""
    cutoff = now - WINDOW
    state["calls"] = [t for t in state["calls"] if t > cutoff]
    state["recent_tokens"] = [p for p in state["recent_tokens"] if p[0] > cutoff]
    alerts = []

    def per_minute(kind, value, limit, label):
        if value > limit and now - state["last_alert"].get(kind, 0) >= COOLDOWN:
            state["last_alert"][kind] = now
            alerts.append({"kind": kind, "value": value, "limit": limit, "message": label})

    calls = len(state["calls"])
    per_minute("loop", calls, limits["calls_per_min"],
               f"loop suspected: {calls} tool calls in the last 60s (limit {limits['calls_per_min']})")
    tpm = sum(p[1] for p in state["recent_tokens"])
    per_minute("burn_rate", tpm, limits["tokens_per_min"],
               f"runaway suspected: {tpm:,} tokens in the last 60s (limit {limits['tokens_per_min']:,})")
    return alerts


def _append_alerts(path, session, alerts):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ts = datetime.now().astimezone().isoformat(timespec="milliseconds")
    data = "".join(json.dumps({"ts": ts, "type": "alert", "session": session, **a}, ensure_ascii=False) + "\n"
                   for a in alerts)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data.encode("utf-8"))
    finally:
        os.close(fd)


def run(payload):
    now = time.time()
    audit_path = os.path.expanduser(os.environ.get("GUARD_AUDIT_PATH", "~/.claude/audit.jsonl"))
    state_dir = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or tempfile.gettempdir(), "threshold-guard")
    session = str(payload.get("session_id") or "unknown")

    os.makedirs(state_dir, exist_ok=True)
    state_path = os.path.join(state_dir, re.sub(r"[^A-Za-z0-9_-]", "_", session) + ".json")
    with open(state_path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # parallel tool calls share one state file
        f.seek(0)
        try:
            state = {**new_state(), **json.loads(f.read() or "{}")}
        except ValueError:
            state = new_state()
        state["calls"].append(now)
        ingest_transcript(payload.get("transcript_path"), state)
        alerts = evaluate(state, now, limits_from_env())
        f.seek(0)
        f.truncate()
        json.dump(state, f)

    if not alerts:
        return None
    _append_alerts(audit_path, session, alerts)
    reason = "[guardrails] " + "; ".join(a["message"] for a in alerts) + f". See {audit_path}"
    return {"continue": False, "stopReason": reason, "systemMessage": reason}


def main():
    try:
        out = run(json.loads(sys.stdin.read()))
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except Exception as exc:  # the guard itself must never break the session
        print(f"threshold_guard error: {exc}", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
