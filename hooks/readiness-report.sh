#!/usr/bin/env bash
# PreToolUse(Bash) 훅: `git commit` 직전에 /ai-readiness:ai-readiness-cartography 를 헤드리스로 실행해
# report/readiness-<YYYY-MM-DD>.html 을 만들고 git add 하여 이번 커밋에 포함시킨다.
#
# - 동기 실행이라 커밋이 스킬 실행 시간(수 분)만큼 지연된다.
# - 어떤 경우에도 exit 0: 리포트 생성이 실패해도 커밋은 막지 않는다 (경고만 표시).
# - 같은 날 여러 번 커밋하면 같은 파일을 덮어쓴다.
# - 우회: 명령에 `READINESS_SKIP=1 git commit ...` 처럼 붙인다.
#   (훅은 명령 실행 전에 돌아 인라인 환경변수가 전달되지 않으므로, 명령 문자열에서 직접 찾는다.
#    Claude Code 실행 환경에 READINESS_SKIP 을 export 해도 우회된다.)
# - 재귀 방지: 자식 claude 세션에 READINESS_HOOK_RUNNING=1 을 넘겨 자식의 훅이 다시 실행되지 않게 한다.

# [전체 흐름]
#   [1] 건너뛸 조건 확인 (재귀 실행 / 우회 환경변수 / git commit이 아닌 명령)
#   [2] git 저장소 최상위 폴더로 이동
#   [3] 출력 경로·임시 작업 폴더 준비
#   [4] 헤드리스 claude로 스킬 실행 (끝날 때까지 커밋 대기)
#   [5] 리포트가 생기면 git add, 결과를 systemMessage로 안내 → 항상 exit 0
#
# [1] 실행하지 않을 조건
#     READINESS_HOOK_RUNNING : 이 훅이 띄운 자식 claude 세션 안이면 즉시 통과 (무한 재귀 방지)
#     READINESS_SKIP         : Claude Code 실행 환경에 export된 우회 플래그
[ -n "${READINESS_HOOK_RUNNING:-}" ] && exit 0
[ -n "${READINESS_SKIP:-}" ] && exit 0

# stdin의 훅 입력(JSON)에서 실행하려는 Bash 명령을 꺼낸다.
cmd=$(jq -r '.tool_input.command // empty' 2>/dev/null)
[ -z "$cmd" ] && exit 0
# 명령 문자열 안에 인라인으로 붙은 'READINESS_SKIP=1'을 찾는다.
# 앞: 줄 시작 / 공백 / ; & | (   뒤: 공백 / 줄 끝   → 'XREADINESS_SKIP=1' 같은 오탐을 피한다.
echo "$cmd" | grep -qE '(^|[[:space:];&|(])READINESS_SKIP=1([[:space:]]|$)' && exit 0

# `git commit` 인지 판별: 명령 시작이나 ; & | ( 뒤에 오는 git [-C dir] commit 만 대상.
# (따옴표 안의 문구나 `git commit-tree` 같은 다른 서브커맨드는 제외한다.)
echo "$cmd" | grep -qE '(^|[;&|(])[[:space:]]*git[[:space:]]+(-C[[:space:]]+[^[:space:]]+[[:space:]]+)?commit([[:space:]]|$)' || exit 0

# [2] 프로젝트 폴더(CLAUDE_PROJECT_DIR, 없으면 현재 폴더) → git 최상위 폴더로 이동
#     git 저장소가 아니면 리포트를 만들 수 없으므로 통과
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
cd "$root" || exit 0

# [3] 출력 경로 준비
#     out  : 저장소 안의 최종 HTML (날짜별 1개, 같은 날 다시 커밋하면 덮어씀)
#     work : 저장소 밖 임시 폴더 (근거 JSON, claude 실행 로그 → 커밋에 섞이지 않음)
date=$(date +%F)
out="report/readiness-${date}.html"
work=$(mktemp -d "${TMPDIR:-/tmp}/readiness.XXXXXX")   # 근거 JSON 등 중간 산출물 (저장소 밖)
log="$work/claude.log"
mkdir -p report

# 플러그인 스킬은 /<플러그인명>:<스킬명> 으로 호출된다.
prompt="/ai-readiness:ai-readiness-cartography 현재 디렉토리의 저장소를 채점하라. 최종 산출물인 한 장짜리 HTML 대시보드를 정확히 '${out}' 경로에 저장하라. 근거 JSON 등 중간 산출물은 '${work}' 아래에만 두고 저장소 안에는 만들지 마라. '${out}' 외에 저장소의 어떤 파일도 수정하지 말고, git 커밋·푸시는 하지 마라."

# [4] 헤드리스 claude 실행 (동기 실행이라 끝날 때까지 커밋이 기다린다)
#     -p                              : 프롬프트 1회 실행 후 종료하는 비대화형 모드
#     --dangerously-skip-permissions  : 권한 확인 프롬프트 없이 실행 (응답할 사람이 없으므로)
#     </dev/null                      : 자식 프로세스가 훅의 stdin을 읽지 않도록 차단
#     stdout/stderr                   : 모두 work 폴더의 로그 파일로
READINESS_HOOK_RUNNING=1 claude -p "$prompt" --dangerously-skip-permissions </dev/null >"$log" 2>&1
status=$?

emit() {  # 사용자에게 보일 메시지를 훅 JSON으로 출력
  # systemMessage: 사용자 화면에 표시만 되는 안내 문구 (도구 실행 허용/차단에는 영향 없음)
  jq -n --arg m "$1" '{systemMessage: $m}'
}

# [5] 결과 처리
#     리포트 파일이 있고 비어 있지 않으면(-s) 스테이징 → 곧 실행될 git commit에 함께 포함된다.
#     실패해도 경고만 보여 주고 exit 0 → 커밋은 그대로 진행된다.
if [ -s "$out" ]; then
  git add -- "$out" 2>/dev/null
  emit "AI-readiness 리포트를 생성해 커밋에 포함했습니다: ${out}"
else
  emit "AI-readiness 리포트 생성 실패(claude 종료 코드 ${status}) — 리포트 없이 커밋을 진행합니다. 로그: ${log}"
fi
exit 0
