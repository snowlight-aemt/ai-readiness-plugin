#!/usr/bin/env python3
"""Secret Guard — 위험한 파일(.env*, 개인 키 등)의 접근·커밋·push를 막는다 (Claude Code·Codex 공용).

훅:   PreToolUse 입력 JSON을 stdin으로 받아, 막을 때만 deny JSON을 출력한다.
CLI:  secret_guard.py --check commit|push   (실행한 폴더의 git 저장소를 검사. 위험한 파일이 있으면 목록을 출력하고 종료 코드 1)
      execute.py의 커밋·push는 도구 호출이 아니라 훅을 지나지 않으므로 이 CLI로 같은 검사를 한다.

파일 "이름"만 본다. 다른 이름의 파일에 복사된 키 값은 찾지 못한다.
"""
import fnmatch
import json
import os
import re
import subprocess
import sys

DANGEROUS = (".env*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
             "credentials.json", ".netrc", ".pgpass")
SAFE_SUFFIXES = (".example", ".sample", ".template", ".dist")

# 셸 명령을 경로 후보로 나누는 글자들. 따옴표 안(python -c "open('.env')")까지 보려고 shlex 대신 단순하게 자른다.
TOKEN_SPLIT = re.compile(r"[\s'\"`=<>;|&(){}\[\],:@$]+")
# 이름이 나와도 내용을 읽지 않는 부분: 위험한 파일을 git에서 빼거나 확인만 하는 명령, 검색에서 제외하는 옵션
HARMLESS = re.compile(r"\bgit\s+(rm\s+(-r\s+)?--cached|restore\s+--staged|check-ignore)\s[^;&|<>`$\n]*|--exclude=[^\s;&|<>`$()]+")

# 따옴표 친 heredoc의 본문은 cat/tee가 파일에 쓰는 데이터일 뿐이다(Write의 content와 같다).
# 명령 전체가 아래 형태로만 이뤄졌을 때만 뺀다. 모르는 것이 하나라도 있으면 본문까지 검사한다.
WORD = r'(?:"[\w./~$*+%@:=-]+"|[\w./~$*+%@:=-]+)'
INERT = re.compile(rf"(?!(?i:\w*path)=)[A-Za-z_]\w*={WORD}|(?:mkdir|cd|ls|wc|chmod)(?:[ \t]+{WORD})*")
REDIR = rf"[ \t]*>>?[ \t]*{WORD}"
DATA_HEREDOC = re.compile(
    rf"(?:cat(?:{REDIR})?|tee(?:[ \t]+{WORD})+)[ \t]*<<[ \t]*(['\"])(\w+)\1(?:{REDIR})?")


def is_dangerous(path):
    name = os.path.basename(path.rstrip("/")).lower()
    if name.endswith(SAFE_SUFFIXES):
        return False
    return path.endswith(".aws/credentials") or any(fnmatch.fnmatch(name, p) for p in DANGEROUS)


def strip_data_heredocs(command):
    """데이터로만 쓰이는 heredoc 본문을 뺀 명령. 확신할 수 없으면 원본을 그대로 돌려준다."""
    kept, lines = [], iter(command.split("\n"))
    for line in lines:
        kept.append(line)
        *before, last = [p.strip(" \t") for p in line.split("&&")]
        heredoc = DATA_HEREDOC.fullmatch(last)
        if not all(INERT.fullmatch(p) for p in before) or not (
                heredoc or INERT.fullmatch(last) or not line.strip(" \t")):
            return command
        if heredoc and heredoc[2] not in lines:  # 종료 줄까지 건너뛴다. 없으면 원본을 검사한다
            return command
    return "\n".join(kept)


def mentioned_files(command, cwd):
    """셸 명령에 나온 위험한 파일."""
    found = [t for t in TOKEN_SPLIT.split(HARMLESS.sub(" ", command)) if is_dangerous(t)]
    # event.key 같은 코드와 구별하려고 *.key는 실제로 있는 파일만 본다.
    return [t for t in found if not t.lower().endswith(".key") or os.path.exists(os.path.join(cwd, t))]


def git_files(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=20)
    return set(re.split(r"[\0\n]", r.stdout)) - {""} if r.returncode == 0 else set()


def commit_files(cwd, tracked=False, untracked=False):
    """커밋될 위험한 파일. 추적에서 빼는(삭제) 변경은 막지 않는다."""
    top = next(iter(git_files(cwd, "rev-parse", "--show-toplevel")), None)
    if not top:
        return []
    files = git_files(top, "diff", "--cached", "--name-only", "--diff-filter=d", "-z")
    if tracked or untracked:
        files |= git_files(top, "diff", "--name-only", "--diff-filter=d", "-z")
    if untracked:
        files |= git_files(top, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(f for f in files if is_dangerous(f))


def push_files(cwd):
    """아직 원격에 없는 커밋에 든 위험한 파일. 나중 커밋에서 지웠어도 이력에 남으므로 찾는다."""
    return sorted(f for f in git_files(cwd, "log", "HEAD", "--branches", "--not", "--remotes", "--diff-filter=d",
                                       "--name-only", "--format=", "-z") if is_dangerous(f))


def git_calls(command, cwd):
    """명령에 든 git 호출을 (실행 폴더, 하위 명령, 인자)로 차례로 돌려준다."""
    for segment in re.split(r"[;&|\n]+", command):
        words = [w for w in re.split(r"[\s'\"()]+", segment) if w]
        if words[:1] == ["cd"] and len(words) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(words[1]))
        git = next((i for i, w in enumerate(words) if os.path.basename(w) == "git"), None)
        if git is None:
            continue
        where, rest = cwd, words[git + 1:]
        while rest and rest[0].startswith("-"):
            if rest[0] in ("-C", "-c") and len(rest) > 1:
                if rest[0] == "-C":
                    where = os.path.join(where, os.path.expanduser(rest[1]))
                rest = rest[1:]
            rest = rest[1:]
        if rest and os.path.isdir(where):
            yield where, rest[0], rest[1:]


def check_shell(command, cwd):
    command = strip_data_heredocs(command)
    files = mentioned_files(command, cwd)
    if files:
        return "접근", files
    added = False
    for where, sub, args in git_calls(command, cwd):
        if sub in ("add", "stage"):
            added = True  # 훅은 명령 전체가 실행되기 전에 돌므로, 곧 스테이징될 파일까지 본다
        elif sub == "commit":
            commit_all = any(a == "--all" or re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", a) for a in args)
            files = commit_files(where, tracked=commit_all, untracked=added)
            if files:
                return "커밋", files
        elif sub == "push":
            files = push_files(where)
            if files:
                return "push", files
    return None


def check(payload):
    """막아야 하면 (동작, 파일 목록), 아니면 None."""
    tool, args = payload.get("tool_name"), payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    command = args.get("command") or ""
    if tool == "apply_patch":
        paths = re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.*)$", command, re.M)
    elif command:
        return check_shell(command, cwd)
    else:
        paths = [args.get(k) or "" for k in ("file_path", "notebook_path", "path", "glob")]
    files = [p for p in paths if is_dangerous(p)]
    return ("접근", files) if files else None


def main():
    if sys.argv[1:2] == ["--check"]:
        files = commit_files(os.getcwd()) if sys.argv[2] == "commit" else push_files(os.getcwd())
        print("\n".join(files))
        sys.exit(1 if files else 0)
    try:
        blocked = check(json.loads(sys.stdin.read()))
    except Exception as exc:  # 훅 자체의 오류로 세션을 멈추지 않는다
        print(f"secret_guard error: {exc}", file=sys.stderr)
        sys.exit(0)
    if blocked:
        action, files = blocked
        reason = (f"[secret-guard] 위험한 파일이 있어 {action}을(를) 막았습니다: {', '.join(files)}. "
                  "다른 방법으로 우회하지 말고, 필요하면 사용자에게 직접 해 달라고 요청하세요.")
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": reason}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
