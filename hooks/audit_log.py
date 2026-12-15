#!/usr/bin/env python3
"""Audit log: append one JSON line per Claude Code tool call.

Runs on PostToolUse (ok: true) and PostToolUseFailure (ok: false).
Log path: GUARD_AUDIT_PATH (default ~/.claude/audit.jsonl).
Only records; it never blocks. Thresholds live in threshold_guard.py.
"""
import json
import os
import re
import sys
from datetime import datetime

MAX_STR = 500  # longest string kept in the log

SECRET_KEY = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|authorization|cookie|credential|private[_-]?key)", re.I)
SECRET_VALUE = [  # (pattern, replacement)
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD))=\S+"), r"\1=[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{8,}"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
]


def _redact_str(s):
    for pat, repl in SECRET_VALUE:
        s = pat.sub(repl, s)
    if len(s) > MAX_STR:
        s = s[:MAX_STR] + f"…[truncated, {len(s)} chars]"
    return s


def redact(obj):
    if isinstance(obj, dict):
        return {k: "[REDACTED]" if SECRET_KEY.search(str(k)) else redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return _redact_str(obj)
    return obj


def _ok(event, response):
    if event == "PostToolUseFailure":
        return False
    if isinstance(response, dict) and (response.get("is_error") or response.get("success") is False):
        return False
    return True


def run(payload):
    path = os.path.expanduser(os.environ.get("GUARD_AUDIT_PATH", "~/.claude/audit.jsonl"))
    ok = _ok(payload.get("hook_event_name"), payload.get("tool_response"))
    record = {"ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
              "type": "tool", "session": payload.get("session_id"), "cwd": payload.get("cwd"),
              "tool": payload.get("tool_name"), "tool_use_id": payload.get("tool_use_id"),
              "args": redact(payload.get("tool_input")), "ok": ok}
    if not ok:
        record["error"] = redact(payload.get("error") or payload.get("tool_response"))

    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))  # one O_APPEND write: parallel hooks don't interleave
    finally:
        os.close(fd)


def main():
    try:
        run(json.loads(sys.stdin.read()))
    except Exception as exc:  # logging must never break the session
        print(f"audit_log error: {exc}", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
