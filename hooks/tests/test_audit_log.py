"""audit_log.py 테스트. 실행: python3 -m unittest discover -s hooks/tests -p 'test_*.py'"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HOOKS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HOOKS, "audit_log.py")
sys.path.insert(0, HOOKS)
import audit_log  # noqa: E402


def run_hook(payload, env_extra):
    env = dict(os.environ, **env_extra)
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, SCRIPT], input=stdin,
                          capture_output=True, text=True, env=env, timeout=10)


class RedactTest(unittest.TestCase):
    def test_secret_keys_are_masked(self):
        out = audit_log.redact({"api_key": "abc", "headers": {"Authorization": "x"}, "path": "/a"})
        self.assertEqual(out["api_key"], "[REDACTED]")
        self.assertEqual(out["headers"]["Authorization"], "[REDACTED]")
        self.assertEqual(out["path"], "/a")

    def test_secret_values_in_strings_are_masked(self):
        out = audit_log.redact({"command": "curl -H 'Authorization: Bearer abcdef123456' https://x ANTHROPIC_API_KEY=sk-ant-xyz123456789"})
        self.assertNotIn("abcdef123456", out["command"])
        self.assertNotIn("sk-ant-xyz123456789", out["command"])
        self.assertIn("curl", out["command"])

    def test_long_strings_are_truncated(self):
        out = audit_log.redact({"content": "a" * 5000})
        self.assertLess(len(out["content"]), 600)
        self.assertIn("5000 chars", out["content"])


class AuditHookTest(unittest.TestCase):
    def test_writes_one_line_per_call_with_ok_and_error(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"GUARD_AUDIT_PATH": os.path.join(d, "audit.jsonl")}
            base = {"session_id": "s1", "cwd": d, "tool_name": "Bash", "tool_use_id": "tu1",
                    "tool_input": {"command": "ls", "token": "secret"}}
            p1 = run_hook(dict(base, hook_event_name="PostToolUse", tool_response={"stdout": "x"}), env)
            p2 = run_hook(dict(base, hook_event_name="PostToolUseFailure", error="boom"), env)
            self.assertEqual((p1.returncode, p1.stdout), (0, ""))
            self.assertEqual((p2.returncode, p2.stdout), (0, ""))

            with open(env["GUARD_AUDIT_PATH"]) as f:
                lines = [json.loads(l) for l in f]
            self.assertEqual([l["ok"] for l in lines], [True, False])
            self.assertEqual({l["type"] for l in lines}, {"tool"})
            self.assertEqual(lines[0]["session"], "s1")
            self.assertEqual(lines[0]["args"]["token"], "[REDACTED]")
            self.assertEqual(lines[1]["error"], "boom")

    def test_default_log_path_follows_agent(self):
        # GUARD_AUDIT_PATH가 없으면: Codex(transcript가 rollout-*.jsonl)는 ~/.codex, 그 밖에는 ~/.claude
        env = {k: v for k, v in os.environ.items() if k != "GUARD_AUDIT_PATH"}
        with tempfile.TemporaryDirectory() as d:
            env["HOME"] = d
            codex = {"session_id": "c1", "cwd": d, "tool_name": "apply_patch", "hook_event_name": "PostToolUse",
                     "transcript_path": os.path.join(d, "sessions", "rollout-2026-x.jsonl"),
                     "tool_input": {"command": "*** Begin Patch\n*** Add File: a.txt\n+x\n*** End Patch"}}
            claude = {"session_id": "s1", "cwd": d, "tool_name": "Bash", "hook_event_name": "PostToolUse",
                      "transcript_path": os.path.join(d, "abc.jsonl"), "tool_input": {"command": "ls"}}
            for payload in (codex, claude):
                subprocess.run([sys.executable, SCRIPT], input=json.dumps(payload), env=env,
                               capture_output=True, text=True, timeout=10)
            with open(os.path.join(d, ".codex", "audit.jsonl")) as f:
                self.assertEqual([json.loads(l)["tool"] for l in f], ["apply_patch"])
            with open(os.path.join(d, ".claude", "audit.jsonl")) as f:
                self.assertEqual([json.loads(l)["tool"] for l in f], ["Bash"])

    def test_bad_input_never_breaks_the_session(self):
        with tempfile.TemporaryDirectory() as d:
            p = run_hook("not json", {"GUARD_AUDIT_PATH": os.path.join(d, "a.jsonl")})
            self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
