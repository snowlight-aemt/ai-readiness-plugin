#!/usr/bin/env python3
"""Audit log: append one JSON line per tool call (Claude Code and Codex).

Runs on PostToolUse (ok: true) and PostToolUseFailure (ok: false; Claude Code only, Codex has no failure event).
Log path: GUARD_AUDIT_PATH (default ~/.codex/audit.jsonl on Codex, ~/.claude/audit.jsonl otherwise).
Only records; it never blocks. Thresholds live in threshold_guard.py.
"""
# [전체 흐름] 도구 호출이 끝날 때마다 1번 실행된다 (기록만 하고 절대 막지 않음)
#   1) 에이전트가 PostToolUse(/ Claude Code는 PostToolUseFailure도) 이벤트의 훅 입력 JSON을 stdin으로 넘긴다.
#   2) main() → run(payload)
#        _ok()     : 이번 호출의 성공/실패 판정
#        redact()  : 도구 인자·에러에서 비밀값을 가리고 긴 문자열을 자른다
#        레코드 1개(dict) 생성
#   3) 레코드를 JSON 한 줄로 만들어 audit.jsonl 끝에 O_APPEND로 추가한다.
#   4) 어떤 예외가 나도 exit 0 → 세션 진행에 영향 없음.
#   ※ 같은 파일에 threshold_guard.py가 "type": "alert" 줄을 추가한다. 이 스크립트는 "type": "tool" 줄.
import json
import os
import re
import sys
from datetime import datetime

MAX_STR = 500  # longest string kept in the log

# ─── 비밀값 마스킹 규칙 (2단계) ───
# SECRET_KEY  : dict의 "키 이름"이 password/token/api_key 등과 비슷하면 그 값 전체를 [REDACTED]로 바꾼다.
# SECRET_VALUE: 문자열 "값" 안에 섞인 비밀 패턴을 찾아 그 부분만 치환한다. (예: Bash 명령 문자열 속 토큰)
SECRET_KEY = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|authorization|cookie|credential|private[_-]?key)", re.I)
SECRET_VALUE = [  # (pattern, replacement)
    # Authorization 헤더 형태: 'Bearer xxxx' / 'Basic xxxx' → 스킴 이름만 남기고 값을 가림
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    # 환경변수 대입 형태: API_KEY=..., GITHUB_TOKEN=... → 변수명만 남기고 값을 가림
    (re.compile(r"(?i)\b([A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD))=\S+"), r"\1=[REDACTED]"),
    # OpenAI/Anthropic 스타일 API 키 (sk-...)
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    # GitHub 토큰 (ghp_, gho_, ghu_, ghs_, ghr_)
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{8,}"), "[REDACTED]"),
    # AWS Access Key ID (AKIA + 대문자/숫자 16자)
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
]


# 문자열 하나에 SECRET_VALUE 패턴을 순서대로 적용하고,
# MAX_STR보다 길면 잘라낸 뒤 원래 길이를 꼬리표로 붙인다.
def _redact_str(s):
    for pat, repl in SECRET_VALUE:
        s = pat.sub(repl, s)
    if len(s) > MAX_STR:
        s = s[:MAX_STR] + f"…[truncated, {len(s)} chars]"
    return s


# tool_input처럼 구조를 모르는 값을 재귀로 순회하며 마스킹한다.
#   dict : 키 이름이 SECRET_KEY에 걸리면 값 통째로 [REDACTED], 아니면 값으로 재귀
#   list : 원소마다 재귀
#   str  : _redact_str 적용
#   그 외(숫자, bool, None): 그대로 반환
def redact(obj):
    if isinstance(obj, dict):
        return {k: "[REDACTED]" if SECRET_KEY.search(str(k)) else redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return _redact_str(obj)
    return obj


# 기본 로그 경로. Codex의 세션 기록은 rollout-*.jsonl이라 이 이름으로 에이전트를 가린다.
# threshold_guard.py도 이 함수를 써서 경보를 같은 파일에 남긴다.
def default_audit_path(payload):
    name = os.path.basename(str(payload.get("transcript_path") or ""))
    return "~/.codex/audit.jsonl" if name.startswith("rollout-") else "~/.claude/audit.jsonl"


# 도구 호출 성공 여부 판정
#   - PostToolUseFailure 이벤트면 무조건 실패
#   - PostToolUse라도 tool_response에 is_error=True 또는 success=False가 있으면 실패로 본다
def _ok(event, response):
    if event == "PostToolUseFailure":
        return False
    if isinstance(response, dict) and (response.get("is_error") or response.get("success") is False):
        return False
    return True


# 훅 입력 1건을 감사 로그 1줄로 바꿔 기록한다.
def run(payload):
    # [1] 로그 경로: GUARD_AUDIT_PATH 환경변수 → 없으면 에이전트별 기본 경로(~/.codex 또는 ~/.claude)
    path = os.path.expanduser(os.environ.get("GUARD_AUDIT_PATH") or default_audit_path(payload))
    # [2] 성공/실패 판정
    ok = _ok(payload.get("hook_event_name"), payload.get("tool_response"))
    # [3] 레코드 구성: 시각(로컬 타임존, ms 단위) · 세션 · 작업 폴더 · 도구명 · 호출 ID · 마스킹된 인자 · 성공 여부
    record = {"ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
              "type": "tool", "session": payload.get("session_id"), "cwd": payload.get("cwd"),
              "tool": payload.get("tool_name"), "tool_use_id": payload.get("tool_use_id"),
              "args": redact(payload.get("tool_input")), "ok": ok}
    # [4] 실패한 호출이면 에러 내용(없으면 tool_response)을 마스킹해서 함께 남긴다
    if not ok:
        record["error"] = redact(payload.get("error") or payload.get("tool_response"))

    # [5] 파일에 한 줄 추가
    #     default=str : datetime 등 JSON으로 직렬화할 수 없는 객체는 문자열로 변환
    #     권한 0o600  : 본인만 읽기/쓰기 (로그에 명령어 등 민감한 내용이 남을 수 있으므로)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))  # one O_APPEND write: parallel hooks don't interleave
    finally:
        os.close(fd)


# 진입점: stdin 전체를 JSON으로 읽어 run()에 넘긴다.
# JSON 파싱 실패를 포함한 모든 예외는 stderr에만 남기고 항상 exit 0.
def main():
    try:
        run(json.loads(sys.stdin.read()))
    except Exception as exc:  # logging must never break the session
        print(f"audit_log error: {exc}", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
