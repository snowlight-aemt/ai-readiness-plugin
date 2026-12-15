#!/bin/bash
# TDD Guard Hook — PreToolUse[Edit|Write]
# 구현 코드를 작성하려 할 때, 해당 모듈의 테스트 파일이 먼저 존재하는지 체크.
# 테스트 없이 구현 코드를 작성하려 하면 차단.

# [판정 흐름] 위에서부터 차례로 검사하고, 해당하는 단계에서 즉시 통과(exit 0)한다
#   1) file_path 없음                   → 통과
#   2) 테스트 파일 자체                  → 통과
#   3) 설정·문서·스타일 파일             → 통과
#   4) 타입 정의 파일                    → 통과
#   5) Next.js 프레임워크 파일           → 통과
#   6) .ts/.tsx/.js/.jsx 소스 파일       → 테스트 파일 후보 경로를 차례로 찾고,
#                                          하나도 없으면 deny JSON을 출력해 Edit/Write를 차단
#   7) 그 밖의 확장자(.py, .sh 등)       → 검사 대상이 아니므로 통과
#   ※ 테스트 파일의 "존재"만 확인한다. 내용이나 통과 여부는 보지 않는다.
#
# stdin으로 받은 훅 입력 JSON에서 수정 대상 파일 경로를 꺼낸다 (Edit·Write 모두 tool_input.file_path).
INPUT=$(cat)
FILE_PATH=$(echo "$INPUT" | jq -r '.tool_input.file_path // empty')

# 파일 경로가 없으면 통과
if [ -z "$FILE_PATH" ]; then
  exit 0
fi

# 테스트 파일 자체를 수정하는 건 허용
# 프로젝트 루트 기준 상대 경로만 본다. 프로젝트가 ~/test-projects/ 아래에 있어도 모든 파일이 통과하지 않게.
REL_PATH="${FILE_PATH#"${CLAUDE_PROJECT_DIR:-}"/}"
# test/spec이 '단어'로 있을 때만 테스트 파일로 본다 (파일명·폴더명 모두).
#   앞: 시작 또는 영문자가 아닌 글자(. - _ /)  → foo.test.ts, test-utils.ts, __tests__/, e2e-tests/
#   또는 camelCase 경계                         → setupTests.ts, fooSpec.ts
#   뒤: 끝 또는 소문자가 아닌 글자              → TestHelper.ts는 통과, Testimonial.tsx는 제외
#   → inspect.ts, latest.ts, contest/, specification.ts 같은 구현 파일은 검사 대상이 된다.
TEST_NAME_RE='(^|[^[:alpha:]])([Tt]est|[Ss]pec)s?([^[:lower:]]|$)|[[:lower:]](Test|Spec)s?([^[:lower:]]|$)'
if [[ "$REL_PATH" =~ $TEST_NAME_RE ]]; then
  exit 0
fi

# 설정/타입/스타일 파일은 테스트 불필요 — 허용
case "$FILE_PATH" in
  *.json|*.css|*.scss|*.md|*.yml|*.yaml|*.env*|*.config.*|*tailwind*|*postcss*|*next.config*|*tsconfig*)
    exit 0
    ;;
esac

# types/ 폴더는 테스트 불필요 — 허용
case "$FILE_PATH" in
  */types/*|*/types.ts|*/types.d.ts)
    exit 0
    ;;
esac

# Next.js 프레임워크 파일은 허용 (layout, page, loading, error, not-found, global styles)
case "$FILE_PATH" in
  */layout.tsx|*/layout.ts|*/page.tsx|*/page.ts|*/loading.tsx|*/error.tsx|*/not-found.tsx|*/globals.css)
    exit 0
    ;;
esac

# lib/ 또는 소스 파일이면 테스트 파일 존재 여부 확인
case "$FILE_PATH" in
  *.ts|*.tsx|*.js|*.jsx)
    # 파일명 추출
    DIR=$(dirname "$FILE_PATH")
    BASENAME=$(basename "$FILE_PATH" | sed -E 's/\.(ts|tsx|js|jsx)$//')

    # 테스트 파일 후보 경로들
    TEST_FOUND=false

    # 같은 폴더에 .test 파일
    # 후보 1) 같은 폴더: <이름>.test.<확장자> 또는 <이름>.spec.<확장자>
    for EXT in ts tsx js jsx; do
      if [ -f "${DIR}/${BASENAME}.test.${EXT}" ] || [ -f "${DIR}/${BASENAME}.spec.${EXT}" ]; then
        TEST_FOUND=true
        break
      fi
    done

    # __tests__ 폴더
    if [ "$TEST_FOUND" = false ]; then
      # 후보 2) <부모 폴더>/__tests__/<이름>.test.* 또는 <같은 폴더>/__tests__/<이름>.test.*  (.spec은 보지 않음)
      # PARENT는 후보 3에서도 쓰인다. 후보 1에서 찾았다면 이 블록과 후보 3이 모두 건너뛰어지므로 문제없다.
      PARENT=$(dirname "$DIR")
      for EXT in ts tsx js jsx; do
        if [ -f "${PARENT}/__tests__/${BASENAME}.test.${EXT}" ] || [ -f "${DIR}/__tests__/${BASENAME}.test.${EXT}" ]; then
          TEST_FOUND=true
          break
        fi
      done
    fi

    # tests/ 폴더 (같은 폴더 또는 부모 폴더)
    if [ "$TEST_FOUND" = false ]; then
      # 후보 3) <같은 폴더>/tests/ 또는 <부모 폴더>/tests/ 의 <이름>.test.* / <이름>.spec.*
      #         break 2 : 안쪽·바깥쪽 for를 한 번에 빠져나간다
      for EXT in ts tsx js jsx; do
        for TESTS_DIR in "${DIR}/tests" "${PARENT}/tests"; do
          if [ -f "${TESTS_DIR}/${BASENAME}.test.${EXT}" ] || [ -f "${TESTS_DIR}/${BASENAME}.spec.${EXT}" ]; then
            TEST_FOUND=true
            break 2
          fi
        done
      done
    fi

    # src/__tests__/ 또는 tests/ 루트 테스트 폴더
    if [ "$TEST_FOUND" = false ]; then
      # 후보 4) 저장소 루트 기준 src/__tests__/<이름>.test.* , tests/<이름>.test.* , tests/<이름>.spec.*
      #         git 저장소가 아니면 현재 디렉터리(.)를 루트로 본다
      PROJECT_ROOT=$(git rev-parse --show-toplevel 2>/dev/null || echo ".")
      for EXT in ts tsx js jsx; do
        if [ -f "${PROJECT_ROOT}/src/__tests__/${BASENAME}.test.${EXT}" ] \
          || [ -f "${PROJECT_ROOT}/tests/${BASENAME}.test.${EXT}" ] \
          || [ -f "${PROJECT_ROOT}/tests/${BASENAME}.spec.${EXT}" ]; then
          TEST_FOUND=true
          break
        fi
      done
    fi

    # 후보를 모두 찾지 못함 → permissionDecision "deny" JSON을 stdout에 출력
    # Claude Code가 이 Edit/Write를 차단하고, 사유 문구를 Claude에게 전달한다.
    if [ "$TEST_FOUND" = false ]; then
      cat << EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "TDD GUARD: '${BASENAME}'에 대한 테스트 파일이 존재하지 않습니다. 구현 코드를 작성하기 전에 테스트를 먼저 작성하세요. (테스트 파일 예: ${BASENAME}.test.ts)"
  }
}
EOF
    fi
    ;;
esac

# deny JSON을 출력한 경우에도 exit 0. 차단은 종료 코드가 아니라 JSON의 permissionDecision으로 이뤄진다.
exit 0
