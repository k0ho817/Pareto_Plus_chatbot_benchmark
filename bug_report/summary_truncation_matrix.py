#!/usr/bin/env python3
"""
Copilot 대화 기록 요약 요청과 비슷한 조건으로 Pareto Plus 를 직접 호출해 출력 잘림을 찾는 조건 조합 테스트
(표준 라이브러리만 사용)

조건 (기본값, 모두 옵션으로 변경 가능)
  출력 상한   --max-tokens none 16000     none = 요청에 max_tokens 를 넣지 않음 (Copilot 과 같음)
  동시 요청   --concurrency 1 2           2 = 같은 요청 2개를 동시에 보냄 (둘 다 기록)
  모델        --models auto openai/gpt-6-luna
  반복        --reps 3
  입력 길이   --input-tokens 30000        합성 대화 기록의 대략적인 토큰 수 (영문 기준 4글자≈1토큰 추정)

입력은 시드로 고정된 합성 대화(가상의 코딩 작업 기록)이며 실제 작업 내용이나 개인정보는 없다.
마지막 user 메시지는 긴 요약을 요구해 출력 상한에 닿을 수 있게 한다.
실행 순서는 조건을 섞어(--seed) 시간대 영향이 한 조건에 몰리지 않게 한다.

실제 API 를 호출해 토큰과 요청 한도를 쓴다. 실행 전에 계획과 추정 토큰을 보여 주고 확인을 받는다.
  python summary_truncation_matrix.py --dry-run                 # 호출 없이 계획만
  python summary_truncation_matrix.py --reps 1 --input-tokens 10000
  python summary_truncation_matrix.py --yes                     # 확인 없이 실행

결과: summary_matrix_<시각>.json (원시 결과 + 조건별 요약 + 실행 설정). API 키는 저장하지 않는다.
"""
import argparse
import hashlib
import itertools
import json
import os
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from truncation_test import DEFAULT_URL, KEY_NAME, PLACEHOLDERS, load_settings  # noqa: E402

SCRIPT_VERSION = "1"
SYSTEM_PROMPT = ("You are an assistant that summarizes long coding-agent conversation histories so the "
                 "conversation can continue in a fresh context window.")
FINAL_REQUEST = (
    "Summarize the entire conversation above so another engineer can continue the work without reading it. "
    "Write a very detailed summary with these sections: 1) Goal and requirements, 2) Every file touched and what "
    "changed, with code excerpts, 3) Commands run and their results, 4) Errors encountered and how each was "
    "resolved, 5) Decisions made and the reasoning, 6) Open questions, 7) Exact next steps. "
    "Be exhaustive: aim for at least 6000 words and do not skip any turn."
)

_FILES = ["api/server.py", "api/routes.py", "core/cache.py", "core/models.py", "cli/main.py",
          "tests/test_cache.py", "tests/test_routes.py", "docs/usage.md", "config/settings.toml"]
_TOPICS = ["add request retry with backoff", "fix cache eviction order", "rename the config loader",
           "add pagination to list endpoint", "handle empty payloads", "speed up the test suite",
           "log slow queries", "validate user input schema", "migrate settings to TOML"]
_ERRORS = ["KeyError: 'timeout'", "AssertionError: expected 3 items, got 2", "TypeError: NoneType is not iterable",
           "ImportError: cannot import name 'Cache'", "TimeoutError: read timed out after 30s"]


def build_history(target_tokens, seed=1234):
    """시드로 고정된 합성 코딩 대화를 만든다. 대략 target_tokens*4 글자가 될 때까지 턴을 추가한다."""
    rnd = random.Random(seed)
    msgs, chars, turn = [], 0, 0
    while chars < target_tokens * 4:
        turn += 1
        f, topic, err = rnd.choice(_FILES), rnd.choice(_TOPICS), rnd.choice(_ERRORS)
        fn = f"step_{turn}_{rnd.randint(100, 999)}"
        user = f"Turn {turn}: please {topic} in {f}. Keep the public API unchanged and update tests."
        code = "\n".join(
            [f"def {fn}(items, limit={rnd.randint(1, 50)}):",
             "    result = []",
             "    for i, item in enumerate(items):",
             f"        if i >= limit or item is None:  # guard added in turn {turn}",
             "            continue",
             f"        result.append(item * {rnd.randint(2, 9)})",
             "    return result"])
        assistant = (f"I updated {f} to {topic}. Here is the new helper:\n```python\n{code}\n```\n"
                     f"Running the tests produced `{err}` at line {rnd.randint(10, 400)}. "
                     f"I traced it to the {rnd.choice(['caller', 'fixture', 'config', 'serializer'])} and fixed it by "
                     f"{rnd.choice(['adding a default', 'reordering the checks', 'widening the type', 'mocking I/O'])}. "
                     f"After the fix, {rnd.randint(20, 120)} tests passed in {rnd.randint(2, 40)}.{rnd.randint(0, 9)}s.")
        msgs += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
        chars += len(user) + len(assistant)
    return msgs


def build_messages(input_tokens, seed):
    return ([{"role": "system", "content": SYSTEM_PROMPT}] + build_history(input_tokens, seed)
            + [{"role": "user", "content": FINAL_REQUEST}])


def build_body(model, max_tokens, messages):
    body = {"model": model, "stream": True, "stream_options": {"include_usage": True}, "messages": messages}
    if max_tokens is not None:  # None 이면 키 자체를 넣지 않는다
        body["max_tokens"] = max_tokens
    return body


def build_plan(models, max_tokens_list, concurrency_list, reps, seed):
    conds = [{"model": m, "max_tokens": mt, "concurrency": c}
             for m, mt, c in itertools.product(models, max_tokens_list, concurrency_list)]
    plan = [dict(c, rep=r) for r in range(1, reps + 1) for c in conds]
    random.Random(seed).shuffle(plan)
    return plan


def cond_key(c):
    mt = "none" if c["max_tokens"] is None else c["max_tokens"]
    return f"{c['model']} | max_tokens={mt} | concurrency={c['concurrency']}"


def run_request(url, key, body, timeout):
    """스트리밍 요청 1건. 성공·실패와 관계없이 기록 dict 를 돌려준다 (예외를 삼키지 않고 error 에 남김)."""
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Accept": "text/event-stream"})
    rec = {"started_at": datetime.now().isoformat(timespec="milliseconds"), "http_status": None,
           "x_request_id": None, "x_router_model": None, "x_router_profile": None, "response_model": None,
           "finish_reason": None, "prompt_tokens": None, "completion_tokens": None, "ttft_s": None,
           "total_s": None, "output_chars": 0, "saw_done": False, "error": None}
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rec["http_status"] = resp.status
            rec["x_request_id"] = resp.headers.get("X-Request-Id")
            rec["x_router_model"] = resp.headers.get("X-Router-Model")
            rec["x_router_profile"] = resp.headers.get("X-Router-Profile")
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    rec["saw_done"] = True
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("model"):
                    rec["response_model"] = chunk["model"]
                for ch in chunk.get("choices") or []:
                    delta = (ch.get("delta") or {}).get("content") or ""
                    if delta:
                        if rec["ttft_s"] is None:
                            rec["ttft_s"] = round(time.monotonic() - t0, 3)
                        rec["output_chars"] += len(delta)
                    if ch.get("finish_reason"):
                        rec["finish_reason"] = ch["finish_reason"]
                usage = chunk.get("usage")
                if usage:
                    rec["prompt_tokens"] = usage.get("prompt_tokens")
                    rec["completion_tokens"] = usage.get("completion_tokens")
    except urllib.error.HTTPError as e:
        rec["http_status"] = e.code
        rec["error"] = e.read().decode("utf-8", "replace")[:500].replace(key, "***")
    except Exception as e:  # 타임아웃, 연결 끊김 등
        rec["error"] = f"{type(e).__name__}: {e}".replace(key, "***")
    rec["total_s"] = round(time.monotonic() - t0, 3)
    if rec["error"] is None and rec["finish_reason"] is None:
        rec["error"] = "스트림이 finish_reason 없이 끝남"
    return rec


def run_group(url, key, item, messages, timeout, group_id):
    """한 조건·반복을 concurrency 개의 동시 요청으로 실행한다."""
    body = build_body(item["model"], item["max_tokens"], messages)
    results = [None] * item["concurrency"]
    barrier = threading.Barrier(item["concurrency"])

    def worker(slot):
        barrier.wait()
        results[slot] = run_request(url, key, body, timeout)

    threads = [threading.Thread(target=worker, args=(s,)) for s in range(item["concurrency"])]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [dict(item, condition=cond_key(item), group_id=group_id, slot=s, **r) for s, r in enumerate(results)]


def summarize(results):
    out = {}
    for key in sorted({r["condition"] for r in results}):
        rows = [r for r in results if r["condition"] == key]
        ok = [r for r in rows if r["error"] is None]
        comp = [r["completion_tokens"] for r in ok if r["completion_tokens"] is not None]
        out[key] = {
            "n_requests": len(rows),
            "n_errors": len(rows) - len(ok),
            "finish_reasons": {fr: sum(r["finish_reason"] == fr for r in rows)
                               for fr in sorted({str(r["finish_reason"]) for r in rows})},
            "router_models": sorted({str(r["x_router_model"]) for r in rows}),
            "router_profiles": sorted({str(r["x_router_profile"]) for r in rows}),
            "completion_tokens_median": statistics.median(comp) if comp else None,
            "completion_tokens_max": max(comp) if comp else None,
            "length_completion_tokens": sorted(r["completion_tokens"] for r in rows
                                               if r["finish_reason"] == "length" and r["completion_tokens"]),
            "total_s_median": statistics.median(r["total_s"] for r in rows),
            "ttft_s_median": statistics.median(ttft) if (ttft := [r["ttft_s"] for r in ok
                                                                   if r["ttft_s"] is not None]) else None,
        }
    return out


def parse_max_tokens(values):
    return [None if v.lower() == "none" else int(v) for v in values]


def main():
    p = argparse.ArgumentParser(description="요약 요청 출력 잘림 조건 조합 테스트")
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--models", nargs="+", default=["auto", "openai/gpt-6-luna"])
    p.add_argument("--max-tokens", nargs="+", default=["none", "16000"], help="none = 요청에서 생략")
    p.add_argument("--concurrency", type=int, nargs="+", default=[1, 2])
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--input-tokens", type=int, default=30000)
    p.add_argument("--seed", type=int, default=1234)
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--env-file")
    p.add_argument("--out")
    p.add_argument("--dry-run", action="store_true", help="호출 없이 계획과 추정 토큰만 출력")
    p.add_argument("--yes", action="store_true", help="확인 질문 없이 실행")
    a = p.parse_args()

    max_tokens_list = parse_max_tokens(a.max_tokens)
    plan = build_plan(a.models, max_tokens_list, a.concurrency, a.reps, a.seed)
    messages = build_messages(a.input_tokens, a.seed)
    input_chars = sum(len(m["content"]) for m in messages)
    n_requests = sum(i["concurrency"] for i in plan)
    print(f"조건 {len(plan) // a.reps}개 × 반복 {a.reps} = 그룹 {len(plan)}개, 요청 {n_requests}건")
    print(f"입력: 메시지 {len(messages)}개, {input_chars:,}자 (추정 {input_chars // 4:,} 토큰/요청, "
          f"합계 추정 {input_chars // 4 * n_requests:,} 입력 토큰)")
    print("출력: 요청마다 긴 요약을 요구하므로 상한까지 생성될 수 있음")
    for i, item in enumerate(plan, 1):
        print(f"  {i:>2}. {cond_key(item)} | rep {item['rep']}")
    if a.dry_run:
        return

    settings, env_path = load_settings(a.env_file)
    key = settings.get(KEY_NAME, "")
    if key in PLACEHOLDERS:
        sys.exit(f"{KEY_NAME} 가 비어 있거나 예시 값 그대로입니다: {env_path or '(.env 없음)'}")
    if not a.yes and input("실제 API 를 호출합니다. 계속할까요? [y/N] ").strip().lower() != "y":
        sys.exit("취소했습니다.")

    run_started = datetime.now()
    results = []
    for gid, item in enumerate(plan, 1):
        print(f"→ [{gid}/{len(plan)}] {cond_key(item)} | rep {item['rep']}", flush=True)
        for r in run_group(a.url, key, item, messages, a.timeout, gid):
            results.append(r)
            print(f"   slot {r['slot']}: {r['http_status']} router={r['x_router_model']} "
                  f"finish={r['finish_reason']} completion={r['completion_tokens']} "
                  f"ttft={r['ttft_s']} total={r['total_s']}" + (f" error={r['error'][:120]}" if r["error"] else ""),
                  flush=True)

    summary = summarize(results)
    print("\n조건별 요약")
    for k, s in summary.items():
        print(f"  {k}\n    요청 {s['n_requests']} / 오류 {s['n_errors']} / finish {s['finish_reasons']} / "
              f"router {s['router_models']} / completion 중앙값 {s['completion_tokens_median']} "
              f"최대 {s['completion_tokens_max']} / length 잘림 토큰 {s['length_completion_tokens']}")

    out = a.out or f"summary_matrix_{run_started:%Y%m%d_%H%M%S}.json"
    meta = {"script_version": SCRIPT_VERSION, "url": a.url, "run_started": run_started.isoformat(timespec="seconds"),
            "run_finished": datetime.now().isoformat(timespec="seconds"), "models": a.models,
            "max_tokens": max_tokens_list, "concurrency": a.concurrency, "reps": a.reps, "seed": a.seed,
            "timeout_s": a.timeout, "input_tokens_target": a.input_tokens, "input_messages": len(messages),
            "input_chars": input_chars,
            "input_sha256": hashlib.sha256(json.dumps(messages).encode()).hexdigest(),
            "system_prompt": SYSTEM_PROMPT, "final_request": FINAL_REQUEST,
            "notes": "concurrency=2 는 같은 요청 2개를 동시에 보냄. 입력은 시드 고정 합성 대화."}
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "summary": summary, "results": results}, f, ensure_ascii=False, indent=2)
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
