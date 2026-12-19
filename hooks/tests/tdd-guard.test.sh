#!/bin/bash
# tdd-guard.sh 테스트. 실행: bash hooks/tests/tdd-guard.test.sh
set -u
HOOK="$(cd "$(dirname "$0")/.." && pwd)/tdd-guard.sh"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
# 프로젝트를 일부러 이름에 test가 든 폴더 아래에 둔다 (상위 경로는 판정에 쓰지 않아야 한다)
export CLAUDE_PROJECT_DIR="$WORK/test-projects/app"
P="$CLAUDE_PROJECT_DIR"
mkdir -p "$P/src"
FAIL=0

run() { # file_path -> stdout
  printf '{"tool_name":"Write","tool_input":{"file_path":"%s"}}' "$1" | (cd "$P" && bash "$HOOK")
}
check() { # name expected(deny|pass) file_path
  local got=pass
  run "$3" | grep -q '"permissionDecision": *"deny"' && got=deny
  if [ "$got" = "$2" ]; then echo "ok   $1"; else echo "FAIL $1 (expected $2, got $got)"; FAIL=1; fi
}

# 1) 테스트 파일 자체는 통과
check "foo.test.ts"            pass "$P/src/foo.test.ts"
check "foo.spec.tsx"           pass "$P/src/foo.spec.tsx"
check "__tests__/ 안의 파일"   pass "$P/src/__tests__/foo.ts"
check "tests/ 안의 파일"       pass "$P/tests/helper.ts"
check "test/ 안의 파일"        pass "$P/test/helper.ts"
check "e2e-tests/ 안의 파일"   pass "$P/e2e-tests/login.ts"
check "test-utils.tsx"         pass "$P/src/test-utils.tsx"
check "setupTests.ts"          pass "$P/src/setupTests.ts"
check "TestHelper.ts"          pass "$P/src/TestHelper.ts"

# 2) 이름에 test/spec 글자만 들어간 구현 파일은 검사 대상 (테스트 없으면 차단)
check "inspect.ts"             deny "$P/src/inspect.ts"
check "latest.ts"              deny "$P/src/latest.ts"
check "contest/ 안의 파일"     deny "$P/src/contest/entry.ts"
check "specification.ts"       deny "$P/src/specification.ts"
check "Testimonial.tsx"        deny "$P/src/Testimonial.tsx"

# 3) 프로젝트 상위 경로의 test는 판정에 쓰지 않는다
check "상위 경로 test-projects" deny "$P/src/foo.ts"

# 4) 기존 동작: 테스트 파일이 있으면 구현 파일 통과
touch "$P/src/inspect.test.ts"
check "테스트가 있는 inspect.ts" pass "$P/src/inspect.ts"

# 5) Codex apply_patch: 패치 문자열의 경로(cwd 기준 상대경로)를 파일마다 판정한다.
#    Codex는 CLAUDE_PROJECT_DIR를 주지 않으므로 이 블록에서는 빼고 stdin의 cwd만 준다.
run_patch() { # patch -> stdout
  jq -n --arg cwd "$P" --arg patch "$1" '{tool_name:"apply_patch",cwd:$cwd,tool_input:{command:$patch}}' \
    | (cd "$P" && env -u CLAUDE_PROJECT_DIR bash "$HOOK")
}
check_patch() { # name expected(deny|pass) patch
  local got=pass
  run_patch "$3" | grep -q '"permissionDecision": *"deny"' && got=deny
  if [ "$got" = "$2" ]; then echo "ok   $1"; else echo "FAIL $1 (expected $2, got $got)"; FAIL=1; fi
}
patch() { printf '*** Begin Patch\n%s\n*** End Patch' "$1"; }

check_patch "codex: 테스트 없는 파일 Add"       deny "$(patch $'*** Add File: src/foo.ts\n+x')"
check_patch "codex: 테스트 있는 파일 Update"    pass "$(patch $'*** Update File: src/inspect.ts\n@@\n-a\n+b')"
check_patch "codex: 테스트 파일 자체 Add"       pass "$(patch $'*** Add File: src/foo.test.ts\n+x')"
check_patch "codex: Delete만 있음"              pass "$(patch '*** Delete File: src/foo.ts')"
check_patch "codex: 여러 파일 중 하나 위반"     deny "$(patch $'*** Update File: src/inspect.ts\n@@\n+b\n*** Add File: src/bar.ts\n+x')"
check_patch "codex: Move to 대상이 위반"        deny "$(patch $'*** Update File: src/inspect.ts\n*** Move to: src/moved.ts\n@@\n+b')"
check_patch "codex: 상위 경로 test-projects"    deny "$(patch $'*** Add File: src/latest.ts\n+x')"
check_patch "codex: 비대상 확장자"              pass "$(patch $'*** Add File: notes.txt\n+x')"
# 위반 파일 이름이 사유에 모두 나와야 한다
reason=$(run_patch "$(patch $'*** Add File: src/a1.ts\n+x\n*** Add File: src/b2.ts\n+x')")
if echo "$reason" | grep -q a1 && echo "$reason" | grep -q b2; then echo "ok   codex: 사유에 위반 파일 모두 표시"
else echo "FAIL codex: 사유에 위반 파일 모두 표시"; FAIL=1; fi

exit $FAIL
