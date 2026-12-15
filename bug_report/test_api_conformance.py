"""api_conformance 단위 테스트. 로컬 가짜 OpenAI 호환 서버만 쓰며 실제 API 를 호출하지 않는다.

  python -m unittest bug_report/test_api_conformance.py
"""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api_conformance as ac  # noqa: E402

KEY = "sk-test-secret-key-123456"


class Fake(BaseHTTPRequestHandler):
    """model 이름이 'buggy' 면 일부러 잘못 동작한다."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj, headers=None):
        d = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._send(401, {"error": {"message": "bad key"}})
        try:
            b = json.loads(raw)
        except json.JSONDecodeError:
            return self._send(400, {"error": {"message": "bad json"}})
        if "messages" not in b:
            return self._send(400, {"error": {"message": "messages required"}})
        m = b["model"]
        if m == "flaky" and not getattr(Fake, "flaky_done", False):
            Fake.flaky_done = True
            return self._send(429, {"error": {"message": "rate limit exceeded"}})
        if m == "limited":
            return self._send(429, {"error": {"message": "rate limit exceeded"}})
        if m.startswith("no-such"):
            return self._send(404, {"error": {"message": "unknown model"}})
        buggy = m == "buggy"
        last = b["messages"][-1]
        text = last["content"] if isinstance(last["content"], str) else "image"
        cap = b.get("max_tokens") or (None if buggy else b.get("max_completion_tokens"))
        tool_calls, finish, content = None, "stop", "OK"
        tools = b.get("tools") or []
        if tools and b.get("tool_choice") != "none" and last["role"] != "tool" and (
                "날씨" in text or isinstance(b.get("tool_choice"), dict)):
            cities = ["서울", "부산"] if "부산" in text else ["서울"]
            args = "{\"city\": \"서울\"" if buggy else None
            tool_calls = [{"id": f"call_{i}", "type": "function", "function": {
                "name": "get_weather", "arguments": args or json.dumps({"city": c}, ensure_ascii=False)}}
                for i, c in enumerate(cities)]
            finish, content = "tool_calls", None
        elif last["role"] == "tool":
            content = "서울은 맑음, 3도입니다."
        elif "200까지" in text:
            content, finish = ("1\n2\n3" if cap else "\n".join(map(str, range(1, 201)))), ("length" if cap else "stop")
        elif "10까지" in text:
            content = "1\n2\n3\n4\n5\n6\n" if "7" in (b.get("stop") or []) and not buggy else "1\n2\n3\n4\n5\n6\n7\n8\n9\n10"
        elif b.get("response_format", {}).get("type") == "json_object":
            content = "{\"name\": \"철수\", \"age\": 30}"
        elif "PING" in text:
            content = "PONG"
        elif text == "image":
            content = "빨강"
        usage = {"prompt_tokens": 10, "completion_tokens": 3 if cap else 600, "total_tokens": 13}
        hdr = {"X-Router-Model": m}
        if not b.get("stream"):
            msg = {"role": "assistant", "content": content}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            return self._send(200, {"model": m, "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                                    "usage": usage}, hdr)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("X-Router-Model", m)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def w(x):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(x), x))

        def ev(o):
            w(b"data: " + json.dumps(o, ensure_ascii=False).encode() + b"\n\n")
        if tool_calls:
            for i, tc in enumerate(tool_calls):
                a = tc["function"]["arguments"]
                ev({"model": m, "choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": i, "id": tc["id"], "type": "function", "function": {"name": "get_", "arguments": a[:5]}}]}}]})
                ev({"model": m, "choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": i, "function": {"name": "weather", "arguments": a[5:]}}]}}]})
        else:
            ev({"model": m, "choices": [{"index": 0, "delta": {"content": content}}]})
        ev({"model": m, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        if not buggy:
            ev({"model": m, "choices": [], "usage": usage})
            w(b"data: [DONE]\n\n")
        w(b"")


class ConformanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.c = ac.Client(f"http://127.0.0.1:{cls.srv.server_port}/v1/chat/completions", KEY, 10)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_all_cases_pass_on_correct_server(self):
        for name, fn in ac.CASES.items():
            with self.subTest(case=name):
                v, r, detail = fn(self.c, "good")
                self.assertEqual(v, "pass", f"{name}: {detail}")

    def test_buggy_server_is_detected(self):
        expect_fail = ["max_completion_tokens", "stream_basic", "tool_nonstream", "tool_stream", "stop_sequence"]
        for name in expect_fail:
            with self.subTest(case=name):
                v, r, detail = ac.CASES[name](self.c, "buggy")
                self.assertEqual(v, "fail", f"{name}: {detail}")

    def test_stream_tool_call_assembly(self):
        r = self.c.call({"model": "good", "stream": True, "tools": [ac.WEATHER_TOOL],
                         "messages": ac.msgs("서울과 부산 날씨")})
        self.assertEqual([t["name"] for t in r["tool_calls"]], ["get_weather", "get_weather"])
        self.assertEqual([json.loads(t["arguments"])["city"] for t in r["tool_calls"]], ["서울", "부산"])
        self.assertEqual([t["id"] for t in r["tool_calls"]], ["call_0", "call_1"])
        self.assertTrue(r["saw_done"])

    def test_error_cases_and_key_redaction(self):
        res = ac.error_cases(self.c)
        self.assertEqual({e["case"]: e["verdict"] for e in res},
                         {"err_invalid_model": "pass", "err_bad_key": "pass", "err_no_messages": "pass",
                          "err_malformed_json": "pass"})
        self.assertNotIn(KEY, json.dumps(res, ensure_ascii=False))

    def test_report_groups_by_router_model(self):
        rows = [{"case": "tool_stream", "router_model": "a/x", "verdict": "pass"},
                {"case": "tool_stream", "router_model": "b/y", "verdict": "fail"},
                {"case": "tool_stream", "router_model": "b/y", "verdict": "fail"},
                {"case": "tool_stream", "router_model": "c/z", "verdict": "warn"}]
        text = ac.report(rows, ["tool_stream"])
        self.assertIn("tool_stream            1/2/1/0", text)
        self.assertIn("fail:b/y×2", text)
        self.assertIn("warn:c/z×1", text)
        self.assertIn("라우팅 분포: b/y×2", text)

    def test_429_is_retried_and_never_counted_as_fail(self):
        c = ac.Client(self.c.url, KEY, 10, retries=2, backoff=0.01)
        r = c.call({"model": "flaky", "max_tokens": 10, "messages": ac.msgs("OK 라고만 답해.")})
        self.assertEqual((r["status"], r["retries"]), (200, 1))
        for name in ("vision", "developer_role", "tool_no_properties", "json_mode"):
            with self.subTest(case=name):
                v, r, _ = ac.CASES[name](c, "limited")
                self.assertEqual((v, r["status"], r["retries"]), ("error", 429, 2))

    def test_red_png_is_valid(self):
        png = ac._red_png()
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn(b"IEND", png)


if __name__ == "__main__":
    unittest.main()
