#!/usr/bin/env python3
"""
Pareto Plus OpenAI 호환 동작 점검 (에이전트 사용 관점, 표준 라이브러리만 사용)

모델마다 같은 케이스를 돌려 pass / fail / warn / error 로 기록한다. 케이스는 출력이 짧게 끝나도록 만들었다.
  pass  기대대로 동작
  fail  OpenAI 호환 클라이언트가 깨질 수 있는 동작 (버그 후보)
  warn  동작은 하지만 모델 성향일 수 있어 단정하기 어려움 (예: 병렬 도구 호출을 1개만 함)
  error HTTP 오류·타임아웃 등으로 판단 불가

  python api_conformance.py --list                     # 케이스 목록
  python api_conformance.py --dry-run                  # 호출 수만 계산
  python api_conformance.py --models openai/gpt-6-luna anthropic/claude-haiku-5-5 --cases tool_stream
  python api_conformance.py --reps 5 --yes                     # auto 로 케이스마다 5번 (라우팅 모델별로 집계)
  python api_conformance.py --models anthropic/claude-haiku-5-5 --reps 1   # 특정 모델로 재현 확인

결과: api_conformance_<시각>.json (요청 본문 요약, 응답 요약, 판정 근거). API 키는 저장하지 않는다.
"""
import argparse
import base64
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from truncation_test import DEFAULT_URL, KEY_NAME, PLACEHOLDERS, load_settings  # noqa: E402

DEFAULT_MODELS = ["auto"]  # auto 는 요청마다 다른 모델로 라우팅되므로 --reps 로 반복한다
WEATHER_TOOL = {"type": "function", "function": {
    "name": "get_weather", "description": "도시의 현재 날씨를 조회한다",
    "parameters": {"type": "object", "properties": {"city": {"type": "string", "description": "도시 이름"}},
                   "required": ["city"]}}}
COUNT_PROMPT = "1부터 200까지 숫자를 한 줄에 하나씩, 다른 말 없이 써줘."


# ---------------------------------------------------------------- HTTP

class Client:
    def __init__(self, url, key, timeout, retries=3, backoff=5.0):
        self.url, self.key, self.timeout = url, key, timeout
        self.retries, self.backoff = retries, backoff

    def call(self, body, key=None, raw=None):
        """429 는 backoff 후 다시 시도하고, 재시도 횟수를 결과에 남긴다 (성공으로 둔갑시키지 않음)."""
        for attempt in range(self.retries + 1):
            r = self._call_once(body, key, raw)
            r["retries"] = attempt
            if r["status"] != 429 or attempt == self.retries:
                return r
            time.sleep(self.backoff * (2 ** attempt))
        return r

    def _call_once(self, body, key=None, raw=None):
        """요청 1건. 스트림이면 조각을 모아 하나의 결과로 만든다. 예외는 error 필드에 남긴다."""
        key = self.key if key is None else key
        data = raw if raw is not None else json.dumps(body).encode()
        req = urllib.request.Request(self.url, data=data, method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        r = {"status": None, "headers": {}, "json": None, "error_body": None, "content": "", "tool_calls": [],
             "finish_reason": None, "usage": None, "model": None, "chunks": 0, "saw_done": False,
             "bad_lines": 0, "total_s": None, "error": None}
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                r["status"] = resp.status
                r["headers"] = {k: v for k, v in resp.headers.items() if k.lower().startswith("x-")}
                if body and body.get("stream"):
                    self._read_stream(resp, r)
                else:
                    r["json"] = json.loads(resp.read())
                    self._read_json(r)
        except urllib.error.HTTPError as e:
            r["status"] = e.code
            r["error_body"] = e.read().decode("utf-8", "replace")[:400].replace(self.key, "***")
        except Exception as e:
            r["error"] = f"{type(e).__name__}: {e}".replace(self.key, "***")
        r["total_s"] = round(time.monotonic() - t0, 2)
        return r

    @staticmethod
    def _read_json(r):
        j = r["json"] or {}
        r["model"], r["usage"] = j.get("model"), j.get("usage")
        ch = (j.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        r["content"] = msg.get("content") or ""
        r["tool_calls"] = [{"id": t.get("id"), "name": (t.get("function") or {}).get("name"),
                            "arguments": (t.get("function") or {}).get("arguments")}
                           for t in msg.get("tool_calls") or []]
        r["finish_reason"] = ch.get("finish_reason")

    @staticmethod
    def _read_stream(resp, r):
        calls = {}
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                r["bad_lines"] += 1
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                r["saw_done"] = True
                break
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                r["bad_lines"] += 1
                continue
            r["chunks"] += 1
            r["model"] = chunk.get("model") or r["model"]
            if chunk.get("usage"):
                r["usage"] = chunk["usage"]
            for ch in chunk.get("choices") or []:
                d = ch.get("delta") or {}
                r["content"] += d.get("content") or ""
                for i, tc in enumerate(d.get("tool_calls") or []):
                    c = calls.setdefault(tc.get("index", i), {"id": None, "name": "", "arguments": ""})
                    c["id"] = c["id"] or tc.get("id")
                    fn = tc.get("function") or {}
                    c["name"] += fn.get("name") or ""
                    c["arguments"] += fn.get("arguments") or ""
                if ch.get("finish_reason"):
                    r["finish_reason"] = ch["finish_reason"]
        r["tool_calls"] = [calls[k] for k in sorted(calls)]


# ---------------------------------------------------------------- 케이스

def msgs(text):
    return [{"role": "user", "content": text}]


def valid_args(tc, required=("city",)):
    try:
        a = json.loads(tc["arguments"] or "")
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(a, dict) and all(k in a for k in required)


def ok(r):
    return r["error"] is None and r["status"] == 200


def rejected(r):
    """요청 형식을 서버가 거부한 경우만 fail 로 본다. 429·5xx·타임아웃은 판단 불가(error)."""
    return r["status"] in (400, 404, 415, 422)


def case_max_tokens(c, m):
    r = c.call({"model": m, "max_tokens": 30, "messages": msgs(COUNT_PROMPT)})
    if not ok(r):
        return "error", r, "HTTP 오류"
    ct = (r["usage"] or {}).get("completion_tokens")
    if not r["content"] and not ct:
        return "fail", r, f"200 인데 내용도 usage 도 없음 (usage={r['usage']})"
    if r["finish_reason"] == "length" and ct is not None and ct <= 30:
        return "pass", r, f"completion_tokens={ct}"
    return "fail", r, f"max_tokens=30 인데 finish={r['finish_reason']} completion_tokens={ct}"


def case_max_completion_tokens(c, m):
    r = c.call({"model": m, "max_completion_tokens": 30, "messages": msgs(COUNT_PROMPT)})
    if not ok(r):
        return "error", r, "HTTP 오류"
    ct = (r["usage"] or {}).get("completion_tokens")
    if r["finish_reason"] == "length" and ct is not None and ct <= 30:
        return "pass", r, f"completion_tokens={ct}"
    return "fail", r, f"max_completion_tokens=30 이 무시됨: finish={r['finish_reason']} completion_tokens={ct}"


def case_nonstream_basic(c, m):
    r = c.call({"model": m, "max_tokens": 50, "messages": msgs("OK 라고만 답해.")})
    if not ok(r):
        return "error", r, "HTTP 오류"
    problems = []
    if not r["content"].strip():
        problems.append("content 비어 있음")
    if not r["usage"] or r["usage"].get("completion_tokens") is None:
        problems.append("usage 없음")
    if r["finish_reason"] not in ("stop", "length"):
        problems.append(f"finish_reason={r['finish_reason']}")
    router = r["headers"].get("X-Router-Model")
    if router and r["model"] and router != r["model"]:
        problems.append(f"X-Router-Model({router}) ≠ model({r['model']})")
    return ("fail" if problems else "pass"), r, "; ".join(problems) or "정상"


def case_stream_basic(c, m):
    r = c.call({"model": m, "max_tokens": 50, "stream": True, "stream_options": {"include_usage": True},
                "messages": msgs("OK 라고만 답해.")})
    if not ok(r):
        return "error", r, "HTTP 오류"
    problems = []
    if not r["saw_done"]:
        problems.append("[DONE] 없음")
    if r["bad_lines"]:
        problems.append(f"해석 불가 줄 {r['bad_lines']}개")
    if not r["usage"]:
        problems.append("include_usage 인데 usage 없음")
    if not r["content"].strip():
        problems.append("content 비어 있음")
    if not r["finish_reason"]:
        problems.append("finish_reason 없음")
    return ("fail" if problems else "pass"), r, "; ".join(problems) or "정상"


def _tool_case(c, m, stream):
    body = {"model": m, "max_tokens": 200, "tools": [WEATHER_TOOL],
            "messages": msgs("서울 날씨를 get_weather 도구로 조회해줘.")}
    if stream:
        body.update(stream=True, stream_options={"include_usage": True})
    r = c.call(body)
    if not ok(r):
        return "error", r, "HTTP 오류"
    if not r["tool_calls"]:
        return "fail", r, f"도구 호출 없음 (finish={r['finish_reason']}, content={r['content'][:60]!r})"
    problems = []
    for tc in r["tool_calls"]:
        if tc["name"] != "get_weather":
            problems.append(f"이름 {tc['name']!r}")
        if not tc["id"]:
            problems.append("id 없음")
        if not valid_args(tc):
            problems.append(f"인자 JSON 오류 {tc['arguments']!r:.80}")
    if r["finish_reason"] != "tool_calls":
        problems.append(f"finish_reason={r['finish_reason']} (tool_calls 기대)")
    if stream and not r["saw_done"]:
        problems.append("[DONE] 없음")
    return ("fail" if problems else "pass"), r, "; ".join(problems) or "정상"


def case_tool_nonstream(c, m):
    return _tool_case(c, m, False)


def case_tool_stream(c, m):
    return _tool_case(c, m, True)


def case_tool_roundtrip(c, m):
    history = [
        {"role": "user", "content": "서울 날씨를 알려줘."},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_test_1", "type": "function",
             "function": {"name": "get_weather", "arguments": "{\"city\": \"서울\"}"}}]},
        {"role": "tool", "tool_call_id": "call_test_1", "content": "{\"city\": \"서울\", \"sky\": \"맑음\", \"temp_c\": 3}"},
    ]
    r = c.call({"model": m, "max_tokens": 200, "tools": [WEATHER_TOOL], "messages": history})
    if not ok(r):
        return "error", r, f"도구 결과가 포함된 대화를 거부 ({r['status']})"
    if r["tool_calls"]:
        return "warn", r, "결과를 받고도 도구를 다시 호출"
    if not r["content"].strip():
        return "fail", r, "최종 답변 비어 있음"
    if "맑" not in r["content"] and "3" not in r["content"]:
        return "warn", r, f"도구 결과를 반영하지 않은 듯함: {r['content'][:60]!r}"
    return "pass", r, "정상"


def case_parallel_tools(c, m):
    r = c.call({"model": m, "max_tokens": 300, "tools": [WEATHER_TOOL],
                "messages": msgs("서울과 부산 날씨를 get_weather 로 각각 조회해줘. 두 도시를 동시에 호출해.")})
    if not ok(r):
        return "error", r, "HTTP 오류"
    n = len(r["tool_calls"])
    ids = [tc["id"] for tc in r["tool_calls"]]
    if n >= 2 and len(set(ids)) == n and all(valid_args(tc) for tc in r["tool_calls"]):
        return "pass", r, f"{n}개 호출"
    if n >= 2:
        return "fail", r, f"{n}개 호출했지만 id 중복 또는 인자 오류: {r['tool_calls']}"
    return "warn", r, f"도구 호출 {n}개"


def case_tool_choice_forced(c, m):
    r = c.call({"model": m, "max_tokens": 200, "tools": [WEATHER_TOOL],
                "tool_choice": {"type": "function", "function": {"name": "get_weather"}},
                "messages": msgs("안녕?")})
    if not ok(r):
        return "error", r, "HTTP 오류"
    if r["tool_calls"] and r["tool_calls"][0]["name"] == "get_weather":
        return "pass", r, "강제 호출 지켜짐"
    return "fail", r, "tool_choice 로 지정한 도구를 호출하지 않음"


def case_tool_choice_none(c, m):
    r = c.call({"model": m, "max_tokens": 200, "tools": [WEATHER_TOOL], "tool_choice": "none",
                "messages": msgs("서울 날씨를 get_weather 도구로 조회해줘.")})
    if not ok(r):
        return "error", r, "HTTP 오류"
    if r["tool_calls"]:
        return "fail", r, "tool_choice=none 인데 도구 호출"
    return "pass", r, "정상"


def case_tool_no_properties(c, m):
    tool = {"type": "function", "function": {"name": "list_items", "description": "항목 목록을 돌려준다",
                                             "parameters": {"type": "object"}}}
    r = c.call({"model": m, "max_tokens": 200, "tools": [tool, WEATHER_TOOL], "messages": msgs("OK 라고만 답해.")})
    if not ok(r):
        return ("fail" if rejected(r) else "error"), r, f"properties 없는 도구 스키마를 거부 ({r['status']}): {(r['error_body'] or r['error'] or '')[:100]}"
    return "pass", r, "정상"


def case_json_mode(c, m):
    r = c.call({"model": m, "max_tokens": 200, "response_format": {"type": "json_object"},
                "messages": msgs("이름이 철수, 나이가 30인 사람을 JSON 객체로만 출력해.")})
    if not ok(r):
        return ("fail" if rejected(r) else "error"), r, f"response_format 요청 실패 ({r['status']}): {(r['error_body'] or r['error'] or '')[:100]}"
    try:
        json.loads(r["content"])
        return "pass", r, "JSON 파싱 성공"
    except json.JSONDecodeError:
        return "fail", r, f"json_object 인데 파싱 실패: {r['content'][:80]!r}"


def case_stop_sequence(c, m):
    r = c.call({"model": m, "max_tokens": 100, "stop": ["7"],
                "messages": msgs("1부터 10까지 숫자를 한 줄에 하나씩, 다른 말 없이 써줘.")})
    if not ok(r):
        return "error", r, "HTTP 오류"
    if "7" in r["content"] or "8" in r["content"]:
        return "fail", r, f"stop=['7'] 이 무시됨: {r['content'][:60]!r}"
    if "6" not in r["content"]:
        return "warn", r, f"6 이전에 끝남: {r['content'][:60]!r}"
    return "pass", r, f"finish={r['finish_reason']}"


def case_developer_role(c, m):
    r = c.call({"model": m, "max_tokens": 50, "messages": [
        {"role": "developer", "content": "항상 'PONG' 이라고만 답한다."}, {"role": "user", "content": "PING"}]})
    if not ok(r):
        return ("fail" if rejected(r) else "error"), r, f"developer 역할을 거부 ({r['status']})"
    return ("pass" if "PONG" in r["content"].upper() else "warn"), r, f"content={r['content'][:40]!r}"


def _red_png():
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * 16 for _ in range(16))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def case_vision(c, m):
    url = "data:image/png;base64," + base64.b64encode(_red_png()).decode()
    r = c.call({"model": m, "max_tokens": 50, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "이 이미지는 무슨 색이야? 한 단어로."},
        {"type": "image_url", "image_url": {"url": url}}]}]})
    if not ok(r):
        return ("fail" if rejected(r) else "error"), r, f"이미지 입력을 거부 ({r['status']}): {(r['error_body'] or r['error'] or '')[:100]}"
    text = r["content"].lower()
    return ("pass" if ("빨" in text or "red" in text) else "warn"), r, f"content={r['content'][:40]!r}"


CASES = {f.__name__[5:]: f for f in [
    case_max_tokens, case_max_completion_tokens, case_nonstream_basic, case_stream_basic,
    case_tool_nonstream, case_tool_stream, case_tool_roundtrip, case_parallel_tools,
    case_tool_choice_forced, case_tool_choice_none, case_tool_no_properties, case_json_mode,
    case_stop_sequence, case_developer_role, case_vision]}


def error_cases(c):
    """모델과 무관한 오류 처리 점검 (각 1회)."""
    out = []
    checks = [
        ("err_invalid_model", {"model": "no-such/model-xyz", "max_tokens": 10, "messages": msgs("hi")}, None, None, (400, 404)),
        ("err_bad_key", {"model": "auto", "max_tokens": 10, "messages": msgs("hi")}, "sk-invalid-key-for-test", None, (401, 403)),
        ("err_no_messages", {"model": "auto", "max_tokens": 10}, None, None, (400, 422)),
        ("err_malformed_json", None, None, b"{not json", (400, 422)),
    ]
    for name, body, key, raw, expect in checks:
        r = c.call(body, key=key, raw=raw)
        problems = []
        if r["status"] == 429:
            out.append({"case": name, "model": body.get("model") if body else None, "verdict": "error",
                        "detail": "429 로 판단 불가", "response": summarize(r)})
            continue
        if r["status"] not in expect:
            problems.append(f"status={r['status']} (기대 {expect})")
        try:
            err = json.loads(r["error_body"] or "")
            if not isinstance(err, dict) or "error" not in err:
                problems.append("오류 본문에 error 객체 없음")
        except json.JSONDecodeError:
            problems.append("오류 본문이 JSON 아님")
        out.append({"case": name, "model": body.get("model") if body else None,
                    "verdict": "fail" if problems else "pass", "detail": "; ".join(problems) or "정상",
                    "response": summarize(r)})
    return out


def summarize(r):
    return {k: r.get(k) for k in ("status", "headers", "model", "finish_reason", "usage", "content", "tool_calls",
                                  "chunks", "saw_done", "bad_lines", "total_s", "retries", "error", "error_body")}


def report(results, cases):
    """케이스별 판정 수와, fail/warn/error 가 어느 라우팅 모델에서 났는지 요약한다."""
    lines = ["케이스별 요약 (pass/fail/warn/error)"]
    for k in cases + ["err_*"]:
        rows = [r for r in results if r["case"] == k or (k == "err_*" and r["case"].startswith("err_"))]
        if not rows:
            continue
        counts = "/".join(str(sum(r["verdict"] == v for r in rows)) for v in ("pass", "fail", "warn", "error"))
        bad = {}
        for r in rows:
            if r["verdict"] != "pass":
                key = f"{r['verdict']}:{r.get('router_model') or r['case']}"
                bad[key] = bad.get(key, 0) + 1
        lines.append(f"  {k:<22} {counts}" + ("  " + ", ".join(f"{b}×{n}" for b, n in sorted(bad.items())) if bad else ""))
    routed = {}
    for r in results:
        if r.get("router_model"):
            routed[r["router_model"]] = routed.get(r["router_model"], 0) + 1
    lines.append("라우팅 분포: " + ", ".join(f"{m}×{n}" for m, n in sorted(routed.items(), key=lambda x: -x[1])))
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description="Pareto Plus OpenAI 호환 동작 점검")
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    p.add_argument("--cases", nargs="+", default=list(CASES))
    p.add_argument("--reps", type=int, default=5, help="케이스당 반복 횟수 (auto 라우팅 분포를 보기 위함)")
    p.add_argument("--no-error-cases", action="store_true")
    p.add_argument("--workers", type=int, default=1, help="동시 요청 수 (3 이상이면 429 가 잦았음)")
    p.add_argument("--retries", type=int, default=3, help="429 재시도 횟수 (5초부터 2배씩 대기)")
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--env-file")
    p.add_argument("--out")
    p.add_argument("--list", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", action="store_true")
    a = p.parse_args()

    if a.list:
        for k, f in CASES.items():
            print(f"  {k}")
        return
    unknown = set(a.cases) - set(CASES)
    if unknown:
        sys.exit(f"알 수 없는 케이스: {sorted(unknown)}")
    jobs = [(m, k, i) for i in range(1, a.reps + 1) for m in a.models for k in a.cases]
    n_err = 0 if a.no_error_cases else 4
    print(f"모델 {len(a.models)}개 × 케이스 {len(a.cases)}개 × 반복 {a.reps} = {len(jobs)}건 + 오류 처리 {n_err}건 "
          f"(케이스당 출력 최대 30~300토큰)")
    if a.dry_run:
        return
    settings, env_path = load_settings(a.env_file)
    key = settings.get(KEY_NAME, "")
    if key in PLACEHOLDERS:
        sys.exit(f"{KEY_NAME} 가 비어 있거나 예시 값 그대로입니다: {env_path or '(.env 없음)'}")
    if not a.yes and input("실제 API 를 호출합니다. 계속할까요? [y/N] ").strip().lower() != "y":
        sys.exit("취소했습니다.")

    client = Client(a.url, key, a.timeout, retries=a.retries)
    started = datetime.now()

    def run(job):
        m, k, i = job
        try:
            v, r, detail = CASES[k](client, m)
        except Exception as e:  # 케이스 코드 자체의 예외도 숨기지 않고 기록
            return {"case": k, "model": m, "rep": i, "router_model": None, "verdict": "error",
                    "detail": f"{type(e).__name__}: {e}", "response": None}
        router = r["headers"].get("X-Router-Model") or r["model"]
        print(f"  {v:<5} {k:<22} {m}->{router}  {detail[:100]}", flush=True)
        return {"case": k, "model": m, "rep": i, "router_model": router, "verdict": v, "detail": detail,
                "response": summarize(r)}

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        results = list(ex.map(run, jobs))
    if not a.no_error_cases:
        for e in error_cases(client):
            print(f"  {e['verdict']:<5} {e['case']:<22} {'-':<30} {e['detail']}", flush=True)
            results.append(e)

    print("\n" + report(results, a.cases))
    out = a.out or f"api_conformance_{started:%Y%m%d_%H%M%S}.json"
    meta = {"url": a.url, "models": a.models, "cases": a.cases, "repetitions": a.reps,
            "run_started": started.isoformat(timespec="seconds"),
            "run_finished": datetime.now().isoformat(timespec="seconds")}
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "results": results}, f, ensure_ascii=False, indent=2)
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
