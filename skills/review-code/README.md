# review-code

변경 사항을 correctness·security·conventions 리뷰어 3개가 동시에 리뷰하고, 코드와 대조해 확인한 지적만 PR 인라인 코멘트로 게시하는 스킬이다. 코드는 고치지 않는다.

이 문서는 사람을 위한 사용 안내다. Claude가 따르는 절차, 심각도 기준, 출력 형식은 [SKILL.md](SKILL.md)에 있다. 동작을 바꾸려면 `SKILL.md`를 고친다.

## 사용법

| 명령 | 리뷰하는 코드 |
|---|---|
| `/ai-readiness:review-code` | 현재 작업 폴더. 기본 브랜치에서 갈라진 뒤의 변경이며 커밋하지 않은 수정도 포함한다. 변경이 없으면 마지막 커밋 |
| `/ai-readiness:review-code #2` | GitHub에 푸시된 PR #2의 최신 커밋 |
| `/ai-readiness:review-code 브랜치명` | 로컬에 있는 그 브랜치의 커밋 |
| `/ai-readiness:review-code 커밋` | 그 커밋 하나의 변경 |
| `/ai-readiness:review-code 경로` | 그 경로의 현재 파일 전체 |

푸시 전 점검은 `/ai-readiness:review-code`, PR 리뷰는 `/ai-readiness:review-code #번호`를 쓴다.

PR 번호를 붙이면 현재 브랜치나 커밋하지 않은 수정과 상관없이 PR의 코드만 본다. 작업 폴더는 바뀌지 않는다. PR의 제목, 설명, 기존 댓글은 리뷰에 쓰지 않는다.

## 결과가 나오는 곳

다음을 모두 만족하면 PR에 리뷰 1개(전체 요약 + 인라인 코멘트)로 게시하고, 화면에는 판정, 심각도 집계, 링크만 표시한다.

- 대상이 PR이거나, 대상 브랜치에 열린 PR이 있다.
- 리뷰한 커밋이 PR의 최신 커밋과 같다.
- 커밋하지 않은 변경을 함께 리뷰하지 않았다.
- 같은 커밋에 이미 게시한 리뷰가 없다.

하나라도 아니면 전체 결과를 화면에 출력한다. 커밋이나 경로를 리뷰할 때는 항상 화면에 출력한다.

PR에 게시하려면 `gh`에 로그인되어 있어야 한다.

## `--workflow` 옵션

리뷰어 3개를 Agent 대신 Workflow로 실행한다. 직접 붙일 때만 켜진다.

```
/ai-readiness:review-code #2 --workflow
```

- 정해진 형식의 보고서를 강제한다. 실패한 리뷰어는 다시 띄우지 않고 "검토 안 됨"으로 표시한다.
- 토큰은 주로 리뷰어 수에 따라 늘어난다. 리뷰어가 3개인 지금은 같은 코드를 한 번씩 돌렸을 때 기본 방식과 비슷했다.
- 요청 문장이 리뷰어에게 그대로 전달된다. 의심 가는 곳이나 예상 결함을 적으면 리뷰가 그쪽으로 치우칠 수 있다.

## 알아둘 점

- 푸시하지 않은 커밋과 수정은 `#번호` 리뷰에 들어가지 않는다.
- 항상 일반 코멘트로 게시한다. 판정이 `Blocked`여도 GitHub에서 병합이 막히지 않는다.
- 새 커밋을 올리고 다시 리뷰하면, 고치지 않은 지적이 다시 달릴 수 있다.
- diff에 없는 줄의 지적은 인라인으로 달 수 없어 요약 끝에 적힌다.
- 분당 도구 호출이 많다. `threshold_guard.py` 훅의 기본 한도(60초에 30회)에 걸리면 리뷰어가 보고서 없이 멈출 수 있다. 쓰는 프로젝트의 `.claude/settings.json`에서 `env.GUARD_MAX_CALLS_PER_MIN`을 `"90"` 정도로 올린다. 다른 작업의 루프 감지도 그만큼 느슨해진다.
- 현재 폴더의 `CLAUDE.md`도 리뷰어에게 전달된다. PR의 `CLAUDE.md`와 다르면 두 기준이 섞일 수 있다.
- 지적이 없다고 결함이 없는 것은 아니다. 앱 전체를 한 번에 본 시험에서는 이미 알던 결함 7개 중 2개만 찾았다.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `SKILL.md` | Claude가 따르는 절차와 규칙 |
| `workflow.js` | `--workflow`일 때 실행하는 스크립트 |
| `post-review.mjs` | 게시 조건을 확인하고 PR에 리뷰를 게시하는 스크립트 |
| `agents/review-correctness.md` | 로직 오류, 경계 조건, 경쟁 조건, 오류 처리 |
| `agents/review-security.md` | 인증·인가, DB 권한, 비밀값 노출, 입력 검증 |
| `agents/review-conventions.md` | `CLAUDE.md`·`AGENTS.md`와 `docs/`에 적힌 규칙 위반 |

리뷰어는 파일을 읽고 검색만 할 수 있다(`Read, Grep, Glob`).

게시될 내용을 미리 보려면 `--dry-run`을 붙인다. GitHub에 게시하지 않고 요청 내용만 출력한다.

```
node <스킬 폴더>/post-review.mjs <PR 번호> <커밋 SHA> <review.json> --dry-run
```

다른 도구의 리뷰를 게시할 때는 `REVIEW_AUTHOR=Codex`처럼 작성자 표시를 바꾼다. 같은 커밋의 중복 게시는 작성자별로 막는다.

- 의존: `git`, `gh`(PR 리뷰·게시), Node.js 20+(게시 스크립트)
- 테스트: `node --test skills/review-code/tests/*.test.mjs`
