#!/usr/bin/env python3
"""
Pareto Plus 출력 잘림 검증 스크립트 (표준 라이브러리만 사용, 설치 불필요)

같은 프롬프트를 max_tokens 값을 바꿔 가며 스트리밍으로 호출하고,
요청마다 아래 값을 기록한다.
  - HTTP 상태, 실제 응답 모델, finish_reason
  - completion_tokens / prompt_tokens (stream_options.include_usage)
  - TTFT(첫 토큰까지 시간), 전체 시간, 초당 토큰
  - 응답 헤더 중 x- 로 시작하는 것 (요청 ID, 라우팅 정보 등)

판정
  - 요청한 max_tokens 보다 훨씬 작은 같은 값(예: 약 2,048)에서 매번
    finish_reason=length 로 끝나면 → 서버 쪽 출력 상한이 적용된 것
  - max_tokens 근처까지 생성되면 → 서버 출력 상한 문제 아님

사용법
  .env 를 자동으로 읽는다 (현재 폴더 → 스크립트 폴더 순서로 찾음).
    PARETO_PLUS_API_KEY=발급받은_키
    PARETO_PLUS_MODEL=auto
  이미 설정된 환경 변수가 있으면 그것이 .env 보다 우선한다.

  python pareto_truncation_test.py
  python pareto_truncation_test.py --env-file ../.env
  python pareto_truncation_test.py --max-tokens 1000 2500 4000 8000 16000
  python pareto_truncation_test.py --model openai/gpt-6-luna   # .env 의 모델 대신 이 모델로 비교
  python truncation_test.py --max-tokens none                  # max_tokens 생략 (Copilot 과 같은 조건)

결과는 화면 표와 함께 pareto_test_<시각>.json 으로 저장된다. 키는 저장하지 않는다.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

DEFAULT_URL = "https://pareto-plus.ai/clients/vscode/v1/chat/completions"
PROMPT = "1부터 5000까지 숫자를 한 줄에 하나씩, 다른 말 없이 써줘."


KEY_NAME = "PARETO_PLUS_API_KEY"
MODEL_NAME = "PARETO_PLUS_MODEL"
PLACEHOLDERS = {"", "your_api_key_here"}


def load_env_file(path):
    """KEY=VALUE 형식의 .env 를 읽어 dict 로 돌려준다 (export 접두어, 따옴표, 주석 처리)."""
    values = {}
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            elif " #" in v:
                v = v.split(" #", 1)[0].strip()
            values[k] = v
    return values


def load_settings(env_file):
    """.env 값을 읽고, 이미 설정된 환경 변수로 덮어쓴다. (설정 dict, .env 경로) 를 돌려준다."""
    if env_file:
        candidates = [env_file]
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = [os.path.join(os.getcwd(), ".env"), os.path.join(here, ".env")]
    path = next((c for c in candidates if os.path.isfile(c)), None)
    if env_file and not path:
        sys.exit(f".env 파일이 없습니다: {env_file}")
    settings = load_env_file(path) if path else {}
    for n in (KEY_NAME, MODEL_NAME):
        if os.environ.get(n):
            settings[n] = os.environ[n]
    return settings, path


def run_once(url, key, model, max_tokens, timeout):
    body = {
        "model": model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": PROMPT}],
    }
    if max_tokens is not None:  # None 이면 키 자체를 보내지 않는다
        body["max_tokens"] = max_tokens
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    rec = {
        "requested_max_tokens": max_tokens,
        "requested_model": model,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "http_status": None,
        "response_model": None,
        "finish_reason": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "ttft_s": None,
        "total_s": None,
        "tokens_per_s": None,
        "output_chars": 0,
        "x_headers": {},
        "error": None,
    }
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rec["http_status"] = resp.status
            rec["x_headers"] = {k: v for k, v in resp.headers.items() if k.lower().startswith("x-")}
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
                usage = chunk.get("usage")
                if usage:
                    rec["prompt_tokens"] = usage.get("prompt_tokens")
                    rec["completion_tokens"] = usage.get("completion_tokens")
    except urllib.error.HTTPError as e:
        rec["http_status"] = e.code
        rec["error"] = e.read().decode("utf-8", "replace")[:500]
    except Exception as e:  # 타임아웃, 연결 끊김 등
        rec["error"] = f"{type(e).__name__}: {e}"
    rec["total_s"] = round(time.monotonic() - t0, 3)
    if rec["completion_tokens"] and rec["ttft_s"] is not None:
        gen = rec["total_s"] - rec["ttft_s"]
        if gen > 0:
            rec["tokens_per_s"] = round(rec["completion_tokens"] / gen, 1)
    return rec


def main():
    p = argparse.ArgumentParser(description="Pareto Plus 출력 잘림 검증")
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--model", help=f"기본: .env 의 {MODEL_NAME}, 없으면 auto")
    p.add_argument("--max-tokens", nargs="+", default=["1000", "2500", "8000"],
                   help="정수 또는 none(요청에서 max_tokens 생략)")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--env-file", help=".env 경로 (기본: 현재 폴더 → 스크립트 폴더)")
    a = p.parse_args()
    a.max_tokens = [None if str(v).lower() == "none" else int(v) for v in a.max_tokens]

    settings, env_path = load_settings(a.env_file)
    key = settings.get(KEY_NAME, "")
    if key in PLACEHOLDERS:
        where = env_path or "현재 폴더와 스크립트 폴더 (.env 없음)"
        sys.exit(f"{KEY_NAME} 가 비어 있거나 예시 값 그대로입니다: {where}\n"
                 f"Pareto Plus 마이페이지에서 발급한 키를 .env 에 넣어 주세요.")
    a.model = a.model or settings.get(MODEL_NAME) or "auto"
    print(f".env: {env_path or '(없음, 환경 변수 사용)'}")
    print(f"API 키: ...{key[-4:]}  /  모델: {a.model}")

    results = []
    for mt in a.max_tokens:
        print(f"→ max_tokens={mt} 요청 중...", flush=True)
        results.append(run_once(a.url, key, a.model, mt, a.timeout))

    cols = ["requested_max_tokens", "http_status", "response_model", "finish_reason",
            "completion_tokens", "ttft_s", "total_s", "tokens_per_s"]
    print()
    print(" | ".join(cols))
    for r in results:
        print(" | ".join(str(r[c]) for c in cols))
        if r["error"]:
            print(f"   error: {r['error']}")

    capped = [r["completion_tokens"] for r in results
              if r["finish_reason"] == "length" and r["completion_tokens"]
              and r["requested_max_tokens"] is not None
              and r["completion_tokens"] < r["requested_max_tokens"] * 0.9]
    for r in results:
        if r["requested_max_tokens"] is None and r["finish_reason"] == "length":
            print(f"max_tokens 생략 요청이 {r['completion_tokens']} 토큰에서 length 로 끝남 "
                  f"(라우팅: {r['x_headers'].get('X-Router-Model') or r['x_headers'].get('x-router-model')}) "
                  f"→ 이 값이 기본 출력 상한일 가능성")
    print()
    if capped:
        print(f"판정: 요청한 max_tokens 보다 작은 값에서 잘림 → 서버 쪽 출력 상한 의심 (잘린 토큰 수: {capped})")
    elif any(r["requested_max_tokens"] is not None for r in results):
        print("판정: 요청한 max_tokens 이전에 잘린 사례 없음 → 서버 출력 상한 문제 아님")

    out = f"pareto_test_{datetime.now():%Y%m%d_%H%M%S}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"url": a.url, "prompt": PROMPT, "results": results}, f, ensure_ascii=False, indent=2)
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
