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

# 7) 기록 파일이 없으면 통과
check "기록 파일 없음" pass "$(run s4 "$WORK/none.jsonl")"

# 8) COST_GATE_TOKENS=0 이면 꺼짐
check "0이면 비활성" pass "$(COST_GATE_TOKENS=0 run s5 "$T")"

exit $FAIL
