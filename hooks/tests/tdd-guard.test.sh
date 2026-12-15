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

exit $FAIL
