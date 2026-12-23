---
name: harness
description: Harness 프레임워크 워크플로우(부트스트랩 → 탐색 → 논의 → step 설계 → phases/ 파일 생성 → execute.py 실행). docs가 없는 새 프로젝트를 템플릿으로 시작하거나, 새 기능의 구현 계획을 step으로 나누거나, phases/{task}/index.json·step{N}.md를 만들거나, 이 스킬의 scripts/execute.py로 phase를 실행·복구할 때 사용한다.
---

이 프로젝트는 Harness 프레임워크를 사용한다. 아래 워크플로우에 따라 작업을 진행하라.

---

## 워크플로우

### 0. 부트스트랩 (docs가 없는 프로젝트)

A로 가기 전에 프로젝트 루트의 `docs/`를 확인한다. `docs/`가 없거나 `PRD.md` · `ARCHITECTURE.md` · `ADR.md` 중 하나라도 없으면 아래를 진행한다. 셋 다 있으면 4번(루트 규칙 파일)과 5번(git 준비)만 확인하고 A로 간다.

1. 이 스킬 디렉토리의 `templates/docs/`에서 **없는 파일만** `docs/`로 복사한다. 이미 있는 파일은 절대 덮어쓰지 않는다. `UI_GUIDE.md`는 선택 문서다. UI가 있는 프로젝트일 때만 사용자에게 확인한 뒤 복사하고, 없어도 부트스트랩 완료 조건에 영향이 없다.
2. `[[TODO: ...]]` 자리표시자는 임의로 채우지 않는다. `PRD.md` → `ADR.md` → `ARCHITECTURE.md` → `UI_GUIDE.md`(있는 경우만) 순서로 사용자에게 질문하고, 답을 받아 채운다. 템플릿의 `예: ...` 값은 제안으로만 제시한다. 채울 때는 `[[TODO:`와 `]]` 표시까지 지우고 답으로 바꾼다.
3. 다 채운 뒤 `grep -n "\[\[TODO" docs/*.md`를 실행해 결과가 비어 있는지 확인한다. 이유: execute.py가 `docs/*.md` 전문을 매 step 가드레일로 주입하므로, 빈칸이 그대로 규칙이 된다. 중괄호 `{...}`로 검사하지 마라. 이유: JSX(`={false}`)나 TypeScript 타입 같은 코드 예시에도 걸려 빈칸과 구별되지 않는다.
4. 프로젝트 루트에 `CLAUDE.md`와 `AGENTS.md`를 **둘 다 실제 파일로, 같은 내용으로** 둔다. 지금 쓰는 에이전트가 Claude Code든 Codex든 같다. 이유: Claude Code는 `CLAUDE.md`만, Codex는 `AGENTS.md`만 자동으로 읽으므로, 한쪽만 있으면 다른 에이전트로 이어서 작업할 때 규칙이 빠진다. 심링크는 쓰지 않는다. 이유: Windows 등 심링크를 지원하지 않는 환경에서는 경로만 적힌 텍스트 파일로 체크아웃된다.
   - 둘 다 없으면: 이 스킬 디렉토리의 `templates/AGENTS.template.md`를 루트에 `CLAUDE.md`로 복사해 채운 뒤, 다 채운 `CLAUDE.md`를 `AGENTS.md`로 복사한다.
   - 하나만 있으면: 있는 파일을 그대로 두고, 그 내용을 없는 쪽 이름으로 복사한다.
   - 둘 다 있으면: 여기서는 건드리지 않는다. 두 파일의 내용 일치는 E단계 실행 전 점검에서 맞춘다.
   - 템플릿 파일 자체의 이름을 `CLAUDE.md`·`AGENTS.md`로 바꾸지 마라. 이유: 에이전트는 하위 폴더의 `CLAUDE.md`·`AGENTS.md`도 지시문으로 자동 로드하므로, 템플릿의 예시 규칙이 실제 규칙처럼 읽힌다.
   - 기술 스택·아키텍처 규칙은 먼저 채운 `ADR.md`·`ARCHITECTURE.md`에서 가져오고, 문서에 없는 내용만 사용자에게 질문한다. `CRITICAL:` 규칙은 어기면 설계가 무너지는 것만 고른다.
   - `명령어`는 `package.json`의 scripts 등 실제 명령과 맞춘다.
   - 다 채운 뒤 `grep -n "\[\[TODO" CLAUDE.md AGENTS.md`의 결과가 비어 있는지, `cmp CLAUDE.md AGENTS.md`가 아무것도 출력하지 않는지(두 파일이 같은지) 확인한다.
   - 이유: execute.py는 루트의 `CLAUDE.md`·`AGENTS.md`를 docs와 함께 매 step 가드레일로 주입하고, step 검증 절차가 루트 규칙 파일의 CRITICAL 규칙을 확인한다. `docs/` 안에 두면 이 경로로 읽히지 않는다.
5. git 저장소를 준비한다. 프로젝트 루트에서 `git rev-parse --verify HEAD`가 실패하면(git 저장소가 아니거나 커밋이 하나도 없으면) 아래를 진행한다.
   - git 저장소가 아니면 `git init`을 한다.
   - 커밋할 파일에 비밀정보(`.env`, 키 파일 등)가 없는지 확인한 뒤 `git add -A`로 첫 커밋을 만든다. 커밋 메시지 예: `chore: 하네스 문서 초기화`
   - 이유: execute.py는 시작할 때 `git rev-parse --abbrev-ref HEAD`로 현재 브랜치를 확인하는데, 커밋이 없는 저장소에서는 이 명령이 실패해 바로 종료된다.

### A. 탐색

`/docs/` 하위 문서(PRD, ARCHITECTURE, ADR 등)를 읽고 프로젝트의 기획·아키텍처·설계 의도를 파악한다. 필요시 Explore 에이전트를 병렬로 사용한다.

### B. 논의

구현을 위해 구체화하거나 기술적으로 결정해야 할 사항이 있으면 사용자에게 제시하고 논의한다.

### C. Step 설계

사용자가 구현 계획 작성을 지시하면 여러 step으로 나뉜 초안을 작성해 피드백을 요청한다.

설계 원칙:

1. **Scope 최소화** — 하나의 step에서 하나의 레이어 또는 모듈만 다룬다. 여러 모듈을 동시에 수정해야 하면 step을 쪼갠다.
2. **자기완결성** — 각 step 파일은 독립된 Claude 세션에서 실행된다. "이전 대화에서 논의한 바와 같이" 같은 외부 참조는 금지한다. 필요한 정보는 전부 파일 안에 적는다.
3. **사전 준비 강제** — 관련 문서 경로와 이전 step에서 생성/수정된 파일 경로를 명시한다. 세션이 코드를 읽고 맥락을 파악한 뒤 작업하도록 유도한다.
4. **시그니처 수준 지시** — 함수/클래스의 인터페이스만 제시하고 내부 구현은 에이전트 재량에 맡긴다. 단, 설계 의도에서 벗어나면 안 되는 핵심 규칙(멱등성, 보안, 데이터 무결성 등)은 반드시 명시한다.
5. **AC는 실행 가능한 커맨드** — "~가 동작해야 한다" 같은 추상적 서술이 아닌 `npm run build && npm test` 같은 실제 실행 가능한 검증 커맨드를 포함한다.
6. **주의사항은 구체적으로** — "조심해라" 대신 "X를 하지 마라. 이유: Y" 형식으로 적는다.
7. **네이밍** — step name은 kebab-case slug로, 해당 step의 핵심 모듈/작업을 한두 단어로 표현한다 (예: `project-setup`, `api-layer`, `auth-flow`).

### D. 파일 생성

사용자가 승인하면 아래 파일들을 생성한다.

#### D-1. `phases/index.json` (전체 현황)

여러 task를 관리하는 top-level 인덱스. 이미 존재하면 `phases` 배열에 새 항목을 추가한다.

```json
{
  "phases": [
    {
      "dir": "0-mvp",
      "status": "pending"
    }
  ]
}
```

- `dir`: task 디렉토리명.
- `status`: `"pending"` | `"completed"` | `"error"` | `"blocked"`. execute.py가 실행 중 자동으로 업데이트한다.
- 타임스탬프(`completed_at`, `failed_at`, `blocked_at`)는 execute.py가 상태 변경 시 자동 기록한다. 생성 시 넣지 않는다.

#### D-2. `phases/{task-name}/index.json` (task 상세)

```json
{
  "project": "<프로젝트명>",
  "phase": "<task-name>",
  "steps": [
    { "step": 0, "name": "project-setup", "status": "pending" },
    { "step": 1, "name": "core-types", "status": "pending" },
    { "step": 2, "name": "api-layer", "status": "pending" }
  ]
}
```

필드 규칙:

- `project`: 프로젝트명 (CLAUDE.md 참조).
- `phase`: task 이름. 디렉토리명과 일치시킨다.
- `steps[].step`: 0부터 시작하는 순번.
- `steps[].name`: kebab-case slug.
- `steps[].status`: 초기값은 모두 `"pending"`.

상태 전이와 자동 기록 필드:

| 전이 | 기록되는 필드 | 기록 주체 |
|------|-------------|----------|
| → `completed` | `completed_at`, `summary` | Claude 세션 (summary), execute.py (timestamp) |
| → `error` | `failed_at`, `error_message` | Claude 세션 (message), execute.py (timestamp) |
| → `blocked` | `blocked_at`, `blocked_reason` | Claude 세션 (reason), execute.py (timestamp) |

`summary`는 step 완료 시 산출물을 한 줄로 요약한 것으로, execute.py가 다음 step 프롬프트에 컨텍스트로 누적 전달한다. 따라서 다음 step에 유용한 정보(생성된 파일, 핵심 결정 등)를 담아야 한다.

`created_at`은 execute.py가 최초 실행 시 task 레벨에 한 번만 기록한다. step 레벨의 `started_at`도 execute.py가 각 step 시작 시 자동 기록한다. 생성 시 넣지 않는다.

#### D-3. `phases/{task-name}/step{N}.md` (각 step마다 1개)

```markdown
# Step {N}: {이름}

## 읽어야 할 파일

먼저 아래 파일들을 읽고 프로젝트의 아키텍처와 설계 의도를 파악하라:

- `/docs/ARCHITECTURE.md`
- `/docs/ADR.md`
- {이전 step에서 생성/수정된 파일 경로}

이전 step에서 만들어진 코드를 꼼꼼히 읽고, 설계 의도를 이해한 뒤 작업하라.

## 작업

{구체적인 구현 지시. 파일 경로, 클래스/함수 시그니처, 로직 설명을 포함.
코드 스니펫은 인터페이스/시그니처 수준만 제시하고, 구현체는 에이전트에게 맡겨라.
단, 설계 의도에서 벗어나면 안 되는 핵심 규칙은 명확히 박아넣어라.}

## Acceptance Criteria

```bash
npm run build   # 컴파일 에러 없음
npm test        # 테스트 통과
```

## 검증 절차

1. 위 AC 커맨드를 실행한다.
2. 아키텍처 체크리스트를 확인한다:
   - ARCHITECTURE.md 디렉토리 구조를 따르는가?
   - ADR 기술 스택을 벗어나지 않았는가?
   - 루트 규칙 파일(CLAUDE.md/AGENTS.md)의 CRITICAL 규칙을 위반하지 않았는가?
3. 결과에 따라 `phases/{task-name}/index.json`의 해당 step을 업데이트한다:
   - 성공 → `"status": "completed"`, `"summary": "산출물 한 줄 요약"`
   - 수정 3회 시도 후에도 실패 → `"status": "error"`, `"error_message": "구체적 에러 내용"`
   - 사용자 개입 필요 (API 키, 외부 인증, 수동 설정 등) → `"status": "blocked"`, `"blocked_reason": "구체적 사유"` 후 즉시 중단

## 금지사항

- {이 step에서 하지 말아야 할 것. "X를 하지 마라. 이유: Y" 형식}
- 기존 테스트를 깨뜨리지 마라
```

### E. 실행

#### 실행 전 점검 — step과 docs가 맞는지 확인

execute.py를 실행하기 직전에, 최종 `phases/{task-name}/step{N}.md`와 `docs/*.md`의 내용이 서로 맞는지 확인한다. 특히 C·D 이후에 step 범위를 바꿨다면 반드시 한다. 이유: docs는 매 step에 가드레일로 주입되므로, step과 docs가 다르면 세션이 둘 중 하나를 임의로 따르거나 step끼리 결과가 충돌한다.

1. **기능 범위** — PRD의 핵심 기능·MVP 제외 사항과 step의 작업 범위가 같은가? step에서 뺀 기능이 PRD 핵심 기능에 남아 있거나, PRD 제외 사항을 step이 만들고 있지 않은가?
2. **구조·규칙** — step에 나오는 파일 경로, 함수 시그니처, 계산·데이터 규칙이 ARCHITECTURE와 같은가?
3. **기술 스택** — step이 설치하거나 사용하는 라이브러리·도구가 ADR에 있는 것인가?
4. **UI** (UI_GUIDE가 있을 때) — step의 색상, 문구, 버튼 라벨, 컴포넌트 지시가 UI_GUIDE와 같은가?
5. **남은 표현** — 범위를 바꿨다면 뺀 기능의 키워드(함수명, 필드명, 버튼 라벨 등)로 `grep -rn "<키워드>" docs phases/{task-name}`를 실행해, 의도하지 않은 곳에 남아 있지 않은지 확인한다.
6. **루트 규칙 파일** — `cmp CLAUDE.md AGENTS.md`로 두 파일이 같은지 확인한다. 다르면 (또는 `AGENTS.md`가 없으면) `CLAUDE.md`를 기준으로 `cp CLAUDE.md AGENTS.md`로 덮어쓴다. 이 항목은 사용자에게 묻지 않고 맞춘 뒤, 덮어썼다면 보고에 포함한다. `CLAUDE.md`가 없고 `AGENTS.md`만 있으면 0단계 4번대로 `AGENTS.md`를 `CLAUDE.md`로 복사한다. 이유: 두 파일은 같은 규칙의 두 이름이다. 각 에이전트는 자기 파일만 읽으므로, 내용이 다르면 실행 에이전트(`--agent`)에 따라 다른 규칙으로 step이 돌아간다.

어긋난 곳을 찾으면 docs와 step 중 어느 쪽이 최종 결정인지 사용자에게 확인한 뒤 다른 쪽을 맞춘다. 무엇을 고쳤는지 보고하고 나서 실행한다.

#### 실행

반드시 **프로젝트 루트**(`phases/`가 있는 폴더)에서 실행한다. execute.py는 실행한 폴더를 프로젝트 루트로 쓴다. `{skill-dir}`은 이 스킬의 디렉토리다(Claude Code는 스킬을 불러올 때 표시되는 "Base directory for this skill" 경로, Codex는 이 SKILL.md 파일이 있는 폴더).

```bash
python3 {skill-dir}/scripts/execute.py {task-name}                 # 순차 실행 (claude)
python3 {skill-dir}/scripts/execute.py {task-name} --push          # 실행 후 push
python3 {skill-dir}/scripts/execute.py {task-name} --agent codex   # step을 codex로 실행
```

step을 실행할 에이전트는 `--agent` 옵션으로 고른다: `claude`(기본, `claude -p`, 모델 Sonnet 5.5) 또는 `codex`(`codex exec`, 모델 GPT-6.2-Sol·추론 강도 medium). 모델은 execute.py에 고정돼 있어 실행하는 사람의 CLI 기본 설정과 무관하다. 지금 이 스킬을 쓰는 쪽이 Claude Code인지 Codex인지와 무관하다. 사용자가 에이전트를 지정했으면 그 값을 넘기고, 지정하지 않았으면 옵션을 생략한다(claude). 두 경우 모두 승인·권한 확인 없이 실행되므로(헤드리스라 답할 수 없음) 신뢰하는 프로젝트에서만 쓴다.

execute.py가 자동으로 처리하는 것:

- 시작 전 확인 — `phases/` 밖에 커밋하지 않은 변경이 있으면 시작하지 않는다. 이유: step 커밋이 `git add -A`를 써서 사용자의 변경까지 섞인다. 사용자에게 알리고, 임의로 커밋하거나 stash하지 않는다.
- 위험한 파일 차단 — `.env*`, 개인 키 등이 커밋·push에 들어가면 중단한다(플러그인의 secret-guard와 같은 검사)
- `feat-{task-name}` 브랜치 생성/checkout
- 가드레일 주입 — CLAUDE.md·AGENTS.md + docs/*.md 내용을 매 step 프롬프트에 포함
- 컨텍스트 누적 — 완료된 step의 summary를 다음 step 프롬프트에 전달
- 자가 교정 — 실패 시 최대 3회 재시도하며, 이전 에러 메시지를 프롬프트에 피드백. 한 번에 30분을 넘기면 실패로 보고 재시도한다
- 2단계 커밋 — 코드 변경(`feat`)과 메타데이터(`chore`)를 분리 커밋
- 타임스탬프 — started_at, completed_at, failed_at, blocked_at 자동 기록

에러 복구:

- **error 발생 시**: `phases/{task-name}/index.json`에서 해당 step의 `status`를 `"pending"`으로 바꾸고 `error_message`를 삭제한 뒤 재실행한다.
- **blocked 발생 시**: `blocked_reason`에 적힌 사유를 해결한 뒤, `status`를 `"pending"`으로 바꾸고 `blocked_reason`을 삭제한 뒤 재실행한다.
