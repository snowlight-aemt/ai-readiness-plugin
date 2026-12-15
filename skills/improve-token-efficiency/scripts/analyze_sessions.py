#!/usr/bin/env python3
"""Claude Code 세션 기록(JSONL)에서 토큰을 세고 API 정가로 환산한다.

  python3 -I analyze_sessions.py --repo . --out-dir ./token-report

결과: <out-dir>/token-analysis.json (권한 0600). 대화 내용과 파일 경로는 결과에 넣지 않는다.
가격은 references/pricing.json 하나에서만 읽는다. 가격을 모르는 응답은 금액을 만들지 않고 토큰만 센다.
"""
# [전체 흐름]  main()
#   1) load_pricing()        : references/pricing.json을 읽고 값 형식을 검증
#   2) 세션 기록 폴더 결정    : --sessions-dir 그대로 쓰거나,
#                              find_sessions_dir()로 ~/.claude/projects/<인코딩된 경로>를 찾는다
#   3) owner_finder()        : 기록 줄의 cwd가 '이 프로젝트'인지 판별하는 함수 생성 (--repo 기준)
#   4) session_files()       : 세션 JSONL + 하위 에이전트 JSONL 목록 (하위 에이전트는 부모 세션 id로 묶음)
#   5) analyze()
#        read_sessions()     : 줄 단위로 읽어 응답(토큰)·도구 사용 기록 수집, 중복 응답 제거, 다른 프로젝트 줄 분리
#        summarize()         : 응답 묶음별 토큰 합계, 캐시 적중률, price_response()로 금액 환산
#        score_session()     : 세션별 4개 지표 점수 + 등급
#        → 총계 / 모델별 / 세션별 결과 dict
#   6) <out-dir>/token-analysis.json 저장 (폴더 0700, 파일 0600, .gitignore로 git 제외)
#   7) 요약과 경고(다른 프로젝트 제외분, 가격 모르는 모델, 오래된 가격표)를 출력
#   ※ 이 JSON을 build_dashboard.py가 읽어 HTML로 만든다.
import argparse
import datetime
import functools
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path, PurePath

# PRICING_FILE  : 가격표 위치 (스킬 폴더의 references/pricing.json)
# STALE_DAYS    : 가격표 확인일이 이보다 오래되면 경고
# KINDS         : 토큰 종류 5가지. 가격표·집계·금액 계산이 모두 이 순서와 이름을 쓴다
PRICING_FILE = Path(__file__).resolve().parent.parent / "references" / "pricing.json"
STALE_DAYS = 90
KINDS = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")
MAX_DIR_NAME = 200  # 더 긴 이름은 Claude Code가 200자에서 자르고 해시를 붙인다


# ---------- 가격 ----------

# 가격표 검증: checked_on이 날짜 형식인지, 모델별(그리고 long_prompt 구간별) 단가가 숫자 또는 null인지 확인.
# 잘못되면 ValueError → main()이 잡아서 종료한다.
def load_pricing(path=PRICING_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    datetime.date.fromisoformat(data["checked_on"])
    for model, rates in data["models"].items():
        for table in filter(None, (rates, (rates or {}).get("long_prompt"))):
            for kind in KINDS:
                value = table.get(kind)
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
                    raise ValueError(f"{model}.{kind}: 숫자나 null이어야 한다")
    return data


def price_age_days(pricing, today):
    return (today - datetime.date.fromisoformat(pricing["checked_on"])).days


# 모델 이름 끝의 날짜 접미사(-20250101 등)를 떼어 가격표 키와 맞춘다
def base_model(model):
    return re.sub(r"-\d{8}$", "", model)


def price_response(resp, pricing):
    """종류별 금액 dict. 가격을 모르면 None(추정하지 않는다)."""
    # 가격표에 없는 모델이면 금액을 추정하지 않고 None
    rates = pricing["models"].get(base_model(resp["model"]))
    if not rates:
        return None
    tokens = resp["tokens"]
    # 프롬프트 토큰(출력 제외 합)이 long_prompt.over_tokens를 넘으면 긴 프롬프트 단가로 덮어쓴다
    long_prompt = rates.get("long_prompt")
    if long_prompt and prompt_tokens(tokens) > long_prompt["over_tokens"]:
        rates = {**rates, **long_prompt}
    # 필요한 단가 중 하나라도 null이면 금액을 만들지 않는다
    if any(rates.get(kind) is None for kind in KINDS):
        return None
    # 배율: fast 모드 요금 배율(가격표에 없으면 금액 포기) × 미국 리전 추론 배율
    multiplier = 1
    if resp["fast"]:
        if not rates.get("fast_multiplier"):
            return None
        multiplier *= rates["fast_multiplier"]
    if resp["geo_us"]:
        multiplier *= pricing["modifiers"]["inference_geo_us"]
    # 종류별 금액 = 토큰 수 × 백만 토큰당 단가 × 배율 / 1e6
    # premium_1h  = 1시간 캐시 쓰기 토큰이 5분 캐시 대비 더 낸 금액 (대시보드 조언 카드에서 사용)
    cost = {kind: tokens[kind] * rates[kind] * multiplier / 1e6 for kind in KINDS}
    cost["premium_1h"] = tokens["cache_write_1h"] * (rates["cache_write_1h"] - rates["cache_write_5m"]) * multiplier / 1e6
    return cost


# ---------- 기록 폴더 찾기 ----------

def encode_path(path):
    """Claude Code 규칙: 영숫자(ASCII)가 아닌 글자를 모두 '-'로 바꾼다."""
    return re.sub(r"[^a-zA-Z0-9]", "-", path)


# 같은 프로젝트를 가리킬 수 있는 기록 폴더 이름 후보들.
# (실제 경로, 입력 경로) × (NFC, NFD 유니코드 정규화) 조합을 인코딩해 중복 없이 모은다.
# → macOS 한글 경로(NFD)나 심볼릭 링크 때문에 폴더를 못 찾는 문제를 피한다.
def candidate_dir_names(repo):
    """실제 경로(NFC)를 먼저, 심볼릭 링크 경로와 정규화가 다른 이름을 그다음에 본다."""
    raw = os.path.abspath(os.path.expanduser(repo))
    names = []
    for path in (os.path.realpath(raw), raw):
        for form in ("NFC", "NFD"):
            name = encode_path(unicodedata.normalize(form, path))
            if name not in names:
                names.append(name)
    return names


def find_sessions_dir(repo, projects_root):
    # 짧은 이름은 폴더가 그대로 있는지 확인
    for name in candidate_dir_names(repo):
        if len(name) <= MAX_DIR_NAME:
            if (projects_root / name).is_dir():
                return projects_root / name
            continue
        # 200자를 넘는 이름: Claude Code가 '앞 200자-해시' 형태로 저장하므로 접두어로 찾는다.
        # 후보가 하나면 그것을, 여러 개면 사용자가 --sessions-dir로 고르도록 종료한다.
        hits = sorted(p for p in projects_root.glob(name[:MAX_DIR_NAME] + "-*") if p.is_dir())
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise SystemExit("[error] 경로가 길어 기록 폴더 후보가 여럿이다. --sessions-dir로 골라 달라:\n"
                             + "\n".join(f"  {p}" for p in hits))
    return None


def owner_finder(repo):
    # 같은 기록 폴더에 다른 프로젝트 기록이 섞일 수 있어서(경로 인코딩이 같아지는 경우),
    # 기록 줄의 cwd를 보고 'ours' / 'other' / None 으로 분류하는 함수를 만들어 돌려준다.
    """cwd → 'ours'(이 프로젝트와 그 아래) · 'other'(기록 폴더 이름만 같은 다른 프로젝트) · None(모름)."""
    raw = os.path.abspath(os.path.expanduser(repo))
    roots = {unicodedata.normalize("NFC", p) for p in (raw, os.path.realpath(raw))}
    names = set(candidate_dir_names(repo))

    # path가 이 프로젝트 루트 자체인지 (문자열 비교 → 실패하면 파일 시스템 기준 samefile 비교)
    def is_repo(path):
        if path in roots:
            return True
        try:
            return os.path.samefile(path, raw)  # 심볼릭 링크, 대소문자만 다른 경로
        except OSError:
            return False

    # cwd와 그 상위 폴더들을 차례로 올라가며 판정 (결과는 캐시)
    #   이 프로젝트 루트를 만나면 'ours' (하위 폴더에서 실행한 기록도 포함)
    #   인코딩 이름만 같은 다른 경로를 만나면 'other'
    @functools.lru_cache(maxsize=None)
    def owner(cwd):
        for path in (cwd, *map(str, PurePath(cwd).parents)):
            path = unicodedata.normalize("NFC", path)
            if is_repo(path):
                return "ours"
            if encode_path(path) in names:
                return "other"
        return None

    # cwd가 절대 경로 문자열일 때만 판정하고, 아니면 None(모름)
    return lambda cwd: owner(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None


def session_files(sessions_dir):
    """(세션 id, 파일). 하위 에이전트 기록은 부모 세션에 넣는다."""
    # <기록 폴더>/<세션id>.jsonl                     → 세션 본문
    # <기록 폴더>/<세션id>/subagents/**/*.jsonl      → 그 세션이 띄운 하위 에이전트 기록 (첫 폴더 이름 = 부모 세션 id)
    # 정렬 기준 (세션 id, 경로) → 부모 파일이 하위 에이전트 파일보다 먼저 온다 (read_sessions가 이 순서에 의존)
    files = [(p.stem, p) for p in sessions_dir.glob("*.jsonl")]
    files += [(p.relative_to(sessions_dir).parts[0], p) for p in sessions_dir.glob("*/subagents/**/*.jsonl")]
    return sorted(files, key=lambda item: (item[0], str(item[1])))


# ---------- 읽기 ----------

# 양의 정수만 토큰 수로 인정 (bool, 음수, 문자열 등은 0)
def count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


# 프롬프트(입력 측) 토큰 = 출력을 뺀 4종류의 합
def prompt_tokens(tokens):
    return sum(tokens[kind] for kind in KINDS if kind != "output")


def read_usage(usage):
    """(종류별 토큰, TTL 표시가 없어 5분으로 본 캐시 쓰기 토큰)."""
    # cache_creation 세부(5분/1시간 TTL) 값을 읽는다.
    # 전체 cache_creation_input_tokens 중 세부에 안 잡힌 나머지(unknown)는 5분 캐시로 간주해 더한다.
    detail = usage.get("cache_creation")
    detail = detail if isinstance(detail, dict) else {}
    w5 = count(detail.get("ephemeral_5m_input_tokens"))
    w1 = count(detail.get("ephemeral_1h_input_tokens"))
    unknown = max(0, count(usage.get("cache_creation_input_tokens")) - w5 - w1)
    return {
        "input": count(usage.get("input_tokens")),
        "cache_write_5m": w5 + unknown,
        "cache_write_1h": w1,
        "cache_read": count(usage.get("cache_read_input_tokens")),
        "output": count(usage.get("output_tokens")),
    }, unknown


def read_sessions(files, owner_of=None):
    """응답과 세션별 도구 기록을 모은다. 같은 응답(메시지 id + requestId)은 한 번만 센다.

    owner_of를 주면 이 프로젝트의 기록만 모으고, 나머지는 notes에 건수와 토큰만 남긴다.
    귀속은 가장 최근에 알아낸 cwd를 따른다. 하위 에이전트 기록은 부모 기록의 귀속이 하나일 때만 물려받는다.
    """
    # responses    : {중복 제거 키: 응답} — 이 프로젝트 응답
    # sessions     : {세션 id: {tools, reads, first, last}} — 도구 사용 횟수, Read 대상 파일 횟수, 시작·끝 시각
    # seen_tools   : 이미 센 tool_use id (중복 줄 방지)
    # skipped      : 'other' / None(모름)으로 분류되어 합계에서 빠진 응답
    # parent_owners: {세션 id: 부모 파일에서 알아낸 귀속 집합} → 하위 에이전트 파일이 물려받는다
    responses, sessions, seen_tools = {}, {}, set()
    skipped = {"other": {}, None: {}}
    parent_owners = {}
    notes = Counter()
    for session_id, path in files:
        # 초기 귀속(owner):
        #   owner_of 없음(프로젝트 구분 안 함) → 모두 'ours'
        #   하위 에이전트 파일 → 부모 귀속이 정확히 하나면 그것, 아니면 None으로 시작
        is_parent = path.name == f"{session_id}.jsonl"  # session_files가 부모를 하위 에이전트보다 먼저 준다
        known = parent_owners.setdefault(session_id, set())
        owner = "ours" if not owner_of else next(iter(known)) if len(known) == 1 else None
        info = sessions.setdefault(session_id, {"tools": Counter(), "reads": Counter(), "first": None, "last": None})
        with open(path, encoding="utf-8", errors="replace") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    notes["broken_lines"] += 1
                    continue
                # JSON 객체가 아닌 줄은 무시
                if not isinstance(rec, dict):
                    continue
                msg = rec.get("message")
                answer = rec.get("type") == "assistant" and isinstance(msg, dict)
                # cwd가 있는 줄을 만날 때마다 귀속을 갱신 (가장 최근에 알아낸 cwd를 따름). 부모 파일이면 귀속 집합에 기록
                if owner_of:
                    owner = owner_of(rec.get("cwd")) or owner
                    if owner and is_parent:
                        known.add(owner)
                # 이 프로젝트 줄이 아니면: 응답만 skipped에 따로 모아 두고 넘어간다 (notes 집계용)
                if owner != "ours":
                    if answer:
                        add_response(rec, msg, session_id, (str(path), lineno), skipped[owner], Counter())
                    continue
                # 세션의 처음·마지막 시각 갱신 (ISO 날짜로 시작하는 문자열만)
                ts = rec.get("timestamp")
                if isinstance(ts, str) and re.match(r"\d{4}-\d\d-\d\d", ts):
                    info["first"] = min(filter(None, (info["first"], ts)))
                    info["last"] = max(filter(None, (info["last"], ts)))
                # assistant 응답이 아니면 여기서 끝
                if not answer:
                    continue
                # 응답 본문의 tool_use 블록을 도구 사용 기록에 추가
                for block in msg.get("content") if isinstance(msg.get("content"), list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        add_tool(block, info, seen_tools)
                add_response(rec, msg, session_id, (str(path), lineno), responses, notes)
    # skipped 중 실제로 이 프로젝트 응답과 겹치지 않는 것만 '제외된 응답'으로 센다.
    # (같은 응답이 한쪽에서는 ours로 집계됐다면 제외분에서 뺀다)
    for name, owner in (("other_project", "other"), ("unclear_project", None)):
        left = [r for key, r in skipped[owner].items() if key not in responses]
        notes[f"{name}_responses"] = len(left)
        notes[f"{name}_tokens"] = sum(sum(r["tokens"].values()) for r in left)
    return list(responses.values()), sessions, notes


def add_tool(block, info, seen_tools):
    # 같은 tool_use id는 한 번만 센다. 도구 이름별 횟수 + Read면 대상 파일별 횟수(재읽기 지표용)
    tool_id = block.get("id")
    if tool_id:
        if tool_id in seen_tools:
            return
        seen_tools.add(tool_id)
    info["tools"][str(block.get("name", "unknown"))] += 1
    target = block.get("input")
    if block.get("name") == "Read" and isinstance(target, dict) and target.get("file_path"):
        info["reads"][str(target["file_path"])] += 1


def add_response(rec, msg, session_id, position, responses, notes):
    # usage가 없거나, CLI가 만든 가짜 응답이면 건너뛴다
    usage, model = msg.get("usage"), msg.get("model")
    if not isinstance(usage, dict) or model == "<synthetic>":  # CLI가 만든 알림. API 호출이 아니다.
        return
    # 토큰이 모두 0이면 건너뛴다
    tokens, unknown_ttl = read_usage(usage)
    if not any(tokens.values()):
        return
    # 중복 제거 키: (message.id, requestId). id가 없으면 (파일, 줄 번호)를 키로 써서 각각 센다.
    # 스트리밍 응답은 같은 id로 여러 줄 기록되므로 키 하나에 응답 하나만 남긴다.
    if msg.get("id"):
        key = (msg["id"], rec.get("requestId") or "")
    else:
        key = position
        notes["lines_without_id"] += 1
    resp = {
        "session": session_id, "model": model if isinstance(model, str) and model else "(모델 표시 없음)",
        "tokens": tokens, "unknown_ttl": unknown_ttl,
        "fast": usage.get("speed") == "fast", "geo_us": usage.get("inference_geo") == "us",
    }
    # 이미 같은 키가 있으면 중복 줄 → 출력 토큰이 더 큰 쪽(더 완성된 줄)을 남기되 세션은 처음 것을 유지
    old = responses.get(key)
    if old:
        notes["duplicate_lines"] += 1
        # 스트리밍 중간 줄은 출력이 덜 적혀 있을 수 있어 출력이 큰 줄을 남긴다.
        if tokens["output"] >= old["tokens"]["output"]:
            responses[key] = {**resp, "session": old["session"]}
    else:
        responses[key] = resp


# ---------- 집계 ----------

def summarize(responses, pricing):
    """응답 묶음 하나의 토큰·금액. 값을 아는 응답이 없으면 cost_usd는 None."""
    # 종류별 토큰 합 → 총 입력 → 캐시 적중률(캐시 읽기 ÷ 총 입력)
    out = {kind: sum(r["tokens"][kind] for r in responses) for kind in KINDS}
    out["total_input"] = prompt_tokens(out)
    out["cache_hit_ratio"] = out["cache_read"] / out["total_input"] if out["total_input"] else 0.0
    # 금액을 계산할 수 있는 응답만 골라 (응답, 금액 dict) 쌍으로 모은다
    priced = [(r, c) for r in responses if (c := price_response(r, pricing)) is not None]
    out["responses"] = len(responses)
    # 가격을 모르는 응답 수·토큰 수 (금액 합계에서 빠진 몫)
    out["unpriced_responses"] = len(responses) - len(priced)
    out["unpriced_tokens"] = (sum(sum(r["tokens"].values()) for r in responses)
                              - sum(sum(r["tokens"].values()) for r, _ in priced))
    # 가격을 아는 응답이 하나도 없으면 금액 관련 값은 모두 None
    out["cost_by_kind"] = {kind: sum(c[kind] for _, c in priced) for kind in KINDS} if priced else None
    out["cost_usd"] = sum(out["cost_by_kind"].values()) if priced else None
    out["premium_1h_usd"] = sum(c["premium_1h"] for _, c in priced) if priced else None
    return out


def score_session(s):
    """4개 지표 0~100점. 이 스킬이 정한 어림 기준이며 공식 기준이 아니다."""
    # 지표 1) cache: 캐시 적중률 0.85 이상이면 100점, 그 아래는 비례
    # (각 지표의 구간과 기울기는 이 스킬이 정한 어림 기준)
    cache = min(100, s["cache_hit_ratio"] / 0.85 * 100)

    # 지표 2) density: 출력 ÷ 총 입력. 0.5%까지 0→60점, 2%까지 60→100점, 5%까지 100→80점, 그 위는 감점(최저 40)
    density_ratio = s["output"] / s["total_input"] if s["total_input"] else 0
    if density_ratio < 0.005:
        density = density_ratio / 0.005 * 60
    elif density_ratio < 0.02:
        density = 60 + (density_ratio - 0.005) / 0.015 * 40
    elif density_ratio < 0.05:
        density = 100 - (density_ratio - 0.02) / 0.03 * 20
    else:
        density = max(40, 80 - (density_ratio - 0.05) * 200)

    # 지표 3) redundancy: 같은 파일 재읽기 비율 × 200을 100에서 뺀다 (재읽기 50%면 0점)
    redundancy = max(0, 100 - s["redundant_reads"] / (s["total_reads"] or 1) * 200)

    # 지표 4) tool: 출력 1,000토큰당 도구 호출 수. 2회 근처가 최고점, 많을수록 구간별로 감점
    per_1k = s["tool_calls"] / max(1, s["output"] / 1000)
    if per_1k < 2:
        tool = 70 + per_1k * 15
    elif per_1k < 10:
        tool = 100 - (per_1k - 2) * 2
    elif per_1k < 20:
        tool = 84 - (per_1k - 10) * 4
    else:
        tool = max(0, 44 - (per_1k - 20) * 2)

    # 종합 점수 = cache 40% + 나머지 각 20%, 그리고 등급
    composite = cache * 0.4 + density * 0.2 + redundancy * 0.2 + tool * 0.2
    return {"cache": round(cache, 1), "density": round(density, 1), "redundancy": round(redundancy, 1),
            "tool": round(tool, 1), "composite": round(composite, 1), "grade": grade_of(composite)}


# 종합 점수를 문자 등급으로 (90 이상 A+ … 40 이상 D, 그 밖은 F)
def grade_of(score):
    for threshold, grade in ((90, "A+"), (85, "A"), (80, "A-"), (75, "B+"), (70, "B"),
                             (65, "B-"), (60, "C+"), (55, "C"), (50, "C-"), (40, "D")):
        if score >= threshold:
            return grade
    return "F"


def analyze(files, pricing, label, today, owner_of=None):
    # 응답을 세션별·모델별로 묶는다
    responses, sessions, notes = read_sessions(files, owner_of)
    by_session, by_model = {}, {}
    for r in responses:
        by_session.setdefault(r["session"], []).append(r)
        by_model.setdefault(base_model(r["model"]), []).append(r)

    # 세션별 행: 토큰·금액 요약 + 도구 호출 수 + Read 수 + 재읽기 수 + 점수
    rows = []
    for session_id, items in by_session.items():
        info = sessions[session_id]
        row = summarize(items, pricing)
        row["session_id"] = session_id
        row["tool_calls"] = sum(info["tools"].values())
        row["total_reads"] = sum(info["reads"].values())
        row["redundant_reads"] = sum(n - 1 for n in info["reads"].values())
        row["scores"] = score_session(row)
        rows.append(row)
    # 정렬: 금액 큰 순 → 토큰 큰 순 → 세션 id
    rows.sort(key=lambda r: (-(r["cost_usd"] or 0), -(r["total_input"] + r["output"]), r["session_id"]))

    # 모델별 요약도 같은 기준으로 정렬
    models = [{"model": m, **summarize(items, pricing)} for m, items in by_model.items()]
    models.sort(key=lambda m: (-(m["cost_usd"] or 0), -(m["total_input"] + m["output"]), m["model"]))

    # 모든 세션의 처음·마지막 시각 중 최소·최대로 분석 기간을 정한다
    stamps = [sessions[s][edge] for s in by_session for edge in ("first", "last") if sessions[s][edge]]
    age = price_age_days(pricing, today)
    # 최종 결과 구조 (token-analysis.json)
    #   label, generated_on, period, pricing(확인일·출처·경과일·오래됨 여부),
    #   notes(중복·깨진 줄, 제외된 응답 등 데이터 품질 메모), totals, models, sessions
    return {
        "label": label,
        "generated_on": today.isoformat(),
        "period": {"first": min(stamps)[:10], "last": max(stamps)[:10]} if stamps else None,
        "pricing": {"checked_on": pricing["checked_on"], "source_url": pricing["source_url"],
                    "age_days": age, "stale": age > STALE_DAYS},
        "notes": {
            "duplicate_lines": notes["duplicate_lines"],
            "lines_without_id": notes["lines_without_id"],
            "broken_lines": notes["broken_lines"],
            "other_project_responses": notes["other_project_responses"],
            "other_project_tokens": notes["other_project_tokens"],
            "unclear_project_responses": notes["unclear_project_responses"],
            "unclear_project_tokens": notes["unclear_project_tokens"],
            "cache_write_ttl_unknown_tokens": sum(r["unknown_ttl"] for r in responses),
        },
        "totals": {**summarize(responses, pricing), "sessions": len(rows),
                   "tool_calls": sum(r["tool_calls"] for r in rows),
                   "redundant_reads": sum(r["redundant_reads"] for r in rows)},
        "models": models,
        "sessions": rows,
    }


# ---------- 쓰기 ----------

def prepare_out_dir(out_dir):
    """새로 만드는 폴더만 0700으로 만들고 git에서 빼 둔다. 이미 있는 폴더는 건드리지 않는다."""
    if not out_dir.exists():
        out_dir.mkdir(parents=True, mode=0o700)
        (out_dir / ".gitignore").write_text("*\n", encoding="utf-8")


def write_private(path, text):
    # O_NOFOLLOW: 결과 경로가 심볼릭 링크면 따라가지 않고 실패 (다른 파일 덮어쓰기 방지). 권한 0600
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


def main():
    ap = argparse.ArgumentParser(description="Claude Code 세션 기록에서 토큰과 API 정가 환산액을 집계한다.")
    ap.add_argument("--repo", help="프로젝트 경로(기본: 현재 폴더). 이 프로젝트의 cwd로 적힌 기록만 센다")
    ap.add_argument("--sessions-dir", help="기록 폴더를 직접 지정. --repo 없이 쓰면 프로젝트를 가르지 않는다")
    ap.add_argument("--out-dir", default="./token-report", help="결과 폴더(기본: ./token-report)")
    ap.add_argument("--label", help="보고서 제목에 쓸 이름(기본: 프로젝트 폴더 이름)")
    args = ap.parse_args()
    # --repo도 --sessions-dir도 없으면 현재 폴더를 프로젝트로 본다. --sessions-dir만 있으면 프로젝트 구분 없이 전부 센다
    repo = args.repo or (None if args.sessions_dir else ".")

    # [1] 가격표 읽기
    try:
        pricing = load_pricing()
    except (OSError, ValueError, KeyError) as e:
        raise SystemExit(f"[error] 가격표를 읽지 못했다({PRICING_FILE.name}): {e}")

    # [2] 세션 기록 폴더 결정
    if args.sessions_dir:
        sessions_dir = Path(args.sessions_dir).expanduser()
    else:
        sessions_dir = find_sessions_dir(repo, Path("~/.claude/projects").expanduser())
    if not sessions_dir or not sessions_dir.is_dir():
        print("[error] 분석할 세션 기록 폴더가 없다. 이 경로에서 Claude Code를 쓴 적이 없거나 기록이 지워졌다.", file=sys.stderr)
        sys.exit(2)

    # [3] 분석 실행 (repo가 있을 때만 cwd 기준으로 이 프로젝트 기록을 가려낸다)
    label = args.label or (Path(os.path.abspath(repo)).name if repo else "Claude Code 세션")
    today = datetime.date.today()
    owner_of = owner_finder(repo) if repo else None
    result = analyze(session_files(sessions_dir), pricing, label, today, owner_of)
    n = result["notes"]
    # [4] 합계에서 제외된 응답이 있으면 stderr로 경고
    for key, why in (("other_project", "기록 폴더 이름이 같은 다른 프로젝트의"), ("unclear_project", "cwd로 어느 프로젝트인지 알 수 없는")):
        if n[f"{key}_responses"]:
            print(f"[warn] {why} 응답 {n[f'{key}_responses']}건 / {n[f'{key}_tokens']:,}토큰은 합계에 넣지 않았다.", file=sys.stderr)
    if not result["sessions"]:
        print("[error] 사용량이 적힌 세션이 없다.", file=sys.stderr)
        sys.exit(2)

    # [5] 결과 저장
    out_dir = Path(args.out_dir).expanduser()
    prepare_out_dir(out_dir)
    out = out_dir / "token-analysis.json"
    write_private(out, json.dumps(result, ensure_ascii=False, indent=2))

    # [6] 요약 출력과 추가 경고 (가격 모르는 모델, 오래된 가격표)
    t = result["totals"]
    cost = "가격 모름" if t["cost_usd"] is None else f"${t['cost_usd']:.2f} (API 정가 환산)"
    print(f"[ok] {out}")
    print(f"     세션 {t['sessions']}개, 응답 {t['responses']}건, {cost}, 캐시 적중 {t['cache_hit_ratio'] * 100:.1f}%")
    print(f"     겹쳐 적힌 줄 {n['duplicate_lines']}개를 빼고 셌다. 읽지 못한 줄 {n['broken_lines']}개.")
    if t["unpriced_responses"]:
        unknown = ", ".join(f"{m['model']!r} {m['unpriced_responses']}건" for m in result["models"] if m["unpriced_responses"])
        print(f"[warn] 가격을 몰라 금액에서 뺀 응답 {t['unpriced_responses']}건 / {t['unpriced_tokens']:,}토큰: {unknown}", file=sys.stderr)
    if result["pricing"]["stale"]:
        print(f"[warn] 가격표를 확인한 지 {result['pricing']['age_days']}일 지났다({pricing['checked_on']}). "
              f"{pricing['source_url']} 에서 다시 확인해야 한다.", file=sys.stderr)


if __name__ == "__main__":
    main()
