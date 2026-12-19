#!/usr/bin/env python3
"""Threshold guard: stop the agent (Claude Code or Codex) when tool calls or token usage run away.

Runs on PostToolUse and PostToolUseFailure. Counts fresh tokens from the session transcript
(Claude: input + cache_creation + output; Codex: input - cached_input + output) and stops the agent when:
  - loop:      tool calls in the last 60s  > GUARD_MAX_CALLS_PER_MIN   (default 30)
  - burn_rate: fresh tokens in the last 60s > GUARD_MAX_TOKENS_PER_MIN (default 150000)
The session total is left to cost-gate.sh.

Each alert is also appended to the audit log (GUARD_AUDIT_PATH, default as in audit_log.py)
as a "type": "alert" line. Per-session state lives in ${CLAUDE_PLUGIN_DATA:-$TMPDIR}/threshold-guard.
"""
# [전체 흐름] 도구 호출이 끝날 때마다 1번 실행된다
#   1) main(): stdin의 훅 입력 JSON을 읽어 run()에 넘긴다.
#   2) run(): 세션별 상태 파일을 배타 잠금(flock)한 채로
#        - 이번 호출 시각을 state["calls"]에 추가
#        - ingest_transcript(): 트랜스크립트에서 "지난번 이후 새로 붙은 줄"만 읽어 토큰을 recent_tokens에 추가
#        - evaluate(): 최근 60초 윈도우로 호출 수·토큰 수를 세고, 임계값을 넘으면 alert 생성
#        - 갱신된 상태를 파일에 다시 저장
#   3) alert가 있으면 audit 로그에 "type": "alert"로 남기고
#      {"continue": false, ...}를 stdout에 출력해 Claude를 멈춘다.
#   4) 예외가 나도 항상 exit 0 (가드 자체가 세션을 깨뜨리면 안 됨).
#
# cost-gate.sh와의 역할 분담
#   cost-gate.sh       : 세션 "누적량"(cache_read 포함), 매번 트랜스크립트 전체를 다시 계산, 사용자에게 ask
#   threshold_guard.py : "분당 속도"(cache_read 제외 fresh 토큰), offset 기반 증분 읽기, 작업 중단
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime

from audit_log import default_audit_path  # 같은 hooks/ 폴더 (스크립트 폴더가 sys.path에 들어간다)

WINDOW = 60          # seconds for per-minute metrics
COOLDOWN = 60        # seconds before the same per-minute alert may fire again
SEEN_IDS_KEPT = 200  # recent message ids kept to dedupe streamed transcript lines


# 임계값을 환경변수에서 읽는다. 정수가 아니면 int()가 예외를 던지고 main()이 잡아 조용히 통과한다.
def limits_from_env():
    return {
        "calls_per_min": int(os.environ.get("GUARD_MAX_CALLS_PER_MIN", 30)),
        "tokens_per_min": int(os.environ.get("GUARD_MAX_TOKENS_PER_MIN", 150_000)),
    }


# 세션 상태의 초기 형태 (상태 파일에 JSON으로 저장됨)
#   offset        : 트랜스크립트에서 이미 읽은 바이트 위치 (다음 호출은 여기부터 읽음)
#   seen_ids      : 이미 집계한 message id (스트리밍으로 한 응답이 여러 줄 기록되는 것의 중복 제거)
#   recent_tokens : [[epoch초, fresh 토큰], ...] 최근 60초 토큰 기록
#   calls         : [epoch초, ...] 최근 60초 도구 호출 시각
#   last_alert    : {kind: 마지막 경고 epoch초} 쿨다운 판정용
def new_state():
    return {"offset": 0, "seen_ids": [], "recent_tokens": [], "calls": [], "last_alert": {}}


# ISO-8601 타임스탬프('...Z')를 epoch 초로 변환. 구버전 fromisoformat은 'Z'를 못 읽어 +00:00으로 바꾼다.
def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def ingest_transcript(path, state):
    """Read transcript lines added since the last call and add their fresh tokens."""
    if not path or not os.path.isfile(path):
        return
    # 지난번 위치(offset)부터 끝까지 바이트로 읽는다 → 매번 전체를 다시 읽지 않는 증분 처리
    with open(path, "rb") as f:
        f.seek(state["offset"])
        chunk = f.read()
    # 마지막 개행까지만 처리한다. 아직 쓰는 중인(개행 없는) 마지막 줄은 다음 호출로 미룬다.
    # 개행이 하나도 없으면 완성된 줄이 없으므로 아무것도 하지 않는다.
    end = chunk.rfind(b"\n")
    if end < 0:
        return
    # offset을 '완성된 마지막 줄의 끝'까지 전진
    state["offset"] += end + 1
    seen = state["seen_ids"]
    for raw in chunk[:end].splitlines():
        # JSON이 아닌(깨진) 줄은 건너뛴다
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        # Codex: event_msg/token_count 줄의 last_token_usage가 이번 턴 사용량이다.
        #   input_tokens가 캐시 적중분(cached_input_tokens)을 포함하므로 빼서 Claude와 같은 fresh 기준을 맞춘다.
        #   message id가 없어 중복 제거는 offset 증분 읽기에 맡긴다. info가 null인 줄은 건너뛴다.
        if e.get("type") == "event_msg":
            p = e.get("payload") or {}
            usage = (p.get("info") or {}).get("last_token_usage") if p.get("type") == "token_count" else None
            if usage:
                fresh = ((usage.get("input_tokens") or 0) - (usage.get("cached_input_tokens") or 0)
                         + (usage.get("output_tokens") or 0))
                try:
                    state["recent_tokens"].append([_epoch(e["timestamp"]), fresh])
                except (KeyError, ValueError):
                    pass
            continue
        # 모델 응답(assistant) 줄만 대상
        if e.get("type") != "assistant":
            continue
        msg = e.get("message") or {}
        # 토큰 사용량과 중복 제거 키(message.id, 없으면 requestId)를 꺼낸다
        usage, mid = msg.get("usage"), msg.get("id") or e.get("requestId")
        # usage가 없거나 이미 센 응답이면 건너뛴다
        if not usage or mid in seen:
            continue
        seen.append(mid)
        # fresh 토큰 = 입력 + 캐시 생성 + 출력
        # cache_read는 매 턴 컨텍스트 전체가 다시 잡혀 '속도' 지표를 왜곡하므로 제외한다.
        fresh = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "output_tokens"))
        # 응답 시각을 epoch로 바꿔 기록. timestamp가 없거나 형식이 이상하면 이 응답의 토큰은 버린다.
        try:
            state["recent_tokens"].append([_epoch(e["timestamp"]), fresh])
        except (KeyError, ValueError):
            pass
    # seen_ids는 최근 SEEN_IDS_KEPT개만 남겨 상태 파일이 무한히 커지지 않게 한다.
    del seen[:-SEEN_IDS_KEPT]


def evaluate(state, now, limits):
    """Return the alerts to raise now, and record them in state."""
    # 60초보다 오래된 호출·토큰 기록을 버린다 (슬라이딩 윈도우)
    cutoff = now - WINDOW
    state["calls"] = [t for t in state["calls"] if t > cutoff]
    state["recent_tokens"] = [p for p in state["recent_tokens"] if p[0] > cutoff]
    alerts = []

    # 값이 한도를 넘고, 같은 종류의 경고가 COOLDOWN(60초) 안에 나간 적이 없을 때만 경고를 만든다.
    # → 한도를 넘은 상태에서 매 호출마다 경고가 쏟아지는 것을 막는다.
    def per_minute(kind, value, limit, label):
        if value > limit and now - state["last_alert"].get(kind, 0) >= COOLDOWN:
            state["last_alert"][kind] = now
            alerts.append({"kind": kind, "value": value, "limit": limit, "message": label})

    # 검사 1) loop: 최근 60초 동안의 도구 호출 수
    calls = len(state["calls"])
    per_minute("loop", calls, limits["calls_per_min"],
               f"loop suspected: {calls} tool calls in the last 60s (limit {limits['calls_per_min']})")
    # 검사 2) burn_rate: 최근 60초 동안의 fresh 토큰 합
    tpm = sum(p[1] for p in state["recent_tokens"])
    per_minute("burn_rate", tpm, limits["tokens_per_min"],
               f"runaway suspected: {tpm:,} tokens in the last 60s (limit {limits['tokens_per_min']:,})")
    return alerts


# 경고들을 audit 로그에 'type': 'alert' 줄로 추가한다. (audit_log.py와 같은 파일, 같은 O_APPEND 방식)
def _append_alerts(path, session, alerts):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ts = datetime.now().astimezone().isoformat(timespec="milliseconds")
    data = "".join(json.dumps({"ts": ts, "type": "alert", "session": session, **a}, ensure_ascii=False) + "\n"
                   for a in alerts)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data.encode("utf-8"))
    finally:
        os.close(fd)


def run(payload):
    # [1] 경로·세션 준비
    #     상태 디렉터리: CLAUDE_PLUGIN_DATA(플러그인 영구 데이터) → 없으면 시스템 임시 폴더
    now = time.time()
    audit_path = os.path.expanduser(os.environ.get("GUARD_AUDIT_PATH") or default_audit_path(payload))
    state_dir = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or tempfile.gettempdir(), "threshold-guard")
    session = str(payload.get("session_id") or "unknown")

    os.makedirs(state_dir, exist_ok=True)
    # [2] 세션 ID에서 파일명에 쓸 수 없는 문자를 _로 바꿔 상태 파일 경로를 만든다 (경로 조작 방지)
    state_path = os.path.join(state_dir, re.sub(r"[^A-Za-z0-9_-]", "_", session) + ".json")
    # [3] 상태 파일을 잠근 채로 '읽기 → 갱신 → 덮어쓰기'를 한 번에 수행
    #     'a+' 모드: 파일이 없으면 만들고, 있으면 내용을 보존 (읽기는 seek(0) 후)
    with open(state_path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # parallel tool calls share one state file
        f.seek(0)
        # 저장된 상태를 기본값 위에 덮어써서 빠진 키를 보충한다. 파일이 깨졌으면 새 상태로 시작.
        try:
            state = {**new_state(), **json.loads(f.read() or "{}")}
        except ValueError:
            state = new_state()
        # 이번 도구 호출 1건 기록 → 트랜스크립트 증분 반영 → 임계값 평가
        state["calls"].append(now)
        ingest_transcript(payload.get("transcript_path"), state)
        alerts = evaluate(state, now, limits_from_env())
        # 파일을 비우고 새 상태를 저장 (with 블록이 끝나면 파일이 닫히며 잠금도 풀린다)
        f.seek(0)
        f.truncate()
        json.dump(state, f)

    # [4] 경고가 없으면 None → main()이 아무것도 출력하지 않음 = 그대로 계속 진행
    if not alerts:
        return None
    # [5] 경고가 있으면 audit 로그에 남기고 에이전트에 중단 지시를 반환
    #     continue: False → 에이전트가 다음 동작을 멈춤 (Codex도 PostToolUse에서는 지원)
    #     stopReason      → 중단 사유
    #     systemMessage   → 사용자 화면에 보이는 경고 메시지
    _append_alerts(audit_path, session, alerts)
    reason = "[guardrails] " + "; ".join(a["message"] for a in alerts) + f". See {audit_path}"
    return {"continue": False, "stopReason": reason, "systemMessage": reason}


# 진입점: run() 결과가 있으면 JSON으로 stdout에 출력 → Claude Code가 해석한다.
def main():
    try:
        out = run(json.loads(sys.stdin.read()))
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except Exception as exc:  # the guard itself must never break the session
        print(f"threshold_guard error: {exc}", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
