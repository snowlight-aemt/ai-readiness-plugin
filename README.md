# ai-readiness

저장소가 코딩 에이전트와 일할 준비가 됐는지 채점하고, 에이전트 작업을 설계·검증·감시하는 스킬과 훅을 모은 플러그인. Claude Code와 Codex(codex-cli 0.179에서 확인)에서 같은 저장소로 동작한다.

스킬 호출: Claude Code는 `/ai-readiness:<스킬>`, Codex는 `$ai-readiness:<스킬>`(또는 `/skills`에서 선택).

| 구성 | 내용 |
|------|------|
| `skills/ai-readiness-cartography/` | 100점(7개 카테고리) 채점 + 근거 JSON + 한 장짜리 HTML 대시보드. 호출: `/ai-readiness:ai-readiness-cartography` |
| `skills/harness/` | 문서(PRD·ADR·ARCHITECTURE) 부트스트랩 → step 설계 → `phases/` 생성 → `execute.py`로 step별 헤드리스 실행·자가 교정·커밋. 호출: `/ai-readiness:harness` |
| `skills/review/` | Harness 문서(CLAUDE.md·ARCHITECTURE.md·ADR.md) 기준으로 변경 사항이 아키텍처·기술 스택·테스트·CRITICAL 규칙·빌드를 지키는지 체크리스트 표로 보고. 호출: `/ai-readiness:review` |
| `skills/review-code/` + `agents/` | 변경 사항을 correctness·security·conventions 리뷰어 3개로 병렬 리뷰하고, 검증한 지적을 PR 인라인 코멘트로 게시. 호출: `/ai-readiness:review-code` |
| `skills/owasp-scan/` | OWASP Top 10:2025(A01~A10) 기준으로 저장소 전체를 정적 점검해 보고서(Markdown·HTML)를 만들고, 비공개 저장소면 확정 지적을 이슈로 등록. 호출: `/ai-readiness:owasp-scan` |
| `skills/supabase-advisors/` | Supabase `get_advisors`의 보안·성능·상태 지적을 프로젝트 코드·문서와 대조해 채점하고 HTML 제안서를 만든다. 사용자가 번호로 요청한 항목만 개선. 호출: `/ai-readiness:supabase-advisors` |
| `skills/handoff/` | 대화 맥락을 `docs/tmp/`의 인계 문서로 저장하고, 새 세션에서 현재 브랜치의 최신 문서를 읽어 이어간다. 호출: `/ai-readiness:handoff`(저장), `/ai-readiness:handoff load`(불러오기) |
| `skills/improve-token-efficiency/` | 이 프로젝트의 Claude Code 세션 기록(`~/.claude/projects`)으로 토큰·API 정가 환산 금액·캐시 적중률·어림 점수를 세고 HTML 보고서 생성. 호출: `/ai-readiness:improve-token-efficiency` |
| `hooks/tdd-guard.sh` | Edit/Write(Codex는 apply_patch)로 JS/TS 구현 파일을 쓰기 전에 테스트 파일이 있는지 확인하고, 없으면 차단 |
| `hooks/cost-gate.sh` | 세션 누적 토큰이 임계값(기본 5M)의 배수를 넘을 때마다 도구 실행을 멈추고 계속할지 확인 요청 (Codex는 1회 차단) |
| `hooks/audit_log.py` | 모든 도구 호출(성공·실패)을 `~/.claude/audit.jsonl`(Codex는 `~/.codex/audit.jsonl`)에 JSON 한 줄씩 기록 (민감값 가림) |
| `hooks/threshold_guard.py` | 분당 도구 호출(루프)·분당 토큰(폭주)이 임계값을 넘으면 작업을 멈추고 audit log에 경보 기록 |
| `hooks/secret_guard.py` | `.env*`·개인 키 같은 위험한 파일의 접근과, 그 파일이 든 커밋·push를 차단 |
| `hooks/readiness-report.sh` | **비활성** (v1.3.0에서 `hooks.json` 등록 해제). `git commit` 직전에 cartography 스킬을 헤드리스로 실행해 `report/readiness-<날짜>.html`을 커밋에 포함하던 훅 |

## 설치

### Claude Code

```
/plugin marketplace add <이 저장소 경로>
/plugin install ai-readiness@ai-readiness-local
```

설치 후 `/hooks`를 한 번 열거나 세션을 재시작해야 훅이 로드됩니다.
설치 없이 한 세션만 써 보려면: `claude --plugin-dir <이 저장소 경로>`

### Codex

같은 `.claude-plugin/` 매니페스트를 Codex가 그대로 읽는다(별도 매니페스트 없음).

```bash
codex plugin marketplace add <이 저장소 경로>
codex plugin add ai-readiness@ai-readiness-local
```

- 플러그인 훅은 설치만으로는 실행되지 않는다. 세션에서 `/hooks`를 열어 훅을 검토·신뢰해야 한다(`codex exec`에서 일회성으로 건너뛰려면 `--dangerously-bypass-hook-trust`).
- 저장소를 고친 뒤에는 `codex plugin add ai-readiness@ai-readiness-local`로 다시 설치해야 캐시(`~/.codex/plugins/cache/`)에 반영된다.
- 제거: `codex plugin remove ai-readiness@ai-readiness-local`, `codex plugin marketplace remove ai-readiness-local`

### Codex에서 다른 점

| 구성 | Claude Code | Codex |
|------|-------------|-------|
| tdd-guard | Edit/Write의 `file_path` | `apply_patch` 패치의 `Add File`·`Update File`·`Move to` 경로를 모두 검사(하나라도 위반이면 차단). 프로젝트 루트는 훅 입력의 `cwd` |
| cost-gate | `ask`로 확인 창 | Codex는 `ask`를 지원하지 않아(실패로 처리되고 도구가 그대로 실행됨) 구간마다 **한 번 `deny`**. 같은 작업을 다시 시도하면 통과. Codex는 사용량(`token_count`)을 도구 호출이 끝난 뒤 기록하므로 한 호출 늦게 반영된다(세션 첫 도구 호출은 항상 통과) |
| audit-log | 실패 호출은 `PostToolUseFailure`로 `ok: false` | 실패 이벤트가 없어 성공·실패를 구분하지 못한다(`ok`는 `tool_response`로만 판정). 기본 경로 `~/.codex/audit.jsonl` |
| threshold-guard | 새 토큰 = `input + cache_write + output` | rollout의 `token_count.last_token_usage`로 `input - cached_input + output` |
| harness | 호스트와 무관하게 `--agent claude`(기본, `claude -p`, Sonnet 5.5) | `--agent codex`이면 `codex exec`(GPT-6.2-Sol, 추론 강도 medium). 루트 규칙 파일로 `AGENTS.md`도 읽는다 |
| review-code | 지원 | **미지원** (리뷰어가 Claude Code 플러그인 에이전트다) |
| improve-token-efficiency | 지원 | **미지원** (Codex 세션 기록 파서는 후속 작업) |

## 스킬: ai-readiness-cartography

- 저장소는 읽기만 하고 JSON(`score.py --json`)과 HTML(`fill_template.py`) 두 파일만 쓴다. 두 파일에는 저장소 이름·브랜치·파일 경로가 들어가니 공개 전에 확인한다.
- 스크립트만 쓰기: `python3 -I skills/ai-readiness-cartography/scripts/score.py <저장소> --json score.json` → `fill_template.py score.json -o map.html` → `fill_template.py --check map.html`
- 루브릭(배점·등급 기준): `skills/ai-readiness-cartography/references/scoring-rubric.md`. 한계와 원본 설치 안내: `skills/ai-readiness-cartography/README.md`
- 테스트: `python3 -I skills/ai-readiness-cartography/tests/run_tests.py`
- 의존: Python 3.11+ (표준 라이브러리만). git이 있으면 낡음 판정이 정확하다. 대시보드는 Google Fonts를 부르며 오프라인이면 시스템 글꼴로 보인다.

## 스킬: harness

- `execute.py`는 **실행한 폴더를 프로젝트 루트로** 쓴다. 프로젝트 루트(`phases/`가 있는 폴더)에서 실행한다:
  `python3 <harness 스킬 디렉토리>/scripts/execute.py <task-name> [--agent claude|codex]`
- step마다 `claude -p --dangerously-skip-permissions --model claude-sonnet-5-5`(`--agent codex`면 `codex exec --dangerously-bypass-approvals-and-sandbox --json -m gpt-6.2-sol -c model_reasoning_effort="medium"`)를 실행하고, 브랜치 `feat-<task-name>`에 step별로 커밋한다.
- 가드레일로 루트의 `CLAUDE.md`·`AGENTS.md`(내용이 같으면 한 번. SKILL 0단계가 둘 다 같은 내용의 실제 파일로 만들고, 실행 전 점검에서 `CLAUDE.md` 기준으로 맞춘다)와 `docs/*.md`를 매 step 프롬프트에 넣는다.
- git 저장소에 커밋이 하나 이상 있어야 한다 (SKILL.md 0단계 5번이 준비한다). `phases/` 밖에 커밋하지 않은 변경이 있으면 시작하지 않는다.
- step 실행이 30분을 넘기면 실패로 기록하고 재시도한다(최대 3회). 그때까지의 출력은 `step<N>-output.json`에 `exitCode: null`로 남는다. 에이전트가 띄운 하위 프로세스(개발 서버 등)는 남아 있을 수 있다.
- 커밋·push 전에 `hooks/secret_guard.py --check`로 위험한 파일을 검사하고, 있으면 중단한다.
- 테스트: `cd skills/harness/scripts && uvx pytest -q test_execute.py`
- 의존: `git`, `claude` 또는 `codex`, Python 3

## 스킬: review

- 프로젝트 루트의 `CLAUDE.md`(또는 `AGENTS.md`), `docs/ARCHITECTURE.md`, `docs/ADR.md`를 기준으로 삼는다. harness 스킬의 부트스트랩으로 만든 문서 구성을 전제로 한다.
- 결과는 5개 항목(아키텍처·기술 스택·테스트·CRITICAL 규칙·빌드)의 ✅/❌ 표와 위반 시 수정 방안. 스크립트 없이 지침(SKILL.md)만으로 동작한다.
- 일반적인 버그 탐색이나 보안 점검용이 아니다. 그 용도에는 review-code를 쓴다.

## 스킬: review-code

- 대상: `[#PR번호 | 브랜치 | 커밋 | 경로]`, 생략하면 현재 변경 사항. 열린 PR이 있고 리뷰한 커밋이 PR의 최신 커밋이면 PR에 게시하고, 아니면 화면에 출력한다.
- 리뷰어(`agents/review-*.md`)는 읽기 전용(`Read, Grep, Glob`)이다. 기준은 대상 프로젝트의 `CLAUDE.md`·`AGENTS.md`와 `docs/`에서 읽는다.
- `--workflow`를 붙이면 리뷰어를 Workflow로 실행한다.
- threshold-guard 기본 한도에 걸릴 수 있어 `GUARD_MAX_CALLS_PER_MIN`을 90 정도로 올리는 것이 좋다. 자세한 사용법: `skills/review-code/README.md`
- 테스트: `node --test skills/review-code/tests/*.test.mjs`
- 의존: `git`, `gh`, Node.js 20+

## 스킬: owasp-scan

- 대상: `[경로] [--no-issues]`, 경로를 생략하면 저장소 전체. 코드는 고치지 않는다.
- 보고서는 실행한 저장소의 `.security-scan/`(`.gitignore` 포함)에 쓴다. 고치기 전 취약점이 들어 있으니 공유에 주의한다.
- 사용자가 볼 HTML은 `scripts/render-report.mjs`가 Markdown 보고서를 변환해 만든다. 외부 자원 없는 한 파일이다. Markdown은 재스캔 비교에 쓴다.
- 이슈는 비공개 저장소에만 등록하고, 같은 지적은 닫힌 이슈까지 찾아 건너뛴다.
- 읽기 도구만 주는 CI에서도 쓸 수 있다. 입력 파일과 출력은 `SKILL.md`의 "읽기 전용 환경"을 따른다.
- 테스트: `node --test skills/owasp-scan/tests/*.test.mjs`
- 의존: `git`, `gh`(이슈 등록), Node.js 20+

## 스킬: supabase-advisors

- 제안과 개선을 나눠 쓴다. 처음에는 제안서만 만들고, 사용자가 번호로 요청한 항목만 마이그레이션을 작성한다. 원격 적용 전에 SQL을 보여 주고 다시 승인받는다.
- 제안서는 실행한 저장소의 `.db-advisors/`에 쓴다. DB 약점이 들어 있으니 `.gitignore`에 넣고 공유에 주의한다.
- DB 용도(개발·운영)와 보류 결정은 대상 프로젝트의 `docs/DB_ADVISORS.md`에 기록한다.
- 채점 기준: `skills/supabase-advisors/references/rubric.md`
- 스크립트 없이 지침(SKILL.md)과 HTML 템플릿만으로 동작한다.
- 의존: Supabase MCP, Supabase CLI v3(`npx supabase`, 원격 적용), `git`

## 스킬: handoff

- 저장: `docs/tmp/handoff-<yyyymmdd>-<번호>-<브랜치>.md`를 항상 새 파일로 만든다. 커밋하거나 `.gitignore`를 고치지 않는다.
- 불러오기(`load`): 현재 브랜치의 최신 문서를 읽고, 문서를 쓴 뒤 달라진 상태를 확인해 요약한다.
- 문서에는 대화 내용이 들어가므로 커밋하기 전에 확인한다. 작업이 끝나면 사용자 확인을 받고 지운다.
- 스크립트 없이 지침(SKILL.md)만으로 동작한다.

## 스킬: improve-token-efficiency

- 원본: [jha0313/skills_repo](https://github.com/jha0313/skills_repo/tree/main/improve-token-efficiency) (MIT, 커밋 `7047d5e`)를 가져와 스크립트에 주석만 추가함 (동작 변경 없음)
- Claude Code 세션 기록 전용이다. Codex는 아직 지원하지 않는다.
- 결과는 실행한 폴더의 `./token-report/`(0600 권한, 새로 만들면 `.gitignore` 포함)에 쓴다. 세션 id·프로젝트 이름이 들어 있으니 공유에 주의.
- 금액은 API 정가 환산 추정이며 구독 청구액이 아니다. 가격표: `skills/improve-token-efficiency/references/pricing.json`(90일 지나면 경고)
- 테스트: `python3 -I skills/improve-token-efficiency/tests/run_tests.py`
- 의존: Python 3.11+ (추가 패키지·네트워크 없음)

## 훅 동작

### readiness-report (비활성)

- 현재 `hooks/hooks.json`에 등록돼 있지 않아 실행되지 않는다. 다시 켜려면 `hooks/hooks.json.20261213`의 `"matcher": "Bash"` 항목을 `hooks/hooks.json`의 `PreToolUse` 배열에 추가한다.
- 대상: Bash로 실행하는 `git commit`, `git -C <dir> commit` (`git status`, `git commit-tree` 등은 제외)
- 동기 실행이라 커밋이 스킬 실행 시간(수 분)만큼 지연된다. 같은 날 여러 번 커밋하면 같은 파일을 덮어쓴다.
- 리포트 생성이 실패해도 커밋은 막지 않고 경고만 표시한다.
- 우회: `READINESS_SKIP=1 git commit ...`
- 자식 `claude -p`는 `--dangerously-skip-permissions`로 실행된다 (헤드리스라 권한 프롬프트에 답할 수 없음).
- 의존: `jq`, `claude`, `git`, Python 3.11+ (스킬)

### tdd-guard

- 대상: Edit/Write(Codex는 apply_patch)로 쓰는 `.ts`, `.tsx`, `.js`, `.jsx` 파일
- 같은 폴더의 `<이름>.test.*`/`<이름>.spec.*`, `__tests__/<이름>.test.*`, `src/__tests__/<이름>.test.*`, `tests/<이름>.test.*`/`tests/<이름>.spec.*`(같은 폴더·부모 폴더·프로젝트 루트) 중 하나가 있어야 허용
- 예외(항상 허용): 테스트 파일 자체(프로젝트 기준 경로에 `test`/`spec`이 단어로 있을 때: `foo.test.ts`, `test-utils.ts`, `setupTests.ts`, `__tests__/`, `tests/` 등. `inspect.ts`, `latest.ts`는 해당 없음), 설정·스타일·문서 파일(`.json`, `.css`, `.md`, `*.config.*` 등), `types/`, Next.js 프레임워크 파일(`page`, `layout`, `loading`, `error`, `not-found`)
- 플러그인을 켠 모든 프로젝트에 적용된다. 테스트가 없는 기존 JS/TS 파일은 수정도 막힌다.
- 의존: `jq`
- 테스트: `bash hooks/tests/tdd-guard.test.sh`

### secret-guard

- 대상: Read·Edit·Write·NotebookEdit·Grep·Bash·Monitor(Codex는 Bash·apply_patch) 실행 직전
- 위험한 파일: `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa` 등 SSH 개인 키, `credentials.json`, `.aws/credentials`, `.netrc`, `.pgpass`. `.example`·`.sample`·`.template`·`.dist`로 끝나면 허용
- 접근: 파일 경로나 셸 명령에 위험한 파일 이름이 나오면 차단. 내용을 읽지 않는 `git rm --cached`·`git restore --staged`·`git check-ignore`와 `--exclude=` 옵션은 허용. `cat`·`tee`로 파일에 쓰는 따옴표 친 heredoc(`<<'EOF'`)의 본문은 명령 전체가 `mkdir`·`wc` 같은 무해한 명령뿐일 때만 검사하지 않는다
- 커밋: 스테이징된 파일(`-a`면 수정된 파일, 같은 명령에 `git add`가 있으면 새 파일까지)에 있으면 차단. 추적에서 빼는 커밋은 허용
- push: 아직 원격에 없는 커밋에 있으면 차단. 나중 커밋에서 지웠어도 이력에 남으므로 차단한다.
- 한계: 파일 **이름**만 본다. 다른 이름의 파일이나 로그에 복사된 키 값, 셸 변수·와일드카드로 이름을 숨긴 명령, 위험한 파일을 스스로 읽는 프로그램(`npm run dev` 등)은 막지 못한다. 이름만 언급하는 명령(커밋 메시지의 `.env` 등)도 막힌다. 사용자가 터미널에서 직접 하는 git 명령에는 적용되지 않는다.
- 테스트: `python3 -m unittest discover -s hooks/tests -p 'test_*.py'`
- 의존: Python 3, `git`

### cost-gate

- 대상: 모든 도구 호출 직전(PreToolUse `*`)
- 세션 기록(`transcript_path`)의 응답 usage를 `message.id` 기준으로 중복 제거해 `input + cache_write + cache_read + output`을 합산한다.
- 합계가 임계값의 1배·2배·3배…를 처음 넘을 때마다 `permissionDecision: "ask"`로 실행을 멈추고 확인을 요청한다(Codex는 `"deny"` 1회). 같은 구간에서는 다시 묻지 않는다.
- Codex는 rollout의 마지막 `token_count.info.total_token_usage.total_tokens`(세션 누적값)를 쓴다.
- 임계값: `COST_GATE_TOKENS` 환경 변수 (기본 `5000000`, `0`이면 비활성). `settings.json`의 `env`에 넣으면 된다.
- 상태: `${CLAUDE_PLUGIN_DATA:-$TMPDIR}/cost-gate/<session_id>`에 마지막으로 확인한 배수를 저장한다.
- 한계: 서브에이전트 토큰(별도 기록 파일)은 세지 않는다. 확인 창에서 거절해도 해당 구간은 확인한 것으로 처리돼 다음 배수까지 다시 묻지 않는다. 도구를 쓰지 않는 응답만 이어지면 확인할 기회가 없다.
- 테스트: `bash hooks/tests/cost-gate.test.sh`
- 의존: `jq`

### audit-log

- 대상: 모든 도구 호출 직후 (PostToolUse `*`는 `"ok": true`, PostToolUseFailure `*`는 `"ok": false` + `error`)
- 기록: `~/.claude/audit.jsonl`, Codex 세션(transcript가 `rollout-*.jsonl`)이면 `~/.codex/audit.jsonl` (`GUARD_AUDIT_PATH`로 변경). 한 줄 형식:
  `{"ts", "type": "tool", "session", "cwd", "tool", "tool_use_id", "args", "ok", "error"?}`
- 가림 처리: `token`·`password`·`api_key`·`authorization` 등의 키 값, 문자열 속 `Bearer …`·`sk-…`·`ghp_…`·`AKIA…`·`XXX_KEY=…`. 500자가 넘는 문자열은 자른다.
- 기록만 하고 막지 않는다. 기록이 실패해도 세션은 계속된다.
- 한계: 파일 순환(rotation)이 없어 계속 커진다.
- 사고 분석 예시:
  ```bash
  # 실패한 호출과 경보만 시간순으로
  jq -c 'select(.ok==false or .type=="alert") | {ts,session,tool,kind,error:(.error|tostring|.[0:120])}' ~/.claude/audit.jsonl | tail -20
  # 특정 세션에서 같은 호출이 반복됐는지
  jq -r 'select(.session=="<세션ID>") | "\(.tool) \(.args|tostring|.[0:80])"' ~/.claude/audit.jsonl | sort | uniq -c | sort -rn | head
  ```
- 의존: Python 3

### threshold-guard

- 대상: 모든 도구 호출 직후 (PostToolUse·PostToolUseFailure `*`)
- 최근 60초를 기준으로 판단한다.
  - 루프: 도구 호출 수 > `GUARD_MAX_CALLS_PER_MIN` (기본 `30`)
  - 폭주: 새 토큰(`input + cache_write + output`, `cache_read` 제외) > `GUARD_MAX_TOKENS_PER_MIN` (기본 `150000`)
- 넘으면 `continue: false`로 작업을 멈추고, audit log에 `"type": "alert"` 줄을 남긴다. 같은 종류의 경보는 60초 동안 다시 울리지 않는다.
- 세션 누적 토큰은 cost-gate가 맡는다.
- 기본값 근거: 로컬 세션 기록 1,364분 측정치의 p99(분당 새 토큰 13.8만, 분당 호출 15회)보다 약간 높게 잡았다.
- 상태: `${CLAUDE_PLUGIN_DATA:-$TMPDIR}/threshold-guard/<session_id>.json` (transcript를 읽은 위치를 저장해 새로 추가된 줄만 읽는다)
- 한계: 서브에이전트 토큰(별도 기록 파일)은 세지 않는다. 현재 도구 호출이 끝난 뒤에 멈춘다.
- 테스트: `python3 -m unittest discover -s hooks/tests -p 'test_*.py'` (audit-log 포함)
- 의존: Python 3

## 라이선스

MIT (스킬 원본의 라이선스를 따름)
