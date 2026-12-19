"""threshold_guard.py 테스트. 실행: python3 -m unittest discover -s hooks/tests -p 'test_*.py'"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone

HOOKS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HOOKS, "threshold_guard.py")
sys.path.insert(0, HOOKS)
import threshold_guard as guard  # noqa: E402


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def assistant_line(msg_id, ts, inp=0, out=0, cc=0, cr=0):
    return json.dumps({
        "type": "assistant",
        "timestamp": iso(ts),
        "message": {"id": msg_id, "usage": {
            "input_tokens": inp, "output_tokens": out,
            "cache_creation_input_tokens": cc, "cache_read_input_tokens": cr}},
    }) + "\n"


def codex_token_line(ts, inp=0, cached=0, out=0, total=0):
    """Codex rollout의 token_count 줄. last_token_usage는 이번 턴, input_tokens는 캐시 적중분을 포함한다."""
    return json.dumps({
        "timestamp": iso(ts), "type": "event_msg",
        "payload": {"type": "token_count", "info": {
            "total_token_usage": {"total_tokens": total},
            "last_token_usage": {"input_tokens": inp, "cached_input_tokens": cached,
                                 "cache_write_input_tokens": 0, "output_tokens": out}}},
    }) + "\n"


def run_hook(payload, env_extra):
    env = dict(os.environ, **env_extra)
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, SCRIPT], input=stdin,
                          capture_output=True, text=True, env=env, timeout=10)


class TranscriptUsageTest(unittest.TestCase):
    def test_counts_fresh_tokens_dedup_by_message_id_and_reads_incrementally(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            tp = os.path.join(d, "t.jsonl")
            with open(tp, "w") as f:
                f.write(assistant_line("m1", now, inp=10, out=5, cc=100, cr=9999))
                f.write(assistant_line("m1", now, inp=10, out=5, cc=100, cr=9999))  # 스트리밍 중복
                f.write('{"type":"user"}\n')
            state = guard.new_state()
            guard.ingest_transcript(tp, state)
            self.assertEqual(sum(t for _, t in state["recent_tokens"]), 115)  # cache_read 제외

            with open(tp, "a") as f:
                f.write(assistant_line("m2", now, out=1))
            guard.ingest_transcript(tp, state)
            self.assertEqual(sum(t for _, t in state["recent_tokens"]), 116)


class CodexTranscriptUsageTest(unittest.TestCase):
    def test_counts_fresh_tokens_from_codex_token_count_incrementally(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            tp = os.path.join(d, "rollout-x.jsonl")
            with open(tp, "w") as f:
                f.write('{"type":"session_meta","payload":{"cwd":"/x"}}\n')
                f.write(json.dumps({"timestamp": iso(now), "type": "event_msg",
                                    "payload": {"type": "token_count", "info": None}}) + "\n")
                f.write(codex_token_line(now, inp=19000, cached=18820, out=58))  # fresh = 180 + 58
            state = guard.new_state()
            guard.ingest_transcript(tp, state)
            self.assertEqual(sum(t for _, t in state["recent_tokens"]), 238)

            with open(tp, "a") as f:
                f.write(codex_token_line(now, inp=100, out=2))
            guard.ingest_transcript(tp, state)
            self.assertEqual(sum(t for _, t in state["recent_tokens"]), 340)


class EvaluateTest(unittest.TestCase):
    LIMITS = {"tokens_per_min": 1000, "calls_per_min": 3}

    def test_no_alert_under_limits(self):
        s = guard.new_state()
        now = time.time()
        s["calls"] = [now - 1, now]
        s["recent_tokens"] = [[now, 100]]
        self.assertEqual(guard.evaluate(s, now, self.LIMITS), [])

    def test_loop_alert_when_calls_per_min_exceeded_then_cooldown(self):
        s = guard.new_state()
        now = time.time()
        s["calls"] = [now - 120, now - 3, now - 2, now - 1, now]  # 창 안에 4회
        self.assertEqual([a["kind"] for a in guard.evaluate(s, now, self.LIMITS)], ["loop"])
        self.assertEqual(guard.evaluate(s, now + 1, self.LIMITS), [])  # cooldown
        s["calls"] += [now + 61] * 5
        self.assertEqual([a["kind"] for a in guard.evaluate(s, now + 61, self.LIMITS)], ["loop"])

    def test_burn_rate_alert_uses_sliding_minute(self):
        s = guard.new_state()
        now = time.time()
        s["recent_tokens"] = [[now - 90, 5000], [now - 10, 600], [now, 600]]
        alerts = guard.evaluate(s, now, self.LIMITS)
        self.assertEqual([a["kind"] for a in alerts], ["burn_rate"])
        self.assertEqual(alerts[0]["value"], 1200)

    def test_session_total_is_left_to_cost_gate(self):
        s = guard.new_state()
        now = time.time()
        s["recent_tokens"] = [[now - 3600 * i, 900] for i in range(1, 100)]  # 오래 쌓인 누적
        self.assertEqual(guard.evaluate(s, now, self.LIMITS), [])
        self.assertNotIn("session_tokens", guard.new_state())


class GuardHookTest(unittest.TestCase):
    def test_stops_on_breach_and_records_alert(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            tp = os.path.join(d, "t.jsonl")
            with open(tp, "w") as f:
                f.write(assistant_line("m1", now, out=50))
            env = {"GUARD_AUDIT_PATH": os.path.join(d, "audit.jsonl"),
                   "CLAUDE_PLUGIN_DATA": os.path.join(d, "data"),
                   "GUARD_MAX_CALLS_PER_MIN": "2"}
            base = {"session_id": "s1", "transcript_path": tp, "tool_name": "Bash"}

            p1 = run_hook(dict(base, hook_event_name="PostToolUse"), env)
            self.assertEqual((p1.returncode, p1.stdout.strip()), (0, ""))
            run_hook(dict(base, hook_event_name="PostToolUseFailure"), env)
            p3 = run_hook(dict(base, hook_event_name="PostToolUse"), env)

            decision = json.loads(p3.stdout)
            self.assertIs(decision["continue"], False)
            self.assertIn("loop", decision["stopReason"])
            with open(env["GUARD_AUDIT_PATH"]) as f:
                lines = [json.loads(l) for l in f]
            self.assertEqual([(l["type"], l["kind"]) for l in lines], [("alert", "loop")])
            self.assertTrue(os.path.isfile(os.path.join(d, "data", "threshold-guard", "s1.json")))

    def test_codex_alert_goes_to_codex_audit_log_by_default(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            tp = os.path.join(d, "rollout-2026-x.jsonl")
            with open(tp, "w") as f:
                f.write(codex_token_line(now, inp=500))
            env = {"HOME": d, "CLAUDE_PLUGIN_DATA": os.path.join(d, "data"), "GUARD_MAX_TOKENS_PER_MIN": "100"}
            env_wo_audit = {k: v for k, v in os.environ.items() if k != "GUARD_AUDIT_PATH"}
            p = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, timeout=10,
                               input=json.dumps({"session_id": "c1", "transcript_path": tp, "tool_name": "Bash",
                                                 "hook_event_name": "PostToolUse"}),
                               env=dict(env_wo_audit, **env))
            self.assertIs(json.loads(p.stdout)["continue"], False)
            self.assertTrue(os.path.isfile(os.path.join(d, ".codex", "audit.jsonl")))
            self.assertFalse(os.path.exists(os.path.join(d, ".claude")))

    def test_bad_input_never_breaks_the_session(self):
        with tempfile.TemporaryDirectory() as d:
            p = run_hook("not json", {"GUARD_AUDIT_PATH": os.path.join(d, "a.jsonl"), "CLAUDE_PLUGIN_DATA": d})
            self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
