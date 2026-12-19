#!/bin/bash
# cost-gate.sh 테스트. 실행: bash hooks/tests/cost-gate.test.sh
set -u
HOOK="$(cd "$(dirname "$0")/.." && pwd)/cost-gate.sh"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
export CLAUDE_PLUGIN_DATA="$WORK/data"
FAIL=0

# 응답 한 줄. 같은 id가 여러 줄이면 스트리밍 중복이라 한 번만 세야 한다.
line() { # id input cache_write cache_read output
  printf '{"type":"assistant","message":{"id":"%s","model":"claude-x","usage":{"input_tokens":%s,"cache_creation_input_tokens":%s,"cache_read_input_tokens":%s,"output_tokens":%s}}}\n' "$@"
}
run() { # session transcript -> stdout
  printf '{"session_id":"%s","transcript_path":"%s","tool_name":"Bash"}' "$1" "$2" | bash "$HOOK"
}
check() { # name expected(ask|pass) actual
  local got=pass
  echo "$3" | grep -q '"permissionDecision": *"ask"' && got=ask
  if [ "$got" = "$2" ]; then echo "ok   $1"; else echo "FAIL $1 (expected $2, got $got)"; FAIL=1; fi
}

T="$WORK/t.jsonl"
export COST_GATE_TOKENS=1000

# 1) 400 토큰 x 같은 id 3줄 = 400 (중복 제거) → 임계값 미만
{ line m1 100 100 100 100; line m1 100 100 100 100; line m1 100 100 100 100; } > "$T"
check "중복 줄은 한 번만 센다" pass "$(run s1 "$T")"

# 2) 합계 1200 → 1배 넘음 → 확인 요청
line m2 200 200 200 200 >> "$T"
check "임계값을 넘으면 확인 요청" ask "$(run s1 "$T")"

# 3) 같은 배수 구간에서는 다시 묻지 않음
check "같은 구간에서는 재확인 안 함" pass "$(run s1 "$T")"

# 4) 2000 이상 → 2배 구간 → 다시 확인
line m3 200 200 200 200 >> "$T"
check "다음 배수에서 다시 확인" ask "$(run s1 "$T")"

# 5) 세션이 다르면 상태를 따로 가진다
check "세션별 상태 분리" ask "$(run s2 "$T")"

# 6) 깨진 줄·usage 없는 줄·synthetic은 무시
{ echo '{broken'; echo '{"type":"user"}';
  echo '{"type":"assistant","message":{"id":"x","model":"<synthetic>","usage":{"input_tokens":99999}}}'; } > "$WORK/t2.jsonl"
check "깨진 줄/synthetic 무시" pass "$(run s3 "$WORK/t2.jsonl")"

# 6-1) user 줄이 사이사이 섞여도 응답 토큰을 계속 누적한다 (700 + 700 = 1400 → 1배)
{ line a 700 0 0 0; echo '{"type":"user"}'; line b 700 0 0 0; echo '{"type":"user"}'; } > "$WORK/t3.jsonl"
check "user 줄이 섞여도 누적" ask "$(run s6 "$WORK/t3.jsonl")"

# 7) 기록 파일이 없으면 통과
check "기록 파일 없음" pass "$(run s4 "$WORK/none.jsonl")"

# 8) COST_GATE_TOKENS=0 이면 꺼짐
check "0이면 비활성" pass "$(COST_GATE_TOKENS=0 run s5 "$T")"

# ── Codex: rollout의 token_count에 세션 누적값(total_token_usage.total_tokens)이 있다.
#    Codex는 "ask"를 지원하지 않으므로(실패하면 도구가 그대로 실행됨) 구간마다 1회 "deny"한다.
codex_line() { # total_tokens
  printf '{"timestamp":"2026-12-19T15:25:29.872Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":%s,"cached_input_tokens":0,"output_tokens":0,"total_tokens":%s},"last_token_usage":{"input_tokens":1,"output_tokens":0,"total_tokens":1}}}}\n' "$1" "$1"
}
check_codex() { # name expected(deny|pass) actual
  local got=pass
  echo "$3" | grep -q '"permissionDecision": *"deny"' && got=deny
  echo "$3" | grep -q '"permissionDecision": *"ask"' && got=ask
  if [ "$got" = "$2" ]; then echo "ok   $1"; else echo "FAIL $1 (expected $2, got $got)"; FAIL=1; fi
}
C="$WORK/rollout.jsonl"
{ echo '{"type":"session_meta","payload":{"cwd":"/x"}}'
  echo '{"type":"event_msg","payload":{"type":"token_count","info":null}}'
  codex_line 400; codex_line 900; } > "$C"
check_codex "codex: 누적값(마지막 total)이 임계값 미만" pass "$(run c1 "$C")"
codex_line 1500 >> "$C"
check_codex "codex: 임계값을 넘으면 deny(ask 아님)"     deny "$(run c1 "$C")"
check_codex "codex: 같은 구간 재시도는 통과"            pass "$(run c1 "$C")"
codex_line 2100 >> "$C"
check_codex "codex: 다음 배수에서 다시 deny"            deny "$(run c1 "$C")"

exit $FAIL
