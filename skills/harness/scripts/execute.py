#!/usr/bin/env python3
"""
Harness Step Executor — phase 내 step을 순차 실행하고 자가 교정한다.

Usage (프로젝트 루트에서 실행):
    python3 <harness 스킬 디렉토리>/scripts/execute.py <phase-dir> [--push] [--agent claude|codex]
    --agent codex : step을 Codex(codex exec)로 실행 (기본: claude)
"""

# [전체 흐름]  python3 execute.py <phase-dir> [--push] [--agent claude|codex]
#   main() → StepExecutor(phase_dir).run()
#     1) _print_header()       : 실행 정보 출력
#     2) _check_blockers()     : 직전에 error/blocked로 멈춘 step이 있으면 즉시 종료 (사람이 고친 뒤 재실행)
#     3) _check_clean_tree()   : 커밋하지 않은 사용자 변경이 있으면 즉시 종료 (step 커밋에 섞이지 않게)
#        _checkout_branch()    : feat-<phase> 브랜치로 이동 (없으면 생성)
#     4) _load_guardrails()    : CLAUDE.md·AGENTS.md + docs/*.md 를 읽어 모든 프롬프트 앞에 붙일 규칙 텍스트 생성
#     5) _ensure_created_at()  : phase index.json에 created_at 기록 (최초 1회)
#     6) _execute_all_steps()  : status가 pending인 step을 하나씩 꺼내 _execute_single_step() 반복
#          └ 각 step: 프롬프트 조립 → 헤드리스 에이전트(claude 또는 codex) 실행 → 에이전트가 갱신한 index.json의 status 확인
#               completed → 커밋 후 다음 step
#               blocked   → 종료 코드 2 (사용자 개입 필요)
#               그 외·시간 초과 → 에러 메시지를 다음 프롬프트에 넣어 재시도 (최대 MAX_RETRIES회), 끝내 실패하면 종료 코드 1
#     7) _finalize()           : phase 완료 시각 기록, 마무리 커밋, (--push면) 원격으로 push
#
# 상태 저장소 (모두 JSON 파일, claude와 이 스크립트가 함께 읽고 씀)
#   phases/index.json              : 전체 phase 목록과 상태 (있을 때만 갱신)
#   phases/<phase>/index.json      : 이 phase의 step 목록과 각 step의 status/summary/에러
#   phases/<phase>/step<N>.md      : step별 작업 지시서 (프롬프트 본문)
#   phases/<phase>/step<N>-output.json : claude 실행 결과(stdout/stderr/종료 코드) 기록
import argparse
import contextlib
import json
import subprocess
import sys
import threading
import time
import types
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

# 프로젝트 루트 = 실행한 폴더. 플러그인으로 설치되면 스크립트 위치(플러그인 캐시)와 프로젝트가 무관하다.
ROOT = Path.cwd()

# step을 실행할 헤드리스 에이전트 (--agent 옵션으로 선택)
#   claude : -p 비대화형 1회 실행, 권한 확인 생략, 결과를 JSON으로, 모델 Sonnet 5.5
#   codex  : exec 비대화형 1회 실행, 승인·샌드박스 생략(claude의 --dangerously-skip-permissions에 해당),
#            결과를 JSONL 이벤트로, -C로 작업 루트 지정, 모델 GPT-6.2-Sol + 추론 강도 medium
#            (codex exec에는 추론 강도 전용 플래그가 없어 -c 설정 덮어쓰기로 지정)
# 모델을 고정해 실행하는 사람의 CLI 기본 설정과 무관하게 같은 모델로 step을 돌린다.
# 프롬프트는 두 경우 모두 마지막 인자로 붙인다.
AGENT_COMMANDS = {
    "claude": lambda root: ["claude", "-p", "--dangerously-skip-permissions", "--output-format", "json",
                            "--model", "claude-sonnet-5-5"],
    "codex": lambda root: ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--json", "-C", root,
                           "-m", "gpt-6.2-sol", "-c", 'model_reasoning_effort="medium"'],
}
# 루트 규칙 파일: Claude Code는 CLAUDE.md, Codex는 AGENTS.md를 읽는다. 있는 것을 모두 가드레일에 넣는다.
RULE_FILES = ("CLAUDE.md", "AGENTS.md")
# 위험한 파일 검사(같은 플러그인의 훅). 이 스크립트의 커밋·push는 훅을 지나지 않으므로 직접 부른다.
SECRET_GUARD = Path(__file__).resolve().parents[3] / "hooks" / "secret_guard.py"


# stderr에 회전 아이콘과 경과 초를 표시하는 컨텍스트 매니저.
# 별도 데몬 스레드가 0.12초마다 같은 줄을 \r로 덮어쓰고, with 블록이 끝나면 멈춘 뒤 줄을 지운다.
@contextlib.contextmanager
def progress_indicator(label: str):
    """터미널 진행 표시기. with 문으로 사용하며 .elapsed 로 경과 시간을 읽는다."""
    frames = "◐◓◑◒"
    stop = threading.Event()
    t0 = time.monotonic()

    def _animate():
        idx = 0
        # stop.wait(0.12): 0.12초 대기. 그 사이 stop이 set되면 True가 되어 루프 종료
        while not stop.wait(0.12):
            sec = int(time.monotonic() - t0)
            sys.stderr.write(f"\r{frames[idx % len(frames)]} {label} [{sec}s]")
            sys.stderr.flush()
            idx += 1
        # 표시하던 줄을 공백으로 덮어 지운다
        sys.stderr.write("\r" + " " * (len(label) + 20) + "\r")
        sys.stderr.flush()

    th = threading.Thread(target=_animate, daemon=True)
    th.start()
    info = types.SimpleNamespace(elapsed=0.0)
    try:
        yield info
    finally:
        stop.set()
        th.join()
        info.elapsed = time.monotonic() - t0


class StepExecutor:
    """Phase 디렉토리 안의 step들을 순차 실행하는 하네스."""

    # MAX_RETRIES : step 하나당 claude 실행 최대 횟수
    # FEAT_MSG    : step 코드 변경 커밋 메시지 형식
    # CHORE_MSG   : step 산출물(output.json, index.json) 커밋 메시지 형식
    # TZ          : 타임스탬프 기준 시간대 (KST, UTC+9)
    MAX_RETRIES = 3
    TIMEOUT = 1800  # step 하나를 한 번 실행하는 제한 시간(초)
    FEAT_MSG = "feat({phase}): step {num} — {name}"
    CHORE_MSG = "chore({phase}): step {num} output"
    TZ = timezone(timedelta(hours=9))

    def __init__(self, phase_dir_name: str, *, auto_push: bool = False, agent: str = "claude"):
        self._root = str(ROOT)
        self._phases_dir = ROOT / "phases"
        self._phase_dir = self._phases_dir / phase_dir_name
        self._phase_dir_name = phase_dir_name
        self._top_index_file = self._phases_dir / "index.json"
        self._auto_push = auto_push
        # 실행 에이전트 (AGENT_COMMANDS의 키). 값 검증은 main()의 argparse choices가 한다.
        self._agent = agent

        # phase 폴더와 그 안의 index.json이 없으면 실행할 수 없으므로 종료
        if not self._phase_dir.is_dir():
            print(f"ERROR: {self._phase_dir} not found")
            sys.exit(1)

        self._index_file = self._phase_dir / "index.json"
        if not self._index_file.exists():
            print(f"ERROR: {self._index_file} not found")
            sys.exit(1)

        # index.json에서 프로젝트명·phase명·step 개수를 읽어 둔다
        idx = self._read_json(self._index_file)
        self._project = idx.get("project", "project")
        self._phase_name = idx.get("phase", phase_dir_name)
        self._total = len(idx["steps"])

    # 실행 순서 (파일 상단 [전체 흐름] 참고)
    def run(self):
        self._print_header()
        self._check_blockers()
        self._check_clean_tree()
        self._checkout_branch()
        guardrails = self._load_guardrails()
        self._ensure_created_at()
        self._execute_all_steps(guardrails)
        self._finalize()

    # --- timestamps ---

    def _stamp(self) -> str:
        return datetime.now(self.TZ).strftime("%Y-%m-%dT%H:%M:%S%z")

    # --- JSON I/O ---

    @staticmethod
    def _read_json(p: Path) -> dict:
        return json.loads(p.read_text(encoding="utf-8"))

    @staticmethod
    def _write_json(p: Path, data: dict):
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # --- git ---

    def _run_git(self, *args) -> subprocess.CompletedProcess:
        cmd = ["git"] + list(args)
        return subprocess.run(cmd, cwd=self._root, capture_output=True, text=True)

    # step 커밋은 'git add -A'를 쓰므로, 시작 전에 있던 사용자의 변경까지 섞여 들어간다. 있으면 시작하지 않는다.
    # phases/는 제외한다: 새로 만든 step 파일과, 복구하려고 status를 pending으로 되돌린 index.json은 정상이다.
    def _check_clean_tree(self):
        r = self._run_git("-c", "core.quotePath=false", "status", "--porcelain", "--", ".", ":(exclude)phases")
        if r.stdout.strip():
            print(f"\n  ERROR: 커밋하지 않은 변경이 있어 시작하지 않습니다.")
            print(r.stdout.rstrip())
            print(f"  Hint: commit하거나 stash한 후 다시 시도하세요.")
            sys.exit(1)

    def _stop_if_dangerous(self, action: str):
        """action: 'commit' | 'push'. 위험한 파일(.env* 등)이 들어가면 종료한다."""
        if not SECRET_GUARD.exists():  # 스킬 폴더만 따로 복사해 쓰는 경우
            return
        r = subprocess.run([sys.executable, str(SECRET_GUARD), "--check", action],
                           cwd=self._root, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"\n  ERROR: 위험한 파일이 있어 {action}을(를) 중단합니다.")
            print((r.stdout or r.stderr).rstrip())
            sys.exit(1)

    def _checkout_branch(self):
        # 브랜치 이름 규칙: feat-<phase 이름>
        branch = f"feat-{self._phase_name}"

        # 현재 브랜치 확인. 실패하면 git 저장소가 아니므로 종료
        r = self._run_git("rev-parse", "--abbrev-ref", "HEAD")
        if r.returncode != 0:
            print(f"  ERROR: git을 사용할 수 없거나 git repo가 아닙니다.")
            print(f"  {r.stderr.strip()}")
            sys.exit(1)

        # 이미 해당 브랜치면 그대로 진행
        if r.stdout.strip() == branch:
            return

        # 브랜치가 있으면 checkout, 없으면 checkout -b 로 새로 만든다
        r = self._run_git("rev-parse", "--verify", branch)
        r = self._run_git("checkout", branch) if r.returncode == 0 else self._run_git("checkout", "-b", branch)

        if r.returncode != 0:
            print(f"  ERROR: 브랜치 '{branch}' checkout 실패.")
            print(f"  {r.stderr.strip()}")
            print(f"  Hint: 변경사항을 stash하거나 commit한 후 다시 시도하세요.")
            sys.exit(1)

        print(f"  Branch: {branch}")

    # step 하나가 끝난 뒤 커밋을 두 번으로 나눈다.
    #   1) feat 커밋 : claude가 만든 코드 변경만 (output.json, index.json은 스테이징에서 뺌)
    #   2) chore 커밋: 남은 하우스키핑 파일(output.json, index.json 등)
    # → 코드 변경 이력과 진행 상태 기록이 섞이지 않는다.
    def _commit_step(self, step_num: int, step_name: str):
        output_rel = f"phases/{self._phase_dir_name}/step{step_num}-output.json"
        index_rel = f"phases/{self._phase_dir_name}/index.json"

        self._run_git("add", "-A")
        self._stop_if_dangerous("commit")
        self._run_git("reset", "HEAD", "--", output_rel)
        self._run_git("reset", "HEAD", "--", index_rel)

        # 스테이징된 변경이 있을 때만 커밋 (diff --cached --quiet: 변경이 있으면 종료 코드 1)
        if self._run_git("diff", "--cached", "--quiet").returncode != 0:
            msg = self.FEAT_MSG.format(phase=self._phase_name, num=step_num, name=step_name)
            r = self._run_git("commit", "-m", msg)
            if r.returncode == 0:
                print(f"  Commit: {msg}")
            else:
                print(f"  WARN: 코드 커밋 실패: {r.stderr.strip()}")

        self._run_git("add", "-A")
        if self._run_git("diff", "--cached", "--quiet").returncode != 0:
            msg = self.CHORE_MSG.format(phase=self._phase_name, num=step_num)
            r = self._run_git("commit", "-m", msg)
            if r.returncode != 0:
                print(f"  WARN: housekeeping 커밋 실패: {r.stderr.strip()}")

    # --- top-level index ---

    # phases/index.json(전체 phase 목록)에서 이 phase의 status와 시각 필드를 갱신한다.
    # 파일이 없으면 아무것도 하지 않는다.
    def _update_top_index(self, status: str):
        if not self._top_index_file.exists():
            return
        top = self._read_json(self._top_index_file)
        ts = self._stamp()
        for phase in top.get("phases", []):
            if phase.get("dir") == self._phase_dir_name:
                phase["status"] = status
                # status별 시각 필드 이름 (completed → completed_at 등). 해당 없는 status면 시각은 기록하지 않음
                ts_key = {"completed": "completed_at", "error": "failed_at", "blocked": "blocked_at"}.get(status)
                if ts_key:
                    phase[ts_key] = ts
                break
        self._write_json(self._top_index_file, top)

    # --- guardrails & context ---

    # 모든 step 프롬프트 앞에 붙일 '가드레일' 텍스트.
    # 프로젝트 루트의 CLAUDE.md·AGENTS.md와 docs/*.md(이름순)를 섹션으로 이어 붙인다.
    # 두 파일의 내용이 같으면(SKILL 0단계가 같은 내용으로 만든 경우, 또는 심링크) 앞의 것만 한 번 넣는다.
    def _load_guardrails(self) -> str:
        sections = []
        seen = set()
        for name in RULE_FILES:
            rule = ROOT / name
            if rule.exists() and (text := rule.read_text()) not in seen:
                seen.add(text)
                sections.append(f"## 프로젝트 규칙 ({name})\n\n{text}")
        docs_dir = ROOT / "docs"
        if docs_dir.is_dir():
            for doc in sorted(docs_dir.glob("*.md")):
                sections.append(f"## {doc.stem}\n\n{doc.read_text()}")
        return "\n\n---\n\n".join(sections) if sections else ""

    @staticmethod
    # 지금까지 completed된 step의 summary를 모아 '이전 Step 산출물' 섹션을 만든다.
    # → 각 step은 새 claude 세션에서 실행되므로, 앞 step의 결과를 이 요약으로 전달한다.
    def _build_step_context(index: dict) -> str:
        lines = [
            f"- Step {s['step']} ({s['name']}): {s['summary']}"
            for s in index["steps"]
            if s["status"] == "completed" and s.get("summary")
        ]
        if not lines:
            return ""
        return "## 이전 Step 산출물\n\n" + "\n".join(lines) + "\n\n"

    # step 프롬프트의 앞부분(preamble) 조립 순서:
    #   역할 소개 → 가드레일(CLAUDE.md, docs) → 이전 step 요약 → (재시도면) 직전 에러 → 작업 규칙
    # 작업 규칙 5번이 핵심: claude가 직접 index.json의 status를 completed/error/blocked로 바꾸도록 지시한다.
    # 이 스크립트는 그 결과를 읽어 다음 행동을 결정한다.
    def _build_preamble(self, guardrails: str, step_context: str,
                        prev_error: Optional[str] = None) -> str:
        commit_example = self.FEAT_MSG.format(
            phase=self._phase_name, num="N", name="<step-name>"
        )
        retry_section = ""
        if prev_error:
            retry_section = (
                f"\n## ⚠ 이전 시도 실패 — 아래 에러를 반드시 참고하여 수정하라\n\n"
                f"{prev_error}\n\n---\n\n"
            )
        return (
            f"당신은 {self._project} 프로젝트의 개발자입니다. 아래 step을 수행하세요.\n\n"
            f"{guardrails}\n\n---\n\n"
            f"{step_context}{retry_section}"
            f"## 작업 규칙\n\n"
            f"1. 이전 step에서 작성된 코드를 확인하고 일관성을 유지하라.\n"
            f"2. 이 step에 명시된 작업만 수행하라. 추가 기능이나 파일을 만들지 마라.\n"
            f"3. 기존 테스트를 깨뜨리지 마라.\n"
            f"4. AC(Acceptance Criteria) 검증을 직접 실행하라.\n"
            f"5. /phases/{self._phase_dir_name}/index.json의 해당 step status를 업데이트하라:\n"
            f"   - AC 통과 → \"completed\" + \"summary\" 필드에 이 step의 산출물을 한 줄로 요약\n"
            f"   - {self.MAX_RETRIES}회 수정 시도 후에도 실패 → \"error\" + \"error_message\" 기록\n"
            f"   - 사용자 개입이 필요한 경우 (API 키, 인증, 수동 설정 등) → \"blocked\" + \"blocked_reason\" 기록 후 즉시 중단\n"
            f"6. 모든 변경사항을 커밋하라:\n"
            f"   {commit_example}\n\n---\n\n"
        )

    # --- 에이전트 호출 ---

    # step<N>.md를 preamble 뒤에 붙여 헤드리스 에이전트를 실행한다. (명령은 AGENT_COMMANDS 참고)
    #   TIMEOUT 초과 시 그때까지의 출력을 저장하고 TimeoutExpired를 다시 던진다 (exitCode는 null)
    # 실행 결과는 step<N>-output.json에 저장한다. (성공 여부 판단은 반환값이 아니라 index.json으로 한다)
    def _invoke_agent(self, step: dict, preamble: str) -> dict:
        step_num, step_name = step["step"], step["name"]
        step_file = self._phase_dir / f"step{step_num}.md"

        if not step_file.exists():
            print(f"  ERROR: {step_file} not found")
            sys.exit(1)

        prompt = preamble + step_file.read_text()
        timeout_error = None
        try:
            result = subprocess.run(
                AGENT_COMMANDS[self._agent](self._root) + [prompt],
                # stdin=DEVNULL: codex exec는 stdin이 TTY가 아니면 추가 입력을 기다리며 멈춘다. 프롬프트는 인자로 넘긴다.
                cwd=self._root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=self.TIMEOUT,
            )
        except subprocess.TimeoutExpired as e:
            timeout_error = e
            # text=True여도 예외에 든 출력은 bytes이거나 None일 수 있다
            stdout, stderr = (o.decode("utf-8", "replace") if isinstance(o, bytes) else o or ""
                              for o in (e.stdout, e.stderr))
            result = subprocess.CompletedProcess(e.cmd, None, stdout, stderr)

        if result.returncode:
            print(f"\n  WARN: {self._agent}가 비정상 종료됨 (code {result.returncode})")
            if result.stderr:
                print(f"  stderr: {result.stderr[:500]}")

        output = {
            "step": step_num, "name": step_name,
            "exitCode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr,
        }
        out_path = self._phase_dir / f"step{step_num}-output.json"
        with open(out_path, "w") as f:
            json.dump(output, f, indent=2, ensure_ascii=False)

        if timeout_error:
            raise timeout_error
        return output

    # --- 헤더 & 검증 ---

    def _print_header(self):
        print(f"\n{'='*60}")
        print(f"  Harness Step Executor")
        print(f"  Phase: {self._phase_name} | Steps: {self._total} | Agent: {self._agent}")
        if self._auto_push:
            print(f"  Auto-push: enabled")
        print(f"{'='*60}")

    # 뒤에서부터 step을 훑어 '마지막으로 진행된 step'의 상태를 확인한다.
    #   error   → 종료 코드 1, blocked → 종료 코드 2 (사람이 원인을 해결하고 status를 pending으로 되돌려야 재실행 가능)
    #   pending → 계속 앞쪽 step을 확인
    #   그 밖의 상태(completed 등)를 만나면 검사 종료
    def _check_blockers(self):
        index = self._read_json(self._index_file)
        for s in reversed(index["steps"]):
            if s["status"] == "error":
                print(f"\n  ✗ Step {s['step']} ({s['name']}) failed.")
                print(f"  Error: {s.get('error_message', 'unknown')}")
                print(f"  Fix and reset status to 'pending' to retry.")
                sys.exit(1)
            if s["status"] == "blocked":
                print(f"\n  ⏸ Step {s['step']} ({s['name']}) blocked.")
                print(f"  Reason: {s.get('blocked_reason', 'unknown')}")
                print(f"  Resolve and reset status to 'pending' to retry.")
                sys.exit(2)
            if s["status"] != "pending":
                break

    def _ensure_created_at(self):
        index = self._read_json(self._index_file)
        if "created_at" not in index:
            index["created_at"] = self._stamp()
            self._write_json(self._index_file, index)

    # --- 실행 루프 ---

    def _execute_single_step(self, step: dict, guardrails: str) -> bool:
        """단일 step 실행 (재시도 포함). 완료되면 True, 실패/차단이면 False."""
        # done: 진행 표시용 완료 step 수
        step_num, step_name = step["step"], step["name"]
        done = sum(1 for s in self._read_json(self._index_file)["steps"] if s["status"] == "completed")
        prev_error = None

        # 시도마다 index.json을 다시 읽어 최신 상태로 프롬프트를 만든다
        for attempt in range(1, self.MAX_RETRIES + 1):
            index = self._read_json(self._index_file)
            step_context = self._build_step_context(index)
            preamble = self._build_preamble(guardrails, step_context, prev_error)

            tag = f"Step {step_num}/{self._total - 1} ({done} done): {step_name}"
            if attempt > 1:
                tag += f" [retry {attempt}/{self.MAX_RETRIES}]"

            # 에이전트 실행 (실행 중에는 진행 표시기가 돈다)
            timed_out = False
            with progress_indicator(tag) as pi:
                try:
                    self._invoke_agent(step, preamble)
                except subprocess.TimeoutExpired:
                    timed_out = True
            elapsed = int(pi.elapsed)  # elapsed는 with 종료(finally) 시점에 채워진다

            # 에이전트가 갱신했을 index.json을 다시 읽어 이번 step의 status를 확인한다
            index = self._read_json(self._index_file)
            status = next((s.get("status", "pending") for s in index["steps"] if s["step"] == step_num), "pending")
            ts = self._stamp()

            # 시간 초과: completed라고 적었어도 검증이나 커밋 도중에 끊겼을 수 있으므로 실패로 본다 (blocked는 유지)
            if timed_out and status != "blocked":
                status = "error"
                for s in index["steps"]:
                    if s["step"] == step_num:
                        s["error_message"] = f"제한 시간 {self.TIMEOUT}초를 넘겨 중단됨"

            # 결과 1) completed: 완료 시각 기록 → 커밋 → True 반환
            if status == "completed":
                for s in index["steps"]:
                    if s["step"] == step_num:
                        s["completed_at"] = ts
                self._write_json(self._index_file, index)
                self._commit_step(step_num, step_name)
                print(f"  ✓ Step {step_num}: {step_name} [{elapsed}s]")
                return True

            # 결과 2) blocked: 차단 시각 기록 → 전체 index도 blocked로 → 종료 코드 2
            if status == "blocked":
                for s in index["steps"]:
                    if s["step"] == step_num:
                        s["blocked_at"] = ts
                self._write_json(self._index_file, index)
                reason = next((s.get("blocked_reason", "") for s in index["steps"] if s["step"] == step_num), "")
                print(f"  ⏸ Step {step_num}: {step_name} blocked [{elapsed}s]")
                print(f"    Reason: {reason}")
                self._update_top_index("blocked")
                sys.exit(2)

            # 결과 3) 그 외(error, 시간 초과 또는 status 미갱신): 에러 메시지를 꺼낸다
            err_msg = next(
                (s.get("error_message", "Step did not update status") for s in index["steps"] if s["step"] == step_num),
                "Step did not update status",
            )

            # 아직 재시도 기회가 남음: status를 pending으로 되돌리고, 에러를 다음 프롬프트에 넣어 다시 시도
            if attempt < self.MAX_RETRIES:
                for s in index["steps"]:
                    if s["step"] == step_num:
                        s["status"] = "pending"
                        s.pop("error_message", None)
                self._write_json(self._index_file, index)
                prev_error = err_msg
                print(f"  ↻ Step {step_num}: retry {attempt}/{self.MAX_RETRIES} — {err_msg}")
            # 마지막 시도도 실패: status=error로 확정 → 커밋 → 전체 index도 error로 → 종료 코드 1
            else:
                for s in index["steps"]:
                    if s["step"] == step_num:
                        s["status"] = "error"
                        s["error_message"] = f"[{self.MAX_RETRIES}회 시도 후 실패] {err_msg}"
                        s["failed_at"] = ts
                self._write_json(self._index_file, index)
                self._commit_step(step_num, step_name)
                print(f"  ✗ Step {step_num}: {step_name} failed after {self.MAX_RETRIES} attempts [{elapsed}s]")
                print(f"    Error: {err_msg}")
                self._update_top_index("error")
                sys.exit(1)

        return False  # unreachable

    # pending step이 없을 때까지 반복한다.
    # 매번 index.json을 다시 읽으므로 claude가 status를 바꾼 결과가 바로 반영된다.
    def _execute_all_steps(self, guardrails: str):
        while True:
            index = self._read_json(self._index_file)
            pending = next((s for s in index["steps"] if s["status"] == "pending"), None)
            if pending is None:
                print("\n  All steps completed!")
                return

            step_num = pending["step"]
            # 처음 시작하는 step이면 started_at 기록
            for s in index["steps"]:
                if s["step"] == step_num and "started_at" not in s:
                    s["started_at"] = self._stamp()
                    self._write_json(self._index_file, index)
                    break

            self._execute_single_step(pending, guardrails)

    # phase 완료 처리: 완료 시각 기록 → 전체 index 갱신 → 남은 변경 커밋 → (--push) push
    def _finalize(self):
        index = self._read_json(self._index_file)
        index["completed_at"] = self._stamp()
        self._write_json(self._index_file, index)
        self._update_top_index("completed")

        self._run_git("add", "-A")
        self._stop_if_dangerous("commit")
        if self._run_git("diff", "--cached", "--quiet").returncode != 0:
            msg = f"chore({self._phase_name}): mark phase completed"
            r = self._run_git("commit", "-m", msg)
            if r.returncode == 0:
                print(f"  ✓ {msg}")

        if self._auto_push:
            self._stop_if_dangerous("push")
            branch = f"feat-{self._phase_name}"
            r = self._run_git("push", "-u", "origin", branch)
            if r.returncode != 0:
                print(f"\n  ERROR: git push 실패: {r.stderr.strip()}")
                sys.exit(1)
            print(f"  ✓ Pushed to origin/{branch}")

        print(f"\n{'='*60}")
        print(f"  Phase '{self._phase_name}' completed!")
        print(f"{'='*60}")


def main():
    parser = argparse.ArgumentParser(description="Harness Step Executor")
    parser.add_argument("phase_dir", help="Phase directory name (e.g. 0-mvp)")
    parser.add_argument("--push", action="store_true", help="Push branch after completion")
    parser.add_argument("--agent", choices=list(AGENT_COMMANDS), default="claude",
                        help="Headless agent that runs each step (default: claude)")
    args = parser.parse_args()

    StepExecutor(args.phase_dir, auto_push=args.push, agent=args.agent).run()


if __name__ == "__main__":
    main()
