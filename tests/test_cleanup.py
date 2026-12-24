"""Unit tests for the independent text cleanup engine (Gemini & OpenAI-compatible)."""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from avanovis.cleanup import (
    CleanupError,
    build_cleanup_system_prompt,
    cleanup_text,
    fetch_openai_models,
    normalize_openai_base_url,
    run_gemini_cleanup,
    run_openai_compat_cleanup,
    strip_thinking_tags,
)


class _MockCleanupServer(BaseHTTPRequestHandler):
    log: list[dict] = []
    reject_reasoning_once = False

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            self._send_json(200, {"data": [{"id": "qwen2.5:14b"}, {"id": "llama3.3:70b"}]})
            return
        self._send_json(404, {})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.log.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})

        if self.path == "/v1/interactions":
            self._send_json(
                200,
                {
                    "id": "i1",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": "امروز روی Docker و GitHub کار می‌کنیم."}],
                        }
                    ],
                },
            )
            return

        if self.path == "/v1/chat/completions":
            if type(self).reject_reasoning_once and "reasoning_effort" in body:
                type(self).reject_reasoning_once = False
                self._send_json(400, {"error": {"message": "Unknown field reasoning_effort"}})
                return
            self._send_json(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "<think>بررسی متن فارسی</think>\nامروز روی Docker و API کار می‌کنیم.",
                            }
                        }
                    ]
                },
            )
            return
        self._send_json(404, {})

    def _send_json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestCleanupEngine(unittest.TestCase):
    def setUp(self) -> None:
        _MockCleanupServer.log = []
        _MockCleanupServer.reject_reasoning_once = False
        self.httpd = HTTPServer(("127.0.0.1", 0), _MockCleanupServer)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_independent_prompt_toggles(self) -> None:
        only_en = build_cleanup_system_prompt(fix_english=True, clean_text=False, custom_vocabulary=["9Router"])
        self.assertIn("وظیفه ۱", only_en)
        self.assertNotIn("وظیفه ۲", only_en)
        self.assertIn("9Router", only_en)

        only_clean = build_cleanup_system_prompt(fix_english=False, clean_text=True)
        self.assertNotIn("وظیفه ۱", only_clean)
        self.assertIn("وظیفه ۲", only_clean)

        skipped = cleanup_text(text="متن خام", config={}, fix_english=False, clean_text=False)
        self.assertTrue(skipped["skipped"])
        self.assertEqual(skipped["text"], "متن خام")

    def test_gemini_cleanup_interactions_payload(self) -> None:
        res = run_gemini_cleanup(
            text="امم امروز روی داکر و گیت‌هاب کار می‌کنیم",
            api_key="test-key",
            model="gemini-4-carbon",
            thinking_level="xhigh",  # Not supported on carbon -> should normalize to "high"
            base_url=f"http://127.0.0.1:{self.port}",
        )
        self.assertEqual(res["thinking_level"], "high")
        self.assertEqual(res["text"], "امروز روی Docker و GitHub کار می‌کنیم.")
        sent = _MockCleanupServer.log[0]["body"]
        self.assertEqual(sent["generation_config"]["thinking_level"], "high")
        self.assertNotIn("temperature", sent)

    def test_openai_compat_reasoning_fallback_and_think_strip(self) -> None:
        _MockCleanupServer.reject_reasoning_once = True
        res = run_openai_compat_cleanup(
            text="امم روی داکر و ای‌پی‌آی کار می‌کنیم",
            base_url=f"http://127.0.0.1:{self.port}/v1/chat/completions",
            model="qwen2.5:14b",
            api_key="",
            reasoning_level="medium",
        )
        self.assertEqual(len(_MockCleanupServer.log), 2)
        self.assertIn("reasoning_effort", _MockCleanupServer.log[0]["body"])
        self.assertNotIn("reasoning_effort", _MockCleanupServer.log[1]["body"])
        self.assertEqual(res["text"], "امروز روی Docker و API کار می‌کنیم.")

    def test_fetch_openai_models_and_helpers(self) -> None:
        models = fetch_openai_models(f"http://127.0.0.1:{self.port}/v1")
        self.assertEqual(models, ["llama3.3:70b", "qwen2.5:14b"])
        self.assertEqual(normalize_openai_base_url("localhost:20128/v1/"), "http://localhost:20128/v1")
        self.assertEqual(strip_thinking_tags("<think>secret</think>\nسلام"), "سلام")
        with self.assertRaises(CleanupError):
            run_openai_compat_cleanup(text="x", base_url="", model="m")


if __name__ == "__main__":
    unittest.main()
