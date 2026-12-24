"""Unit tests for GeminiFileTranscriber (`gemini-transcribe-1`)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from avanovis.gemini_transcribe import GeminiFileTranscriber, TranscriptionError, _extract_segments


class _MockGeminiServer(BaseHTTPRequestHandler):
    requests_log: list[dict] = []
    poll_count = 0

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length else b""
        self.requests_log.append(
            {
                "method": "POST",
                "path": self.path,
                "api_key": self.headers.get("x-goog-api-key"),
                "revision": self.headers.get("Api-Revision"),
                "body": body.decode("utf-8", "replace") if length < 10000 else "<binary>",
            }
        )
        if self.path == "/upload/v1beta/files":
            port = self.server.server_address[1]
            self.send_response(200)
            self.send_header("X-Goog-Upload-URL", f"http://127.0.0.1:{port}/upload/session/1")
            self.end_headers()
            return
        if self.path == "/upload/session/1":
            resp = {"file": {"name": "files/abc123", "uri": "https://example.invalid/files/abc123", "state": "ACTIVE"}}
            self._send_json(200, resp)
            return
        if self.path == "/v1beta/interactions":
            data = json.loads(body.decode("utf-8"))
            if data.get("background"):
                self._send_json(200, {"id": "int_bg_1", "status": "in_progress"})
                return
            resp = {
                "id": "int_1",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": "سلام Docker خوبی؟",
                                "annotations": [
                                    {
                                        "type": "word_info",
                                        "start_index": 0,
                                        "end_index": len("سلام".encode("utf-8")),
                                        "speaker": "spk:0",
                                        "language_code": "fa-IR",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
            self._send_json(200, resp)
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def do_GET(self) -> None:
        self.requests_log.append({"method": "GET", "path": self.path})
        if self.path == "/v1beta/interactions/int_bg_1":
            type(self).poll_count += 1
            if type(self).poll_count >= 1:
                self._send_json(200, {"id": "int_bg_1", "status": "completed", "output_text": "متن فایل طولانی"})
                return
            self._send_json(200, {"id": "int_bg_1", "status": "in_progress"})
            return
        self._send_json(404, {})

    def do_DELETE(self) -> None:
        self.requests_log.append({"method": "DELETE", "path": self.path})
        self._send_json(200, {})

    def _send_json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestGeminiFileTranscriber(unittest.TestCase):
    def setUp(self) -> None:
        _MockGeminiServer.requests_log = []
        _MockGeminiServer.poll_count = 0
        self.httpd = HTTPServer(("127.0.0.1", 0), _MockGeminiServer)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_inline_audio_transcription_and_utf8_byte_offsets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "sample.wav"
            wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt ")
            tr = GeminiFileTranscriber(api_key="gem-key", base_url=f"http://127.0.0.1:{self.port}")
            res = tr.transcribe(
                wav,
                language_codes=[],
                mode="verbatim",
                diarization=True,
                custom_vocabulary=["Docker"],
            )
            self.assertEqual(res["text"], "سلام Docker خوبی؟")
            self.assertEqual(res["segments"][0]["speaker"], "spk:0")
            self.assertEqual(res["segments"][0]["text"], "سلام")

            req = _MockGeminiServer.requests_log[0]
            self.assertEqual(req["api_key"], "gem-key")
            self.assertEqual(req["revision"], "2026-05-20")
            sent = json.loads(req["body"])
            self.assertEqual(sent["model"], "gemini-transcribe-1")
            self.assertEqual(sent["generation_config"]["transcription_config"]["mode"], {"type": "verbatim", "diarization_mode": "speaker"})
            self.assertEqual(sent["generation_config"]["transcription_config"]["custom_vocabulary"], ["Docker"])

    def test_files_api_upload_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "big.mp3"
            mp3.write_bytes(b"ID3" + b"\x00" * 100)
            tr = GeminiFileTranscriber(api_key="gem-key", base_url=f"http://127.0.0.1:{self.port}")
            # Temporarily lower inline threshold to exercise resumable upload + delete cleanup
            import avanovis.gemini_transcribe as mod

            old = mod.INLINE_LIMIT_BYTES
            mod.INLINE_LIMIT_BYTES = 10
            try:
                res = tr.transcribe(mp3, mode="smart")
            finally:
                mod.INLINE_LIMIT_BYTES = old
            self.assertEqual(res["text"], "سلام Docker خوبی؟")
            methods = [(r["method"], r["path"]) for r in _MockGeminiServer.requests_log]
            self.assertIn(("POST", "/upload/v1beta/files"), methods)
            self.assertIn(("DELETE", "/v1beta/files/abc123"), methods)

    def test_missing_api_key_or_file(self) -> None:
        tr = GeminiFileTranscriber(api_key="")
        with self.assertRaises(TranscriptionError):
            tr.transcribe("/nonexistent.wav")

    def test_utf8_segment_slice(self) -> None:
        text = "امروز Docker"
        start = len("امروز ".encode("utf-8"))
        end = start + len("Docker".encode("utf-8"))
        segs = _extract_segments(
            {
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": text,
                                "annotations": [{"type": "word_info", "start_index": start, "end_index": end, "speaker": "spk:1"}],
                            }
                        ],
                    }
                ]
            }
        )
        self.assertEqual(segs[0]["text"], "Docker")
        self.assertEqual(segs[0]["speaker"], "spk:1")


if __name__ == "__main__":
    unittest.main()
