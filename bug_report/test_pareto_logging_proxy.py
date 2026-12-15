"""pareto_logging_proxy 단위 테스트. 실제 API 대신 로컬 가짜 업스트림을 띄워 검증한다 (네트워크 호출 없음).

  python -m unittest bug_report/test_pareto_logging_proxy.py
"""
import csv
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pareto_logging_proxy as proxy  # noqa: E402

KEY = "sk-test-secret-key-123456"
SSE_EVENTS = [
    {"model": "openai/gpt-6-luna", "choices": [{"delta": {"role": "assistant"}}]},
    {"model": "openai/gpt-6-luna", "choices": [{"delta": {"content": "요약"}}]},
    {"model": "openai/gpt-6-luna", "choices": [{"delta": {"content": " 중"}, "finish_reason": "length"}]},
    {"model": "openai/gpt-6-luna", "choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 4096,
                                                             "total_tokens": 4996}},
]
SSE_BODY = b"".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n" for e in SSE_EVENTS)
SSE_BODY += b"data: [DONE]\n\n"


class FakeUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    received = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeUpstream.received.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
        if body.get("model") == "rate-limited":
            data = json.dumps({"error": {"message": f"rate limited for key {KEY}"}}).encode()
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("X-Request-Id", "req_abc")
        self.send_header("X-Router-Model", "openai/gpt-6-luna")
        self.send_header("X-Router-Profile", "balanced")
        if body.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i in range(0, len(SSE_BODY), 37):  # 이벤트 경계와 무관하게 잘라 보낸다
                part = SSE_BODY[i:i + 37]
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        else:
            data = json.dumps({"model": "openai/gpt-6-luna",
                               "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}}).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


def chat_body(model="auto", stream=True, max_tokens=4096):
    return {"model": model, "stream": stream, "max_tokens": max_tokens,
            "tools": [{"type": "function", "function": {"name": "x"}}],
            "messages": [{"role": "system", "content": "You are an expert at summarizing\nchat histories."},
                         {"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]}


class ProxyTest(unittest.TestCase):
    def setUp(self):
        FakeUpstream.received = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.csv_path = os.path.join(self.tmp.name, "log.csv")
        self.servers = []

    def tearDown(self):
        for s, log in self.servers:
            s.shutdown()
            s.server_close()
            log.close()
        self.up.shutdown()
        self.up.server_close()
        self.tmp.cleanup()

    def start_proxy(self, **kw):
        server, log = proxy.make_server("127.0.0.1", 0, f"http://127.0.0.1:{self.up.server_port}",
                                        self.csv_path, **kw)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append((server, log))
        return server.server_port

    def post(self, port, body):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/clients/vscode/v1/chat/completions", body=json.dumps(body),
                     headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def rows(self, n=1):
        # CSV 는 응답을 다 보낸 뒤 기록되므로, 클라이언트가 응답을 받은 직후엔 아직 없을 수 있다
        import time
        deadline = time.monotonic() + 5
        while True:
            with open(self.csv_path, encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            if len(rows) >= n or time.monotonic() > deadline:
                return rows
            time.sleep(0.02)

    def test_sse_passthrough_and_record(self):
        port = self.start_proxy(label="A-auto")
        resp, data = self.post(port, chat_body())
        self.assertEqual(resp.status, 200)
        self.assertEqual(data, SSE_BODY)  # 스트림 바이트가 그대로 전달됨
        self.assertEqual(resp.getheader("X-Router-Model"), "openai/gpt-6-luna")
        self.assertEqual(FakeUpstream.received[0]["path"], "/clients/vscode/v1/chat/completions")
        self.assertEqual(FakeUpstream.received[0]["auth"], f"Bearer {KEY}")

        (r,) = self.rows()
        self.assertEqual(r["label"], "A-auto")
        self.assertEqual(r["max_tokens"], "4096")
        self.assertEqual(r["n_messages"], "3")
        self.assertEqual(r["n_tools"], "1")
        self.assertEqual(r["system_prefix"], "You are an expert at summarizing chat histories.")
        self.assertEqual(r["x_request_id"], "req_abc")
        self.assertEqual(r["x_router_model"], "openai/gpt-6-luna")
        self.assertEqual(r["x_router_profile"], "balanced")
        self.assertEqual(r["finish_reason"], "length")
        self.assertEqual((r["prompt_tokens"], r["completion_tokens"]), ("900", "4096"))
        self.assertNotEqual(r["ttft_s"], "")
        self.assertEqual(r["sent_model"], "auto")

    def test_model_override(self):
        port = self.start_proxy(model="openai/gpt-6-luna")
        self.post(port, chat_body(stream=False))
        self.assertEqual(FakeUpstream.received[0]["body"]["model"], "openai/gpt-6-luna")
        (r,) = self.rows()
        self.assertEqual((r["requested_model"], r["sent_model"]), ("auto", "openai/gpt-6-luna"))
        self.assertEqual(r["finish_reason"], "stop")
        self.assertEqual(r["total_tokens"], "11")

    def test_error_passthrough_and_no_key_in_csv(self):
        port = self.start_proxy()
        resp, data = self.post(port, chat_body(model="rate-limited"))
        self.assertEqual(resp.status, 429)
        self.assertIn(KEY.encode(), data)  # 클라이언트에는 원본 그대로
        (r,) = self.rows()
        self.assertEqual(r["status"], "429")
        self.assertIn("rate limited", r["error"])
        with open(self.csv_path, encoding="utf-8-sig") as f:
            self.assertNotIn(KEY, f.read())

    def test_upstream_down_returns_502(self):
        server, log = proxy.make_server("127.0.0.1", 0, "http://127.0.0.1:1", self.csv_path)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append((server, log))
        resp, _ = self.post(server.server_port, chat_body())
        self.assertEqual(resp.status, 502)
        (r,) = self.rows()
        self.assertEqual(r["status"], "502")
        self.assertIn("ConnectionRefusedError", r["error"])

    def test_tls_handshake_prints_hint(self):
        import contextlib
        import io
        import socket
        import ssl
        port = self.start_proxy()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                with self.assertRaises((ssl.SSLError, OSError)):
                    ctx.wrap_socket(sock, server_hostname="127.0.0.1")
            import time
            time.sleep(0.3)
        self.assertIn("http://", out.getvalue())

    def test_tool_call_names_from_stream(self):
        def ev(tcs, fr=None):
            return b"data: " + json.dumps({"choices": [{"index": 0, "delta": {"tool_calls": tcs},
                                                        "finish_reason": fr}]}).encode() + b"\n\n"
        rec = {k: None for k in proxy.FIELDS}
        t = proxy.ResponseTracker(rec, 0)
        stream = (ev([{"index": 0, "id": "a", "function": {"name": "list_", "arguments": ""}}])
                  + ev([{"index": 0, "function": {"name": "dir", "arguments": "{\"path\":"}}])
                  + ev([{"index": 1, "id": "b", "function": {"name": "run_in_terminal",
                                                             "arguments": "{\"command\":\"git log\"}"}}])
                  + ev([{"index": 1, "function": {"arguments": "}"}}], "tool_calls"))
        for i in range(0, len(stream), 13):
            t.feed_sse(stream[i:i + 13])
        t.close()
        self.assertEqual(rec["tool_calls"], "list_dir,run_in_terminal")
        self.assertEqual(rec["finish_reason"], "tool_calls")
        self.assertNotIn("git log", json.dumps(rec))  # 인자는 기록하지 않음

    def test_tool_call_names_from_json(self):
        rec = {k: None for k in proxy.FIELDS}
        t = proxy.ResponseTracker(rec, 0)
        t.feed_json(json.dumps({"choices": [{"message": {"tool_calls": [
            {"id": "a", "function": {"name": "read_file", "arguments": "{}"}},
            {"id": "b", "function": {"name": "read_file", "arguments": "{}"}}]}, "finish_reason": "tool_calls"}]}))
        t.close()
        self.assertEqual(rec["tool_calls"], "read_file,read_file")

    def test_system_prefix_disabled_and_truncated(self):
        s = proxy.summarize_request(json.dumps(chat_body()).encode(), 0)
        self.assertEqual(s["system_prefix"], "")
        s = proxy.summarize_request(json.dumps(chat_body()).encode(), 10)
        self.assertEqual(s["system_prefix"], "You are an…")
        self.assertEqual(proxy.summarize_request(b"not json", 10), {})


if __name__ == "__main__":
    unittest.main()
