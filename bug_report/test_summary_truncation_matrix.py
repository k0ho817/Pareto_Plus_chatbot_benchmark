"""summary_truncation_matrix 단위 테스트. 로컬 가짜 서버만 쓰며 실제 API 를 호출하지 않는다.

  python -m unittest bug_report/test_summary_truncation_matrix.py
"""
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import summary_truncation_matrix as m  # noqa: E402

KEY = "sk-test-secret-key-123456"


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    bodies, active, peak, lock = [], 0, 0, threading.Lock()

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with Fake.lock:
            Fake.bodies.append(body)
            Fake.active += 1
            Fake.peak = max(Fake.peak, Fake.active)
        time.sleep(0.2)  # 동시 요청이 겹치는지 보기 위해
        if body["model"] == "bad":
            data = json.dumps({"error": f"invalid key {KEY}"}).encode()
            self.send_response(401)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif body["model"] == "cut":  # [DONE]·finish_reason 없이 끊긴 스트림
            data = b'data: {"choices":[{"delta":{"content":"half"}}]}\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            capped = "max_tokens" not in body
            events = [{"model": "openai/gpt-6-luna", "choices": [{"delta": {"content": "요약 "}}]},
                      {"choices": [{"delta": {}, "finish_reason": "length" if capped else "stop"}]},
                      {"choices": [], "usage": {"prompt_tokens": 30000, "completion_tokens": 4096 if capped else 7000}}]
            data = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("X-Router-Model", "openai/gpt-6-luna")
            self.send_header("X-Router-Profile", "general")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        with Fake.lock:
            Fake.active -= 1


class MatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}/v1/chat/completions"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        Fake.bodies, Fake.peak = [], 0

    def test_history_is_deterministic_and_sized(self):
        a, b = m.build_messages(5000, 7), m.build_messages(5000, 7)
        self.assertEqual(a, b)
        self.assertNotEqual(a, m.build_messages(5000, 8))
        self.assertEqual(a[0]["role"], "system")
        self.assertEqual(a[-1]["content"], m.FINAL_REQUEST)
        chars = sum(len(x["content"]) for x in a[1:-1])
        self.assertGreaterEqual(chars, 5000 * 4)
        self.assertLess(chars, 5000 * 4 + 2000)

    def test_body_omits_max_tokens_when_none(self):
        self.assertNotIn("max_tokens", m.build_body("auto", None, []))
        self.assertEqual(m.build_body("auto", 16000, [])["max_tokens"], 16000)
        self.assertEqual(m.parse_max_tokens(["none", "16000"]), [None, 16000])

    def test_plan_covers_all_conditions_and_is_shuffled_reproducibly(self):
        plan = m.build_plan(["auto", "luna"], [None, 16000], [1, 2], 3, 1)
        self.assertEqual(len(plan), 24)
        self.assertEqual(len({m.cond_key(p) for p in plan}), 8)
        self.assertEqual(plan, m.build_plan(["auto", "luna"], [None, 16000], [1, 2], 3, 1))

    def test_concurrent_group_records_each_slot(self):
        item = {"model": "auto", "max_tokens": None, "concurrency": 2, "rep": 1}
        rows = m.run_group(self.url, KEY, item, [{"role": "user", "content": "x"}], 10, 5)
        self.assertEqual(Fake.peak, 2)  # 실제로 겹쳐서 실행됨
        self.assertEqual([r["slot"] for r in rows], [0, 1])
        for r in rows:
            self.assertEqual((r["group_id"], r["finish_reason"], r["completion_tokens"]), (5, "length", 4096))
            self.assertEqual((r["x_router_model"], r["x_router_profile"]), ("openai/gpt-6-luna", "general"))
            self.assertTrue(r["saw_done"])
            self.assertIsNone(r["error"])
        self.assertTrue(all("max_tokens" not in b for b in Fake.bodies))

    def test_errors_are_recorded_and_key_redacted(self):
        r = m.run_request(self.url, KEY, m.build_body("bad", None, []), 10)
        self.assertEqual(r["http_status"], 401)
        self.assertIn("***", r["error"])
        self.assertNotIn(KEY, json.dumps(r))
        r = m.run_request(self.url, KEY, m.build_body("cut", None, []), 10)
        self.assertEqual(r["http_status"], 200)
        self.assertFalse(r["saw_done"])
        self.assertIn("finish_reason", r["error"])  # 성공으로 둔갑시키지 않음

    def test_summary_counts_by_condition(self):
        rows = []
        for mt in (None, 16000):
            item = {"model": "auto", "max_tokens": mt, "concurrency": 1, "rep": 1}
            rows += m.run_group(self.url, KEY, item, [{"role": "user", "content": "x"}], 10, 1)
        rows += m.run_group(self.url, KEY, {"model": "bad", "max_tokens": None, "concurrency": 1, "rep": 1},
                            [], 10, 2)
        s = m.summarize(rows)
        none = s["auto | max_tokens=none | concurrency=1"]
        self.assertEqual((none["finish_reasons"], none["length_completion_tokens"]), ({"length": 1}, [4096]))
        self.assertEqual(s["auto | max_tokens=16000 | concurrency=1"]["completion_tokens_max"], 7000)
        self.assertEqual(s["bad | max_tokens=none | concurrency=1"]["n_errors"], 1)


if __name__ == "__main__":
    unittest.main()
