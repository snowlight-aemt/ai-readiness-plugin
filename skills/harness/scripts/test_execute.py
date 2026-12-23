"""
execute.py 리팩터링 안전망 테스트.
리팩터링 전후 동작이 동일한지 검증한다.
"""

import json
import os
import subprocess
import sys
import textwrap
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import execute as ex


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_project(tmp_path):
    """phases/, CLAUDE.md, docs/ 를 갖춘 임시 프로젝트 구조."""
    phases_dir = tmp_path / "phases"
    phases_dir.mkdir()

    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text("# Rules\n- rule one\n- rule two")

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "arch.md").write_text("# Architecture\nSome content")
    (docs_dir / "guide.md").write_text("# Guide\nAnother doc")

    return tmp_path


@pytest.fixture
def phase_dir(tmp_project):
    """step 3개를 가진 phase 디렉토리."""
    d = tmp_project / "phases" / "0-mvp"
    d.mkdir()

    index = {
        "project": "TestProject",
        "phase": "mvp",
        "steps": [
            {"step": 0, "name": "setup", "status": "completed", "summary": "프로젝트 초기화 완료"},
            {"step": 1, "name": "core", "status": "completed", "summary": "핵심 로직 구현"},
            {"step": 2, "name": "ui", "status": "pending"},
        ],
    }
    (d / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False))
    (d / "step2.md").write_text("# Step 2: UI\n\nUI를 구현하세요.")

    return d


@pytest.fixture
def top_index(tmp_project):
    """phases/index.json (top-level)."""
    top = {
        "phases": [
            {"dir": "0-mvp", "status": "pending"},
            {"dir": "1-polish", "status": "pending"},
        ]
    }
    p = tmp_project / "phases" / "index.json"
    p.write_text(json.dumps(top, indent=2))
    return p


@pytest.fixture
def executor(tmp_project, phase_dir):
    """테스트용 StepExecutor 인스턴스. git 호출은 별도 mock 필요."""
    with patch.object(ex, "ROOT", tmp_project):
        inst = ex.StepExecutor("0-mvp")
    # 내부 경로를 tmp_project 기준으로 재설정
    inst._root = str(tmp_project)
    inst._phases_dir = tmp_project / "phases"
    inst._phase_dir = phase_dir
    inst._phase_dir_name = "0-mvp"
    inst._index_file = phase_dir / "index.json"
    inst._top_index_file = tmp_project / "phases" / "index.json"
    return inst


# ---------------------------------------------------------------------------
# _stamp (= 이전 now_iso)
# ---------------------------------------------------------------------------

class TestStamp:
    def test_returns_kst_timestamp(self, executor):
        result = executor._stamp()
        assert "+0900" in result

    def test_format_is_iso(self, executor):
        result = executor._stamp()
        dt = datetime.strptime(result, "%Y-%m-%dT%H:%M:%S%z")
        assert dt.tzinfo is not None

    def test_is_current_time(self, executor):
        before = datetime.now(ex.StepExecutor.TZ).replace(microsecond=0)
        result = executor._stamp()
        after = datetime.now(ex.StepExecutor.TZ).replace(microsecond=0) + timedelta(seconds=1)
        parsed = datetime.strptime(result, "%Y-%m-%dT%H:%M:%S%z")
        assert before <= parsed <= after


# ---------------------------------------------------------------------------
# _read_json / _write_json
# ---------------------------------------------------------------------------

class TestJsonHelpers:
    def test_roundtrip(self, tmp_path):
        data = {"key": "값", "nested": [1, 2, 3]}
        p = tmp_path / "test.json"
        ex.StepExecutor._write_json(p, data)
        loaded = ex.StepExecutor._read_json(p)
        assert loaded == data

    def test_save_ensures_ascii_false(self, tmp_path):
        p = tmp_path / "test.json"
        ex.StepExecutor._write_json(p, {"한글": "테스트"})
        raw = p.read_text()
        assert "한글" in raw
        assert "\\u" not in raw

    def test_save_indented(self, tmp_path):
        p = tmp_path / "test.json"
        ex.StepExecutor._write_json(p, {"a": 1})
        raw = p.read_text()
        assert "\n" in raw

    def test_load_nonexistent_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            ex.StepExecutor._read_json(tmp_path / "nope.json")


# ---------------------------------------------------------------------------
# _load_guardrails
# ---------------------------------------------------------------------------

class TestLoadGuardrails:
    def test_loads_claude_md_and_docs(self, executor, tmp_project):
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert "# Rules" in result
        assert "rule one" in result
        assert "# Architecture" in result
        assert "# Guide" in result

    def test_sections_separated_by_divider(self, executor, tmp_project):
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert "---" in result

    def test_docs_sorted_alphabetically(self, executor, tmp_project):
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        arch_pos = result.index("arch")
        guide_pos = result.index("guide")
        assert arch_pos < guide_pos

    def test_no_claude_md(self, executor, tmp_project):
        (tmp_project / "CLAUDE.md").unlink()
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert "CLAUDE.md" not in result
        assert "Architecture" in result

    def test_loads_agents_md_too(self, executor, tmp_project):
        # Codex 프로젝트는 루트 규칙 파일이 AGENTS.md다. 둘 다 있으면 둘 다 넣는다.
        (tmp_project / "AGENTS.md").write_text("# Agents rules\n- codex rule")
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert "rule one" in result and "codex rule" in result
        assert result.index("CLAUDE.md") < result.index("AGENTS.md")

    def test_agents_md_only(self, executor, tmp_project):
        (tmp_project / "CLAUDE.md").unlink()
        (tmp_project / "AGENTS.md").write_text("# Agents rules")
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert "프로젝트 규칙 (AGENTS.md)" in result

    def test_symlinked_rule_files_loaded_once(self, executor, tmp_project):
        (tmp_project / "AGENTS.md").symlink_to("CLAUDE.md")
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert result.count("rule one") == 1

    def test_identical_rule_files_loaded_once(self, executor, tmp_project):
        # SKILL 0단계는 CLAUDE.md·AGENTS.md를 같은 내용의 실제 파일로 둔다 → 한 번만 넣는다
        (tmp_project / "AGENTS.md").write_text((tmp_project / "CLAUDE.md").read_text())
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert result.count("rule one") == 1
        assert "프로젝트 규칙 (CLAUDE.md)" in result

    def test_no_docs_dir(self, executor, tmp_project):
        import shutil
        shutil.rmtree(tmp_project / "docs")
        with patch.object(ex, "ROOT", tmp_project):
            result = executor._load_guardrails()
        assert "Rules" in result
        assert "Architecture" not in result

    def test_empty_project(self, tmp_path):
        with patch.object(ex, "ROOT", tmp_path):
            # executor가 필요 없는 static-like 동작이므로 임시 인스턴스
            phases_dir = tmp_path / "phases" / "dummy"
            phases_dir.mkdir(parents=True)
            idx = {"project": "T", "phase": "t", "steps": []}
            (phases_dir / "index.json").write_text(json.dumps(idx))
            inst = ex.StepExecutor.__new__(ex.StepExecutor)
            result = inst._load_guardrails()
        assert result == ""


# ---------------------------------------------------------------------------
# _build_step_context
# ---------------------------------------------------------------------------

class TestBuildStepContext:
    def test_includes_completed_with_summary(self, phase_dir):
        index = json.loads((phase_dir / "index.json").read_text())
        result = ex.StepExecutor._build_step_context(index)
        assert "Step 0 (setup): 프로젝트 초기화 완료" in result
        assert "Step 1 (core): 핵심 로직 구현" in result

    def test_excludes_pending(self, phase_dir):
        index = json.loads((phase_dir / "index.json").read_text())
        result = ex.StepExecutor._build_step_context(index)
        assert "ui" not in result

    def test_excludes_completed_without_summary(self, phase_dir):
        index = json.loads((phase_dir / "index.json").read_text())
        del index["steps"][0]["summary"]
        result = ex.StepExecutor._build_step_context(index)
        assert "setup" not in result
        assert "core" in result

    def test_empty_when_no_completed(self):
        index = {"steps": [{"step": 0, "name": "a", "status": "pending"}]}
        result = ex.StepExecutor._build_step_context(index)
        assert result == ""

    def test_has_header(self, phase_dir):
        index = json.loads((phase_dir / "index.json").read_text())
        result = ex.StepExecutor._build_step_context(index)
        assert result.startswith("## 이전 Step 산출물")


# ---------------------------------------------------------------------------
# _build_preamble
# ---------------------------------------------------------------------------

class TestBuildPreamble:
    def test_includes_project_name(self, executor):
        result = executor._build_preamble("", "")
        assert "TestProject" in result

    def test_includes_guardrails(self, executor):
        result = executor._build_preamble("GUARD_CONTENT", "")
        assert "GUARD_CONTENT" in result

    def test_includes_step_context(self, executor):
        ctx = "## 이전 Step 산출물\n\n- Step 0: done"
        result = executor._build_preamble("", ctx)
        assert "이전 Step 산출물" in result

    def test_includes_commit_example(self, executor):
        result = executor._build_preamble("", "")
        assert "feat(mvp):" in result

    def test_includes_rules(self, executor):
        result = executor._build_preamble("", "")
        assert "작업 규칙" in result
        assert "AC" in result

    def test_no_retry_section_by_default(self, executor):
        result = executor._build_preamble("", "")
        assert "이전 시도 실패" not in result

    def test_retry_section_with_prev_error(self, executor):
        result = executor._build_preamble("", "", prev_error="타입 에러 발생")
        assert "이전 시도 실패" in result
        assert "타입 에러 발생" in result

    def test_includes_max_retries(self, executor):
        result = executor._build_preamble("", "")
        assert str(ex.StepExecutor.MAX_RETRIES) in result

    def test_includes_index_path(self, executor):
        result = executor._build_preamble("", "")
        assert "/phases/0-mvp/index.json" in result


# ---------------------------------------------------------------------------
# _update_top_index
# ---------------------------------------------------------------------------

class TestUpdateTopIndex:
    def test_completed(self, executor, top_index):
        executor._top_index_file = top_index
        executor._update_top_index("completed")
        data = json.loads(top_index.read_text())
        mvp = next(p for p in data["phases"] if p["dir"] == "0-mvp")
        assert mvp["status"] == "completed"
        assert "completed_at" in mvp

    def test_error(self, executor, top_index):
        executor._top_index_file = top_index
        executor._update_top_index("error")
        data = json.loads(top_index.read_text())
        mvp = next(p for p in data["phases"] if p["dir"] == "0-mvp")
        assert mvp["status"] == "error"
        assert "failed_at" in mvp

    def test_blocked(self, executor, top_index):
        executor._top_index_file = top_index
        executor._update_top_index("blocked")
        data = json.loads(top_index.read_text())
        mvp = next(p for p in data["phases"] if p["dir"] == "0-mvp")
        assert mvp["status"] == "blocked"
        assert "blocked_at" in mvp

    def test_other_phases_unchanged(self, executor, top_index):
        executor._top_index_file = top_index
        executor._update_top_index("completed")
        data = json.loads(top_index.read_text())
        polish = next(p for p in data["phases"] if p["dir"] == "1-polish")
        assert polish["status"] == "pending"

    def test_nonexistent_dir_is_noop(self, executor, top_index):
        executor._top_index_file = top_index
        executor._phase_dir_name = "no-such-dir"
        original = json.loads(top_index.read_text())
        executor._update_top_index("completed")
        after = json.loads(top_index.read_text())
        for p_before, p_after in zip(original["phases"], after["phases"]):
            assert p_before["status"] == p_after["status"]

    def test_no_top_index_file(self, executor, tmp_path):
        executor._top_index_file = tmp_path / "nonexistent.json"
        executor._update_top_index("completed")  # should not raise


# ---------------------------------------------------------------------------
# _checkout_branch (mocked)
# ---------------------------------------------------------------------------

class TestCheckoutBranch:
    def _mock_git(self, executor, responses):
        call_idx = {"i": 0}
        def fake_git(*args):
            idx = call_idx["i"]
            call_idx["i"] += 1
            if idx < len(responses):
                return responses[idx]
            return MagicMock(returncode=0, stdout="", stderr="")
        executor._run_git = fake_git

    def test_already_on_branch(self, executor):
        self._mock_git(executor, [
            MagicMock(returncode=0, stdout="feat-mvp\n", stderr=""),
        ])
        executor._checkout_branch()  # should return without checkout

    def test_branch_exists_checkout(self, executor):
        self._mock_git(executor, [
            MagicMock(returncode=0, stdout="main\n", stderr=""),
            MagicMock(returncode=0, stdout="", stderr=""),
            MagicMock(returncode=0, stdout="", stderr=""),
        ])
        executor._checkout_branch()

    def test_branch_not_exists_create(self, executor):
        self._mock_git(executor, [
            MagicMock(returncode=0, stdout="main\n", stderr=""),
            MagicMock(returncode=1, stdout="", stderr="not found"),
            MagicMock(returncode=0, stdout="", stderr=""),
        ])
        executor._checkout_branch()

    def test_checkout_fails_exits(self, executor):
        self._mock_git(executor, [
            MagicMock(returncode=0, stdout="main\n", stderr=""),
            MagicMock(returncode=1, stdout="", stderr=""),
            MagicMock(returncode=1, stdout="", stderr="dirty tree"),
        ])
        with pytest.raises(SystemExit) as exc_info:
            executor._checkout_branch()
        assert exc_info.value.code == 1

    def test_no_git_exits(self, executor):
        self._mock_git(executor, [
            MagicMock(returncode=1, stdout="", stderr="not a git repo"),
        ])
        with pytest.raises(SystemExit) as exc_info:
            executor._checkout_branch()
        assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# _commit_step (mocked)
# ---------------------------------------------------------------------------

class TestCommitStep:
    def test_two_phase_commit(self, executor):
        calls = []
        def fake_git(*args):
            calls.append(args)
            if args[:2] == ("diff", "--cached"):
                return MagicMock(returncode=1)
            return MagicMock(returncode=0, stdout="", stderr="")
        executor._run_git = fake_git

        executor._commit_step(2, "ui")

        commit_calls = [c for c in calls if c[0] == "commit"]
        assert len(commit_calls) == 2
        assert "feat(mvp):" in commit_calls[0][2]
        assert "chore(mvp):" in commit_calls[1][2]

    def test_no_code_changes_skips_feat_commit(self, executor):
        call_count = {"diff": 0}
        calls = []
        def fake_git(*args):
            calls.append(args)
            if args[:2] == ("diff", "--cached"):
                call_count["diff"] += 1
                if call_count["diff"] == 1:
                    return MagicMock(returncode=0)
                return MagicMock(returncode=1)
            return MagicMock(returncode=0, stdout="", stderr="")
        executor._run_git = fake_git

        executor._commit_step(2, "ui")

        commit_msgs = [c[2] for c in calls if c[0] == "commit"]
        assert len(commit_msgs) == 1
        assert "chore" in commit_msgs[0]


# ---------------------------------------------------------------------------
# _invoke_agent (mocked)
# ---------------------------------------------------------------------------

class TestInvokeClaude:
    def test_invokes_claude_with_correct_args(self, executor):
        mock_result = MagicMock(returncode=0, stdout='{"result": "ok"}', stderr="")
        step = {"step": 2, "name": "ui"}
        preamble = "PREAMBLE\n"

        with patch("subprocess.run", return_value=mock_result) as mock_run:
            output = executor._invoke_agent(step, preamble)

        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "claude"
        assert "-p" in cmd
        assert "--dangerously-skip-permissions" in cmd
        assert "--output-format" in cmd
        assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5-5"
        assert "PREAMBLE" in cmd[-1]
        assert "UI를 구현하세요" in cmd[-1]

    def test_saves_output_json(self, executor):
        mock_result = MagicMock(returncode=0, stdout='{"ok": true}', stderr="")
        step = {"step": 2, "name": "ui"}

        with patch("subprocess.run", return_value=mock_result):
            executor._invoke_agent(step, "preamble")

        output_file = executor._phase_dir / "step2-output.json"
        assert output_file.exists()
        data = json.loads(output_file.read_text())
        assert data["step"] == 2
        assert data["name"] == "ui"
        assert data["exitCode"] == 0

    def test_nonexistent_step_file_exits(self, executor):
        step = {"step": 99, "name": "nonexistent"}
        with pytest.raises(SystemExit) as exc_info:
            executor._invoke_agent(step, "preamble")
        assert exc_info.value.code == 1

    def test_invokes_codex_when_agent_is_codex(self, executor):
        mock_result = MagicMock(returncode=0, stdout='{"type":"turn.completed"}', stderr="")
        executor._agent = "codex"
        with patch("subprocess.run", return_value=mock_result) as mock_run:
            executor._invoke_agent({"step": 2, "name": "ui"}, "PREAMBLE\n")
        cmd = mock_run.call_args[0][0]
        assert cmd[:2] == ["codex", "exec"]
        assert "--dangerously-bypass-approvals-and-sandbox" in cmd
        assert "--json" in cmd
        assert cmd[cmd.index("-C") + 1] == executor._root
        assert cmd[cmd.index("-m") + 1] == "gpt-6.2-sol"
        assert cmd[cmd.index("-c") + 1] == 'model_reasoning_effort="medium"'
        assert "PREAMBLE" in cmd[-1] and "UI를 구현하세요" in cmd[-1]

    @pytest.mark.parametrize("agent", ["claude", "codex"])
    def test_stdin_is_closed(self, executor, agent):
        # codex exec는 stdin이 TTY가 아니면 추가 입력을 기다리며 멈춘다 → 항상 DEVNULL
        executor._agent = agent
        with patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="", stderr="")) as mock_run:
            executor._invoke_agent({"step": 2, "name": "ui"}, "preamble")
        assert mock_run.call_args[1]["stdin"] is subprocess.DEVNULL

    def test_timeout_is_1800(self, executor):
        mock_result = MagicMock(returncode=0, stdout="{}", stderr="")
        step = {"step": 2, "name": "ui"}

        with patch("subprocess.run", return_value=mock_result) as mock_run:
            executor._invoke_agent(step, "preamble")

        assert mock_run.call_args[1]["timeout"] == 1800


# ---------------------------------------------------------------------------
# --agent 옵션 선택
# ---------------------------------------------------------------------------

class TestAgentSelection:
    def test_default_is_claude(self, tmp_project, phase_dir):
        with patch.object(ex, "ROOT", tmp_project):
            assert ex.StepExecutor("0-mvp")._agent == "claude"

    @pytest.mark.parametrize("argv,expected", [([], "claude"), (["--agent", "claude"], "claude"),
                                               (["--agent", "codex"], "codex")])
    def test_cli_option_selects_agent(self, tmp_project, phase_dir, argv, expected):
        with patch("sys.argv", ["execute.py", "0-mvp", *argv]), \
             patch.object(ex, "ROOT", tmp_project), \
             patch.object(ex.StepExecutor, "run", autospec=True) as mock_run:
            ex.main()
        assert mock_run.call_args[0][0]._agent == expected

    def test_env_var_is_ignored(self, tmp_project, phase_dir, monkeypatch):
        """호출한 쪽(환경)이 아니라 옵션으로만 정한다."""
        monkeypatch.setenv("HARNESS_AGENT", "codex")
        with patch.object(ex, "ROOT", tmp_project):
            assert ex.StepExecutor("0-mvp")._agent == "claude"

    def test_unknown_agent_exits(self, tmp_project, phase_dir):
        with patch("sys.argv", ["execute.py", "0-mvp", "--agent", "gpt"]), \
             patch.object(ex, "ROOT", tmp_project), pytest.raises(SystemExit) as e:
            ex.main()
        assert e.value.code == 2  # argparse choices 위반


# ---------------------------------------------------------------------------
# progress_indicator (= 이전 Spinner)
# ---------------------------------------------------------------------------

class TestProgressIndicator:
    def test_context_manager(self):
        import time
        with ex.progress_indicator("test") as pi:
            time.sleep(0.15)
        assert pi.elapsed >= 0.1

    def test_elapsed_increases(self):
        import time
        with ex.progress_indicator("test") as pi:
            time.sleep(0.2)
        assert pi.elapsed > 0


# ---------------------------------------------------------------------------
# _execute_single_step 소요 시간 출력
# ---------------------------------------------------------------------------

class TestExecuteSingleStepElapsed:
    def test_prints_real_elapsed_seconds(self, executor, capsys):
        import time

        def fake_invoke(step, preamble):
            time.sleep(1.1)
            index = json.loads(executor._index_file.read_text())
            for s in index["steps"]:
                if s["step"] == step["step"]:
                    s["status"] = "completed"
                    s["summary"] = "done"
            executor._index_file.write_text(json.dumps(index))

        step = {"step": 2, "name": "ui", "status": "pending"}
        with patch.object(executor, "_invoke_agent", side_effect=fake_invoke), \
             patch.object(executor, "_commit_step"):
            assert executor._execute_single_step(step, "guardrails") is True

        out = capsys.readouterr().out
        assert "✓ Step 2: ui [1s]" in out


# ---------------------------------------------------------------------------
# 시간 초과
# ---------------------------------------------------------------------------

class TestTimeout:
    STEP = {"step": 2, "name": "ui", "status": "pending"}

    def _run(self, executor, side_effect):
        with patch("subprocess.run", side_effect=side_effect) as mock_run, \
             patch.object(executor, "_commit_step"):
            try:
                return executor._execute_single_step(self.STEP, "guardrails"), mock_run
            except SystemExit as e:
                return e.code, mock_run

    def _step(self, executor):
        return json.loads(executor._index_file.read_text())["steps"][2]

    def _set_step(self, executor, **fields):
        index = json.loads(executor._index_file.read_text())
        index["steps"][2].update(fields)
        executor._index_file.write_text(json.dumps(index))

    def test_retries_with_timeout_message_then_completes(self, executor):
        prompts = []
        def fake_run(cmd, **kwargs):
            prompts.append(cmd[-1])
            if len(prompts) == 1:
                raise subprocess.TimeoutExpired(cmd, 1800, output=b"partial")
            self._set_step(executor, status="completed", summary="done")
            return MagicMock(returncode=0, stdout="{}", stderr="")
        result, _ = self._run(executor, fake_run)
        assert result is True
        assert "1800초" in prompts[1]

    def test_records_error_after_max_retries(self, executor, top_index):
        result, mock_run = self._run(executor, subprocess.TimeoutExpired("claude", 1800))
        assert result == 1
        assert mock_run.call_count == ex.StepExecutor.MAX_RETRIES
        assert self._step(executor)["status"] == "error"
        assert "1800초" in self._step(executor)["error_message"]
        assert json.loads(top_index.read_text())["phases"][0]["status"] == "error"

    def test_saves_partial_output(self, executor):
        # text=True여도 TimeoutExpired의 출력은 bytes로 올 수 있다
        self._run(executor, subprocess.TimeoutExpired("claude", 1800, output="한글".encode(), stderr=None))
        saved = json.loads((executor._phase_dir / "step2-output.json").read_text())
        assert saved["exitCode"] is None
        assert saved["stdout"] == "한글"

    def test_completed_status_is_not_trusted_on_timeout(self, executor):
        def fake_run(cmd, **kwargs):
            self._set_step(executor, status="completed", summary="done")
            raise subprocess.TimeoutExpired(cmd, 1800)
        result, _ = self._run(executor, fake_run)
        assert result == 1
        assert self._step(executor)["status"] == "error"

    def test_blocked_status_is_kept_on_timeout(self, executor, top_index):
        def fake_run(cmd, **kwargs):
            self._set_step(executor, status="blocked", blocked_reason="키 필요")
            raise subprocess.TimeoutExpired(cmd, 1800)
        result, mock_run = self._run(executor, fake_run)
        assert result == 2
        assert mock_run.call_count == 1


# ---------------------------------------------------------------------------
# 실제 git 저장소: 시작 전 변경 확인, 위험한 파일 커밋 차단
# ---------------------------------------------------------------------------

@pytest.fixture
def git_project(executor, tmp_project):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_project, check=True, capture_output=True, text=True).stdout
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.test")
    git("config", "user.name", "t")
    git("add", "-A")
    git("commit", "-qm", "init")
    return git


class TestCheckCleanTree:
    def test_clean_tree_passes(self, executor, git_project):
        executor._check_clean_tree()

    @pytest.mark.parametrize("name", ["CLAUDE.md", "새 파일.txt"])
    def test_user_changes_exit_before_branch_change(self, executor, git_project, tmp_project, capsys, name):
        (tmp_project / name).write_text("작업 중")
        # 확인이 빠져도 실제 에이전트가 실행되지 않게 막아 둔다
        with patch.object(executor, "_execute_all_steps"), pytest.raises(SystemExit) as e:
            executor.run()
        assert e.value.code == 1
        assert name in capsys.readouterr().out
        assert git_project("branch", "--show-current").strip() == "main"
        assert (tmp_project / name).read_text() == "작업 중"

    def test_changes_under_phases_are_allowed(self, executor, git_project, phase_dir):
        # 새 step 파일을 만들었거나, 복구하려고 status를 pending으로 되돌린 경우
        (phase_dir / "step2.md").write_text("수정한 지시")
        executor._check_clean_tree()


class TestDangerousFiles:
    def test_step_commit_stops(self, executor, git_project, tmp_project, capsys):
        (tmp_project / ".env").write_text("SECRET=1")
        with pytest.raises(SystemExit) as e:
            executor._commit_step(2, "ui")
        assert e.value.code == 1
        assert ".env" in capsys.readouterr().out
        assert git_project("log", "--format=%s").strip() == "init"

    def test_push_stops(self, executor, git_project, tmp_project):
        (tmp_project / ".env").write_text("SECRET=1")
        git_project("add", "-A")
        git_project("commit", "-qm", "leak")
        executor._auto_push = True
        with patch.object(executor, "_run_git", wraps=executor._run_git) as run_git, \
             pytest.raises(SystemExit) as e:
            executor._finalize()
        assert e.value.code == 1
        assert all(c.args[0] != "push" for c in run_git.call_args_list)


# ---------------------------------------------------------------------------
# main() CLI 파싱 (mocked)
# ---------------------------------------------------------------------------

class TestProjectRoot:
    def test_root_is_current_working_directory(self, tmp_path):
        """플러그인으로 설치되면 스크립트 위치와 프로젝트가 무관하므로, 실행한 폴더를 루트로 써야 한다."""
        script = Path(ex.__file__).resolve()
        r = subprocess.run(
            [sys.executable, str(script), "no-such-phase"],
            cwd=tmp_path, capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        assert r.returncode == 1
        assert str(tmp_path / "phases" / "no-such-phase") in r.stdout


class TestMainCli:
    def test_no_args_exits(self):
        with patch("sys.argv", ["execute.py"]):
            with pytest.raises(SystemExit) as exc_info:
                ex.main()
            assert exc_info.value.code == 2  # argparse exits with 2

    def test_invalid_phase_dir_exits(self):
        with patch("sys.argv", ["execute.py", "nonexistent"]):
            with patch.object(ex, "ROOT", Path("/tmp/fake_nonexistent")):
                with pytest.raises(SystemExit) as exc_info:
                    ex.main()
                assert exc_info.value.code == 1

    def test_missing_index_exits(self, tmp_project):
        (tmp_project / "phases" / "empty").mkdir()
        with patch("sys.argv", ["execute.py", "empty"]):
            with patch.object(ex, "ROOT", tmp_project):
                with pytest.raises(SystemExit) as exc_info:
                    ex.main()
                assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# _check_blockers (= 이전 main() error/blocked 체크)
# ---------------------------------------------------------------------------

class TestCheckBlockers:
    def _make_executor_with_steps(self, tmp_project, steps):
        d = tmp_project / "phases" / "test-phase"
        d.mkdir(exist_ok=True)
        index = {"project": "T", "phase": "test", "steps": steps}
        (d / "index.json").write_text(json.dumps(index))

        with patch.object(ex, "ROOT", tmp_project):
            inst = ex.StepExecutor.__new__(ex.StepExecutor)
        inst._root = str(tmp_project)
        inst._phases_dir = tmp_project / "phases"
        inst._phase_dir = d
        inst._phase_dir_name = "test-phase"
        inst._index_file = d / "index.json"
        inst._top_index_file = tmp_project / "phases" / "index.json"
        inst._phase_name = "test"
        inst._total = len(steps)
        return inst

    def test_error_step_exits_1(self, tmp_project):
        steps = [
            {"step": 0, "name": "ok", "status": "completed"},
            {"step": 1, "name": "bad", "status": "error", "error_message": "fail"},
        ]
        inst = self._make_executor_with_steps(tmp_project, steps)
        with pytest.raises(SystemExit) as exc_info:
            inst._check_blockers()
        assert exc_info.value.code == 1

    def test_blocked_step_exits_2(self, tmp_project):
        steps = [
            {"step": 0, "name": "ok", "status": "completed"},
            {"step": 1, "name": "stuck", "status": "blocked", "blocked_reason": "API key"},
        ]
        inst = self._make_executor_with_steps(tmp_project, steps)
        with pytest.raises(SystemExit) as exc_info:
            inst._check_blockers()
        assert exc_info.value.code == 2
