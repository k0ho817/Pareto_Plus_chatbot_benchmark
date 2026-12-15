#!/usr/bin/env python3
"""
VS Code(Copilot Chat) ↔ Pareto Plus 사이에 넣는 기록용 로컬 리버스 프록시 (표준 라이브러리만 사용)

요청은 경로 그대로 업스트림(기본 https://pareto-plus.ai)으로 넘기고, 응답(SSE 스트림 포함)은
받는 즉시 그대로 VS Code 로 전달한다. 그러면서 요청마다 한 줄씩 CSV 에 남긴다.

  기록: 요청 max_tokens / max_completion_tokens, 메시지 수, tool 수, 첫 system 메시지 앞부분,
        응답 X-Request-Id / X-Router-Model / X-Router-Profile, 응답 model, finish_reason,
        usage, TTFB, TTFT, 전체 시간, 시작 시점 동시 진행 요청 수, 클라이언트 중단 여부, 오류
  기록하지 않음: Authorization 헤더(API 키). 오류 본문에 키가 섞여 오면 *** 로 가린다.

사용법
  python pareto_logging_proxy.py                       # 127.0.0.1:8787 에서 대기
  python pareto_logging_proxy.py --model openai/gpt-6-luna --label B-luna   # 모델 고정 A/B

  VS Code 에서 Pareto Plus 엔드포인트 주소의 앞부분만 바꾼다.
    https://pareto-plus.ai/clients/vscode/v1/chat/completions
    → http://127.0.0.1:8787/clients/vscode/v1/chat/completions

결과: proxy_log_<시각>.csv (--csv 로 경로 지정 가능). 요청이 끝날 때마다 한 줄씩 추가·flush 한다.
"""
import argparse
import csv
import http.client
import json
import os
import ssl
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_UPSTREAM = "https://pareto-plus.ai"

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "transfer-encoding", "upgrade", "content-length", "host", "accept-encoding",
}
ROUTER_HEADERS = {"x-request-id": "x_request_id", "x-router-model": "x_router_model",
                  "x-router-profile": "x_router_profile"}

FIELDS = [
    "seq", "label", "started_at", "method", "path",
    "requested_model", "sent_model", "stream", "max_tokens", "max_completion_tokens",
    "n_messages", "n_tools", "request_bytes", "system_prefix",
    "status", "x_request_id", "x_router_model", "x_router_profile", "response_model",
    "finish_reason", "tool_calls", "prompt_tokens", "completion_tokens", "total_tokens",
    "ttfb_s", "ttft_s", "total_s", "concurrent_at_start", "client_disconnected", "error",
]


def one_line(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def content_text(content):
    """OpenAI 메시지 content(문자열 또는 파트 배열)에서 텍스트만 뽑는다."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def summarize_request(body, system_chars):
    """요청 JSON 에서 기록할 값을 뽑는다. JSON 이 아니면 빈 dict."""
    try:
        data = json.loads(body) if body else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    msgs = data.get("messages") if isinstance(data.get("messages"), list) else []
    system = next((m for m in msgs if isinstance(m, dict) and m.get("role") in ("system", "developer")), None)
    tools = data.get("tools")
    return {
        "requested_model": data.get("model"),
        "stream": data.get("stream"),
        "max_tokens": data.get("max_tokens"),
        "max_completion_tokens": data.get("max_completion_tokens"),
        "n_messages": len(msgs),
        "n_tools": len(tools) if isinstance(tools, list) else 0,
        "system_prefix": one_line(content_text(system.get("content")), system_chars)
        if system and system_chars > 0 else "",
    }


class ResponseTracker:
    """SSE 또는 JSON 응답을 관찰해 model / finish_reason / usage / TTFT 를 채운다."""

    def __init__(self, rec, t0):
        self.rec, self.t0, self.buf, self.finish = rec, t0, b"", []
        self.tools = {}  # (choice index, tool_call index) → 함수 이름 (인자는 기록하지 않음)

    def _chunk(self, obj):
        if not isinstance(obj, dict):
            return
        if obj.get("model"):
            self.rec["response_model"] = obj["model"]
        for ch in obj.get("choices") or []:
            delta = ch.get("delta") or ch.get("message") or {}
            produced = any(delta.get(k) for k in ("content", "tool_calls", "reasoning_content", "reasoning"))
            if produced and self.rec["ttft_s"] is None:
                self.rec["ttft_s"] = round(time.monotonic() - self.t0, 3)
            for i, tc in enumerate(delta.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                name = (tc.get("function") or {}).get("name")
                if name:
                    key = (ch.get("index", 0), tc.get("index", i))
                    self.tools[key] = self.tools.get(key, "") + name  # 스트림에서 이름이 나뉘어 올 수 있음
            fr = ch.get("finish_reason")
            if fr and fr not in self.finish:
                self.finish.append(fr)
        usage = obj.get("usage")
        if isinstance(usage, dict):
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if usage.get(k) is not None:
                    self.rec[k] = usage[k]

    def feed_sse(self, data):
        self.buf += data
        *lines, self.buf = self.buf.split(b"\n")
        for raw in lines:
            line = raw.strip()
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                continue
            try:
                self._chunk(json.loads(payload))
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

    def feed_json(self, body):
        try:
            self._chunk(json.loads(body))
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass

    def close(self):
        if self.buf:
            self.feed_sse(b"\n")
        self.rec["finish_reason"] = "|".join(self.finish) or None
        self.rec["tool_calls"] = ",".join(self.tools[k] for k in sorted(self.tools)) or None


class CsvLog:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        new = not os.path.exists(path) or os.path.getsize(path) == 0
        self.f = open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8")
        self.w = csv.DictWriter(self.f, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            self.w.writeheader()
            self.f.flush()

    def write(self, rec):
        with self.lock:
            self.w.writerow({k: ("" if rec.get(k) is None else rec.get(k)) for k in FIELDS})
            self.f.flush()

    def close(self):
        self.f.close()


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "pareto-logging-proxy"
    cfg = None  # make_server 에서 설정

    def log_message(self, fmt, *args):  # 기본 접근 로그는 끄고 요약 한 줄만 출력
        pass

    def log_error(self, fmt, *args):  # 잘못된 요청(예: https 로 접속)은 알린다
        msg = fmt % args
        hint = ""
        if "Bad " in msg and "\\x" in msg:  # 요청 줄이 바이너리 → TLS ClientHello 로 추정
            hint = "  ← TLS(https) 접속 시도입니다. 클라이언트 주소를 http:// 로 바꾸세요."
        print(f"[프록시 오류] {self.client_address[0]}: {msg[:120]}{hint}", flush=True)

    def do_GET(self):
        self._proxy()

    def do_POST(self):
        self._proxy()

    def do_PUT(self):
        self._proxy()

    def do_DELETE(self):
        self._proxy()

    def _proxy(self):
        cfg, t0 = self.cfg, time.monotonic()
        with cfg["lock"]:
            cfg["seq"] += 1
            seq = cfg["seq"]
            concurrent = cfg["active"]
            cfg["active"] += 1
        rec = {k: None for k in FIELDS}
        rec.update(seq=seq, label=cfg["label"], started_at=datetime.now().isoformat(timespec="milliseconds"),
                   method=self.command, path=self.path, concurrent_at_start=concurrent,
                   client_disconnected=False)
        auth = self.headers.get("Authorization", "")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            rec["request_bytes"] = len(body)
            rec.update(summarize_request(body, cfg["system_chars"]))
            print(f"→ #{seq} 시작 {rec['started_at'][11:]} msgs={rec['n_messages']} "
                  f"max_tokens={rec['max_tokens'] or rec['max_completion_tokens']} concurrent={concurrent}",
                  flush=True)
            rec["sent_model"] = rec["requested_model"]
            if cfg["model"] and rec["requested_model"] is not None:
                data = json.loads(body)
                data["model"] = cfg["model"]
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                rec["sent_model"] = cfg["model"]
            self._forward(body, rec, t0, auth)
        except Exception as e:  # 업스트림 연결 실패 등: 기록하고 502 로 알린다
            rec["error"] = self._redact(f"{type(e).__name__}: {e}", auth)
            if rec["status"] is None:
                rec["status"] = 502
                self._send_error_json(502, rec["error"])
        finally:
            rec["total_s"] = round(time.monotonic() - t0, 3)
            with cfg["lock"]:
                cfg["active"] -= 1
            cfg["log"].write(rec)
            self._print(rec)

    def _forward(self, body, rec, t0, auth):
        up = self.cfg["upstream"]
        conn_cls = http.client.HTTPSConnection if up.scheme == "https" else http.client.HTTPConnection
        kwargs = {"timeout": self.cfg["timeout"]}
        if up.scheme == "https":
            kwargs["context"] = ssl.create_default_context()
        conn = conn_cls(up.netloc, **kwargs)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["Accept-Encoding"] = "identity"  # SSE 를 읽을 수 있도록 압축 없이 받는다
        headers["Content-Length"] = str(len(body))
        try:
            conn.request(self.command, up.path.rstrip("/") + self.path, body=body, headers=headers)
            resp = conn.getresponse()
            rec["ttfb_s"] = round(time.monotonic() - t0, 3)
            rec["status"] = resp.status
            for h, field in ROUTER_HEADERS.items():
                rec[field] = resp.getheader(h)
            ctype = (resp.getheader("Content-Type") or "").lower()
            encoding = (resp.getheader("Content-Encoding") or "identity").lower()
            tracker = ResponseTracker(rec, t0)

            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_BY_HOP:
                    self.send_header(k, v)

            if "text/event-stream" in ctype:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    while True:
                        data = resp.read1(65536)
                        if not data:
                            break
                        if encoding == "identity":
                            tracker.feed_sse(data)
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    rec["client_disconnected"] = True  # VS Code 가 요청을 취소함
                    self.close_connection = True
            else:
                data = resp.read()
                if encoding == "identity":
                    tracker.feed_json(data)
                if resp.status >= 400:
                    rec["error"] = self._redact(one_line(data.decode("utf-8", "replace"), 300), auth)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    rec["client_disconnected"] = True
                    self.close_connection = True
            if encoding != "identity":
                rec["error"] = f"응답이 {encoding} 로 압축되어 내용을 해석하지 못함 (전달은 정상)"
            tracker.close()
        finally:
            conn.close()

    def _send_error_json(self, code, msg):
        data = json.dumps({"error": {"message": f"logging proxy: {msg}", "type": "proxy_error"}}).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    @staticmethod
    def _redact(text, auth):
        token = auth.split(" ", 1)[-1].strip() if auth else ""
        return text.replace(token, "***") if len(token) >= 8 else text

    @staticmethod
    def _print(r):
        print(f"#{r['seq']} {r['method']} {r['path']} {r['status']} "
              f"max_tokens={r['max_tokens'] or r['max_completion_tokens']} msgs={r['n_messages']} "
              f"router={r['x_router_model']} finish={r['finish_reason']} "
              + (f"tools={r['tool_calls']} " if r["tool_calls"] else "")
              + f"usage={r['prompt_tokens']}/{r['completion_tokens']} ttft={r['ttft_s']} total={r['total_s']} "
              f"concurrent={r['concurrent_at_start']}"
              + (" [client 중단]" if r["client_disconnected"] else "")
              + (f" error={r['error']}" if r["error"] else ""), flush=True)


def make_server(host, port, upstream, csv_path, model=None, label="", system_chars=120, timeout=600):
    log = CsvLog(csv_path)
    handler = type("Handler", (ProxyHandler,), {})
    handler.cfg = {"upstream": urllib.parse.urlsplit(upstream), "log": log, "model": model, "label": label,
                   "system_chars": system_chars, "timeout": timeout, "lock": threading.Lock(),
                   "seq": 0, "active": 0}
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server, log


def main():
    p = argparse.ArgumentParser(description="Pareto Plus 기록용 로컬 리버스 프록시")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--host", default="127.0.0.1", help="기본 127.0.0.1 (외부에 열지 않음)")
    p.add_argument("--upstream", default=DEFAULT_UPSTREAM)
    p.add_argument("--csv", help="기본: proxy_log_<시각>.csv")
    p.add_argument("--model", help="요청 본문의 model 을 이 값으로 바꿔 보낸다 (A/B 비교용)")
    p.add_argument("--label", default="", help="CSV label 열에 넣을 실행 이름 (예: A-auto)")
    p.add_argument("--system-chars", type=int, default=120, help="기록할 system 메시지 앞부분 글자 수 (0=기록 안 함)")
    p.add_argument("--timeout", type=int, default=600, help="업스트림 읽기 타임아웃(초)")
    a = p.parse_args()

    csv_path = a.csv or f"proxy_log_{datetime.now():%Y%m%d_%H%M%S}.csv"
    server, log = make_server(a.host, a.port, a.upstream, csv_path, a.model, a.label, a.system_chars, a.timeout)
    print(f"프록시: http://{a.host}:{a.port}  →  {a.upstream}")
    print(f"모델 덮어쓰기: {a.model or '(없음, 요청 그대로)'}  /  label: {a.label or '(없음)'}")
    print(f"CSV: {os.path.abspath(csv_path)}   (Ctrl+C 로 종료)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        log.close()
        print("종료")


if __name__ == "__main__":
    sys.exit(main())
