#!/bin/bash
# Cost Gate Hook — PreToolUse[*]
# 세션 누적 토큰(input + cache_write + cache_read + output)이 임계값의 배수를 넘을 때마다
# 도구 실행을 멈추고 사용자에게 계속할지 묻는다 ("ask").
# 임계값: COST_GATE_TOKENS (기본 5,000,000). 0이면 비활성.

# [전체 흐름] 모든 도구 호출 직전(PreToolUse, matcher "*")에 실행된다
#   [1] 임계값 확인          → 꺼져 있으면 통과
#   [2] 훅 입력 JSON 읽기    → 세션 ID / 트랜스크립트 경로가 없으면 통과
#   [3] 트랜스크립트 전체를 jq로 읽어 세션 누적 토큰 계산
#   [4] 누적량 / 임계값 = 단계(LEVEL). 이 세션에서 처음 도달한 단계일 때만 다음으로 진행
#   [5] permissionDecision "ask" JSON 출력 → 사용자가 계속할지 결정
#   ※ 분당 속도 감시는 threshold_guard.py가 PostToolUse에서 따로 담당한다.
# ─────────────────────────────────────────────
# [1] 임계값 설정
# ─────────────────────────────────────────────

# COST_GATE_TOKENS 환경변수가 있으면 그 값을 쓰고, 없으면 기본값 500만을 쓴다.
#   ${VAR:-default} : VAR가 비어 있거나 정의되지 않았으면 default로 대체
THRESHOLD=${COST_GATE_TOKENS:-5000000}

# THRESHOLD가 0보다 큰 정수가 아니면 훅을 끈다(exit 0 = 아무 결정 없이 통과).
#   - 0이나 음수 → 조건 거짓 → exit 0
#   - "abc"처럼 숫자가 아닌 값 → [ ] 비교 자체가 에러 → 에러 메시지는 2>/dev/null로 버리고 exit 0
#   ⚠ 오타로 잘못된 값이 들어가도 경고 없이 꺼진다.
[ "$THRESHOLD" -gt 0 ] 2>/dev/null || exit 0

# ─────────────────────────────────────────────
# [2] 훅 입력(JSON) 읽기
# ─────────────────────────────────────────────

# Claude Code가 stdin으로 넘겨주는 JSON 전체를 변수에 담는다.
#   예: {"session_id":"abc","transcript_path":"/.../xxx.jsonl","tool_name":"Bash",...}
INPUT=$(cat)

# 세션 ID를 꺼낸다. 필드가 없으면 // empty 때문에 빈 문자열이 된다("null" 문자열이 아니라).
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')

# 대화 기록(JSONL) 파일 경로를 꺼낸다.
TRANSCRIPT=$(echo "$INPUT" | jq -r '.transcript_path // empty')

# 세션 ID가 비어 있거나 트랜스크립트 파일이 없으면 판단할 수 없으므로 통과시킨다.
[ -n "$SESSION_ID" ] && [ -f "$TRANSCRIPT" ] || exit 0

# ─────────────────────────────────────────────
# [3] 누적 토큰 계산 (핵심)
# ─────────────────────────────────────────────

# 같은 message.id는 스트리밍 중복이라 마지막 줄만 센다. 깨진 줄·synthetic 응답은 무시.
#   ⚠ 도구를 호출할 때마다 파일 전체를 처음부터 다시 읽는다 → 파일이 커지면 느려진다.
TOTAL=$(jq -Rn '
  # -R : 각 줄을 JSON이 아닌 "문자열"로 읽는다
  # -n : 자동 입력을 하지 않고, 아래 inputs로 한 줄씩 직접 꺼낸다

  # reduce <스트림> as $m (초기값; 누적식)
  reduce (
      inputs                                   # 파일의 줄을 하나씩 꺼낸다(문자열)
      | fromjson?                              # JSON 파싱. 실패한 줄(기록 중이라 잘린 줄 등)은 ? 덕분에 조용히 건너뜀
      | select(.type == "assistant")           # 모델 응답 줄만 남긴다(user, system 줄 제외)
      | .message                               # 실제 API 응답 객체로 들어간다
      | select(.usage != null                  # usage 정보가 있는 것만
               and .model != "<synthetic>")    # Claude Code가 만든 가짜 응답(인터럽트 등)은 제외
    ) as $m

    # 초기 누적값:
    #   n  : 지금까지 처리한 메시지 수(id가 없을 때 고유 키를 만드는 데 사용)
    #   by : { message.id : 그 메시지의 토큰 합 } 맵
    ({n: 0, by: {}};

     .n += 1                                   # 카운터 증가

     # message.id를 키로 저장한다. 같은 id가 다시 나오면 "덮어쓰기"
     #   → 한 응답이 여러 줄(text, tool_use 블록 등)로 나뉘어 기록돼도 한 번만 집계된다.
     # id가 없으면 "noid-1", "noid-2"처럼 고유 키를 만들어 각각 따로 센다.
     | .by[$m.id // "noid-\(.n)"] = ($m.usage
         | (.input_tokens // 0)                    # 캐시되지 않은 입력
         + (.cache_creation_input_tokens // 0)     # 캐시에 새로 쓴 입력
         + (.cache_read_input_tokens // 0)         # 캐시에서 읽은 입력 ⚠ 턴마다 컨텍스트 전체가 다시 잡혀서 빠르게 불어남
         + (.output_tokens // 0)))                 # 출력
         # // 0 : 필드가 없으면 0으로 처리

  # 맵의 값만 배열로 모아 전부 더한다. 비어 있으면(add 결과가 null) 0
  | [.by[]] | add // 0' "$TRANSCRIPT" 2>/dev/null)

# jq가 실패해서 결과가 비어 있으면 통과시킨다.
[ -n "$TOTAL" ] || exit 0

# ─────────────────────────────────────────────
# [4] 몇 배째 단계인지 계산하고 중복 질문 막기
# ─────────────────────────────────────────────

# 정수 나눗셈으로 단계를 구한다. 예) 12,300,000 / 5,000,000 = 2
LEVEL=$((TOTAL / THRESHOLD))

# 아직 1배도 넘지 않았으면 통과
[ "$LEVEL" -ge 1 ] || exit 0

# 상태 파일을 둘 디렉터리. 우선순위:
#   1) CLAUDE_PLUGIN_DATA : 플러그인으로 설치된 경우 주어지는 영구 데이터 경로
#   2) TMPDIR             : 시스템 임시 폴더
#   3) /tmp               : 그것도 없으면 사용
STATE_DIR="${CLAUDE_PLUGIN_DATA:-${TMPDIR:-/tmp}}/cost-gate"

# 세션마다 상태 파일 하나: 이 세션에서 마지막으로 물어본 단계를 기록
STATE_FILE="$STATE_DIR/$SESSION_ID"

# 마지막으로 물어본 단계를 읽는다. 파일이 없으면 0
LAST=$(cat "$STATE_FILE" 2>/dev/null || echo 0)

# 현재 단계가 이전보다 높아졌을 때만 진행한다(같은 단계에서는 한 번만 묻는다).
#   ⚠ 병렬로 도구가 호출되면 두 훅이 같은 LAST를 읽어 두 번 물을 수 있다.
[ "$LEVEL" -gt "$LAST" ] 2>/dev/null || exit 0

# 현재 단계를 기록한다.
#   ⚠ 사용자가 "허용"할지 "거부"할지 답하기 "전에" 기록한다.
#     거부해도 다음 도구 호출은 LEVEL == LAST라서 그냥 통과한다 → 사실상 단계마다 한 번 뜨는 알림
mkdir -p "$STATE_DIR" && echo "$LEVEL" > "$STATE_FILE"

# ─────────────────────────────────────────────
# [5] Claude Code에 "ask" 결정 반환
# ─────────────────────────────────────────────

# 숫자를 "12.3M" 형식으로 바꾸는 헬퍼 함수
fmt() { echo "$1" | awk '{ printf "%.1fM", $1 / 1000000 }'; }

# stdout으로 JSON을 출력하면 Claude Code가 해석한다.
#   hookEventName            : 어떤 이벤트에 대한 응답인지(PreToolUse)
#   permissionDecision "ask" : 이 도구 호출에 대해 사용자 확인 프롬프트를 띄운다
#                              (다른 값: "allow" = 자동 허용, "deny" = 차단)
#   permissionDecisionReason : 프롬프트에 표시할 사유 문구
#     - $(fmt "$TOTAL")                       → 현재 누적량
#     - ${LEVEL}배, $(fmt $((THRESHOLD*LEVEL)))       → 이번에 넘은 기준선
#     - $(fmt $((THRESHOLD*(LEVEL+1))))       → 다음에 확인할 기준선
cat << EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "ask",
    "permissionDecisionReason": "COST GATE: 이 세션의 누적 토큰이 $(fmt "$TOTAL")으로 임계값의 ${LEVEL}배($(fmt $((THRESHOLD * LEVEL))))를 넘었습니다. 계속 진행할까요? 다음 확인은 $(fmt $((THRESHOLD * (LEVEL + 1))))에서 합니다. (임계값 변경: COST_GATE_TOKENS)"
  }
}
EOF

# 종료 코드 0: 정상 종료. 출력한 JSON이 결정으로 적용된다.
#   (참고: exit 2를 쓰면 JSON과 관계없이 stderr 내용을 사유로 도구가 차단된다)
exit 0