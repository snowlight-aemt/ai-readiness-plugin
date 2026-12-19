#!/bin/bash
# Cost Gate Hook — PreToolUse[*] (Claude Code·Codex 공용)
# 세션 누적 토큰(input + cache_write + cache_read + output)이 임계값의 배수를 넘을 때마다
# 도구 실행을 멈추고 사용자에게 계속할지 묻는다 (Claude Code: "ask").
# Codex는 PreToolUse의 "ask"를 지원하지 않아(훅 실패로 처리되고 도구가 그대로 실행됨) 구간마다 1회 "deny"한다.
# 임계값: COST_GATE_TOKENS (기본 5,000,000). 0이면 비활성.

# [전체 흐름] 모든 도구 호출 직전(PreToolUse, matcher "*")에 실행된다
#   [1] 임계값 확인          → 꺼져 있으면 통과
#   [2] 훅 입력 JSON 읽기    → 세션 ID / 트랜스크립트 경로가 없으면 통과
#   [3] 트랜스크립트 전체를 jq로 읽어 세션 누적 토큰 계산 (Claude 형식·Codex rollout 형식 모두)
#   [4] 누적량 / 임계값 = 단계(LEVEL). 이 세션에서 처음 도달한 단계일 때만 다음으로 진행
#   [5] Claude: permissionDecision "ask" / Codex: "deny" JSON 출력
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

# 에이전트(Claude Code·Codex)가 stdin으로 넘겨주는 JSON 전체를 변수에 담는다.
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

# Claude Code: 같은 message.id는 스트리밍 중복이라 마지막 줄만 센다. 깨진 줄·synthetic 응답은 무시.
# Codex      : event_msg/token_count 줄의 info.total_token_usage.total_tokens가 이미 세션 누적값이라 마지막 값을 쓴다.
#              (input_tokens가 캐시 읽기를 포함하므로 total_tokens = Claude 쪽 4종 합과 같은 기준)
# 출력은 "<누적 토큰> <claude|codex>" 한 줄. 형식(에이전트)은 출력 결정("ask"/"deny")에 쓴다.
#   ⚠ 도구를 호출할 때마다 파일 전체를 처음부터 다시 읽는다 → 파일이 커지면 느려진다.
read -r TOTAL AGENT < <(jq -Rnr '
  # -R : 각 줄을 JSON이 아닌 "문자열"로 읽는다
  # -n : 자동 입력을 하지 않고, 아래 inputs로 한 줄씩 직접 꺼낸다
  # -r : 결과 문자열을 따옴표 없이 출력

  # reduce <스트림> as $x (초기값; 누적식)
  #   ⚠ 거르기(select)는 반드시 스트림 쪽에서 한다. 누적식 안에서 select가 비면 상태가 null로 바뀐다.
  reduce (
      inputs                                   # 파일의 줄을 하나씩 꺼낸다(문자열)
      | fromjson?                              # JSON 파싱. 실패한 줄(기록 중이라 잘린 줄 등)은 ? 덕분에 조용히 건너뜀
      | objects
      | if .type == "event_msg" and .payload.type? == "token_count" then
          # Codex: 세션 누적값. info가 null인 줄은 건너뛴다
          {codex: (.payload.info.total_token_usage.total_tokens? // empty)}
        else
          select(.type == "assistant")         # Claude: 모델 응답 줄만 남긴다(user, system 줄 제외)
          | .message                           # 실제 API 응답 객체로 들어간다
          | select(.usage != null              # usage 정보가 있는 것만
                   and .model != "<synthetic>")  # Claude Code가 만든 가짜 응답(인터럽트 등)은 제외
          | {claude: .}
        end
    ) as $x

    # 초기 누적값:
    #   n     : 지금까지 처리한 Claude 메시지 수(id가 없을 때 고유 키를 만드는 데 사용)
    #   by    : { message.id : 그 메시지의 토큰 합 } 맵 (Claude)
    #   codex : 마지막으로 본 Codex 세션 누적값 (없으면 null)
    ({n: 0, by: {}, codex: null};

     if $x.codex != null then .codex = $x.codex   # Codex: 마지막 누적값으로 덮어쓴다
     else
       $x.claude as $m
       | .n += 1                                   # 카운터 증가
       # message.id를 키로 저장한다. 같은 id가 다시 나오면 "덮어쓰기"
       #   → 한 응답이 여러 줄(text, tool_use 블록 등)로 나뉘어 기록돼도 한 번만 집계된다.
       # id가 없으면 "noid-1", "noid-2"처럼 고유 키를 만들어 각각 따로 센다.
       | .by[$m.id // "noid-\(.n)"] = ($m.usage
           | (.input_tokens // 0)                    # 캐시되지 않은 입력
           + (.cache_creation_input_tokens // 0)     # 캐시에 새로 쓴 입력
           + (.cache_read_input_tokens // 0)         # 캐시에서 읽은 입력 ⚠ 턴마다 컨텍스트 전체가 다시 잡혀서 빠르게 불어남
           + (.output_tokens // 0))                  # 출력
           # // 0 : 필드가 없으면 0으로 처리
     end)

  # Codex 누적값이 있으면 그것을, 아니면 Claude 맵의 값을 모두 더한다. 비어 있으면(add 결과가 null) 0
  | if .codex != null then "\(.codex) codex" else "\([.by[]] | add // 0) claude" end' "$TRANSCRIPT" 2>/dev/null)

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
# [5] 결정 반환: Claude Code는 "ask", Codex는 "deny"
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
#   Codex는 "ask"가 없으므로 이번 호출만 "deny"한다. 상태 파일에 단계를 이미 기록했으므로
#   같은 작업을 다시 시도하면 통과한다 → 모델이 사용자에게 알리고 확인받은 뒤 재시도하도록 사유에 적는다.
MSG="COST GATE: 이 세션의 누적 토큰이 $(fmt "$TOTAL")으로 임계값의 ${LEVEL}배($(fmt $((THRESHOLD * LEVEL))))를 넘었습니다."
NEXT="다음 확인은 $(fmt $((THRESHOLD * (LEVEL + 1))))에서 합니다. (임계값 변경: COST_GATE_TOKENS)"
if [ "$AGENT" = "codex" ]; then
  DECISION=deny
  REASON="$MSG 이 도구 호출은 한 번 막았습니다. 사용자에게 누적 사용량을 알리고 계속할지 확인한 뒤, 같은 작업을 다시 시도하면 진행됩니다. $NEXT"
else
  DECISION=ask
  REASON="$MSG 계속 진행할까요? $NEXT"
fi
cat << EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "${DECISION}",
    "permissionDecisionReason": "${REASON}"
  }
}
EOF

# 종료 코드 0: 정상 종료. 출력한 JSON이 결정으로 적용된다.
#   (참고: exit 2를 쓰면 JSON과 관계없이 stderr 내용을 사유로 도구가 차단된다)
exit 0