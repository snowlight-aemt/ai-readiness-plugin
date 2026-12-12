# ai-readiness

저장소가 코딩 에이전트와 일할 준비가 됐는지 채점하는 Claude Code 플러그인.

| 구성 | 내용 |
|------|------|
| `skills/ai-readiness-cartography/` | 100점(7개 카테고리) 채점 + 근거 JSON + 한 장짜리 HTML 대시보드. 호출: `/ai-readiness:ai-readiness-cartography` |
| `hooks/` | `git commit` 직전에 위 스킬을 헤드리스로 실행해 `report/readiness-<날짜>.html`을 만들고 커밋에 포함 |

## 설치

```
/plugin marketplace add /Users/snowlight/workspace/sendbox/202612/ai-readiness-plugin
/plugin install ai-readiness@ai-readiness-local
```

설치 후 `/hooks`를 한 번 열거나 세션을 재시작해야 훅이 로드됩니다.
설치 없이 한 세션만 써 보려면: `claude --plugin-dir /Users/snowlight/workspace/sendbox/202612/ai-readiness-plugin`

## 훅 동작

- 대상: Bash로 실행하는 `git commit`, `git -C <dir> commit` (`git status`, `git commit-tree` 등은 제외)
- 동기 실행이라 커밋이 스킬 실행 시간(수 분)만큼 지연된다. 같은 날 여러 번 커밋하면 같은 파일을 덮어쓴다.
- 리포트 생성이 실패해도 커밋은 막지 않고 경고만 표시한다.
- 우회: `READINESS_SKIP=1 git commit ...`
- 자식 `claude -p`는 `--dangerously-skip-permissions`로 실행된다 (헤드리스라 권한 프롬프트에 답할 수 없음).
- 의존: `jq`, `claude`, `git`, Python 3.11+ (스킬)

## 라이선스

MIT (스킬 원본의 라이선스를 따름)
