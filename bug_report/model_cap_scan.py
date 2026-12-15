#!/usr/bin/env python3
"""
모델을 하나씩 지정해 max_tokens 를 생략한 요청을 보내고, 기본 출력 상한에 걸려 잘리는 모델을 찾는다
(표준 라이브러리만 사용)

- 프롬프트는 truncation_test.py 와 같다 (긴 출력 유도). 요청에 max_tokens 키를 넣지 않는다 (Copilot 과 같음).
- 비용을 줄이려고 출력이 --stop-chars 글자를 넘으면 스트림을 끊고 "threshold_reached" 로 기록한다.
  기본 16000자는 haiku-5-5 기준 약 9,400 토큰이다 (4,096 토큰 ≈ 6,929자 실측). 따라서 4,096·8,192 상한은
  잡아내고, 그보다 큰 상한은 "약 9천 토큰 이상 또는 상한 없음"으로만 판단한다.
- 판정: finish_reason=length 이고 threshold 전에 끝났으면 "capped" (completion_tokens 가 상한 후보).

  python model_cap_scan.py --dry-run                 # 호출 없이 대상 모델만 출력
  python model_cap_scan.py --models anthropic/claude-haiku-5-5 openai/gpt-6-luna
  python model_cap_scan.py --workers 4 --yes

결과: model_cap_scan_<시각>.json. API 키는 저장하지 않는다.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from truncation_test import DEFAULT_URL, KEY_NAME, PLACEHOLDERS, PROMPT, load_settings  # noqa: E402


def list_models(url, key, timeout=30):
    models_url = url.rsplit("/chat/completions", 1)[0] + "/models"
    req = urllib.request.Request(models_url, headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    items = data.get("data", data) if isinstance(data, dict) else data
    ids = [m["id"] if isinstance(m, dict) else m for m in items]
    return [i for i in ids if not i.startswith("auto")]


def probe(url, key, model, stop_chars, timeout):
    body = {"model": model, "stream": True, "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": PROMPT}]}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "Accept": "text/event-stream"})
    rec = {"model": model, "started_at": datetime.now().isoformat(timespec="seconds"), "http_status": None,
           "x_router_model": None, "x_router_mode": None, "x_request_id": None, "response_model": None,
           "finish_reason": None, "completion_tokens": None, "output_chars": 0, "threshold_reached": False,
           "ttft_s": None, "total_s": None, "verdict": None, "error": None}
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rec["http_status"] = resp.status
            rec["x_router_model"] = resp.headers.get("X-Router-Model")
            rec["x_router_mode"] = resp.headers.get("X-Router-Mode")
            rec["x_request_id"] = resp.headers.get("X-Request-Id")
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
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
                if (chunk.get("usage") or {}).get("completion_tokens") is not None:
                    rec["completion_tokens"] = chunk["usage"]["completion_tokens"]
                if rec["output_chars"] > stop_chars and rec["finish_reason"] is None:
                    rec["threshold_reached"] = True  # 비용 절감을 위해 여기서 끊는다
                    break
    except urllib.error.HTTPError as e:
        rec["http_status"] = e.code
        rec["error"] = e.read().decode("utf-8", "replace")[:300].replace(key, "***")
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}".replace(key, "***")
    rec["total_s"] = round(time.monotonic() - t0, 2)
    rec["verdict"] = verdict(rec)
    return rec


def verdict(r):
    if r["error"] or (r["http_status"] or 0) >= 400:
        return "error"
    if r["threshold_reached"]:
        return "no_cap_below_threshold"
    if r["finish_reason"] == "length":
        return "capped"
    if r["finish_reason"] == "stop":
        return "finished"  # 상한 전에 스스로 끝냄 (출력이 짧았던 경우 포함)
    return "unknown"


def main():
    p = argparse.ArgumentParser(description="max_tokens 생략 시 모델별 기본 출력 상한 스캔")
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--models", nargs="+", help="기본: /models 목록에서 auto 계열을 뺀 전부")
    p.add_argument("--exclude", nargs="+", default=[])
    p.add_argument("--stop-chars", type=int, default=16000)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--timeout", type=int, default=240)
    p.add_argument("--env-file")
    p.add_argument("--out")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", action="store_true")
    a = p.parse_args()

    settings, env_path = load_settings(a.env_file)
    key = settings.get(KEY_NAME, "")
    if key in PLACEHOLDERS:
        sys.exit(f"{KEY_NAME} 가 비어 있거나 예시 값 그대로입니다: {env_path or '(.env 없음)'}")
    models = [m for m in (a.models or list_models(a.url, key)) if m not in a.exclude]
    print(f"대상 모델 {len(models)}개 (요청당 출력 최대 약 {a.stop_chars:,}자에서 중단, 동시 {a.workers}개)")
    for m in models:
        print(f"  {m}")
    if a.dry_run:
        return
    if not a.yes and input("실제 API 를 호출합니다. 계속할까요? [y/N] ").strip().lower() != "y":
        sys.exit("취소했습니다.")

    started = datetime.now()

    def run(m):
        r = probe(a.url, key, m, a.stop_chars, a.timeout)
        print(f"  {r['verdict']:<24} {m:<34} router={r['x_router_model']} finish={r['finish_reason']} "
              f"completion={r['completion_tokens']} chars={r['output_chars']} total={r['total_s']}s"
              + (f" error={r['error'][:100]}" if r["error"] else ""), flush=True)
        return r

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        results = list(ex.map(run, models))

    capped = [r for r in results if r["verdict"] == "capped"]
    print(f"\n잘림(capped) {len(capped)}개:")
    for r in sorted(capped, key=lambda r: r["model"]):
        print(f"  {r['model']}: completion_tokens={r['completion_tokens']} ({r['output_chars']}자)")
    out = a.out or f"model_cap_scan_{started:%Y%m%d_%H%M%S}.json"
    meta = {"url": a.url, "prompt": PROMPT, "max_tokens": "omitted", "stop_chars": a.stop_chars,
            "workers": a.workers, "run_started": started.isoformat(timespec="seconds"),
            "run_finished": datetime.now().isoformat(timespec="seconds"), "repetitions": 1}
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "results": results}, f, ensure_ascii=False, indent=2)
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
