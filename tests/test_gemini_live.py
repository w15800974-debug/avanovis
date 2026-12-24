"""Unit tests for GeminiLiveSession (`gemini-transcribe-live-1`)."""

from __future__ import annotations

import json
import socket
import threading
import unittest

from avanovis.gemini_live import GeminiLiveSession
from avanovis.ws_client import OP_BINARY, OP_TEXT
from tests.test_ws_client import _do_server_handshake, _read_client_frame, _send_server_frame


def _start_mock_live_server(
    mode_expected: str,
    smart_responses: list[dict],
    captured: dict,
    *,
    server_opcode: int = OP_BINARY,
) -> tuple[int, threading.Thread]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def _run() -> None:
        conn, _ = srv.accept()
        try:
            req = _do_server_handshake(conn)
            captured["req"] = req
            _, setup_raw = _read_client_frame(conn)
            captured["setup"] = json.loads(setup_raw.decode("utf-8"))
            _send_server_frame(conn, server_opcode, json.dumps({"setupComplete": {}}).encode("utf-8"))

            audio_chunks = 0
            while True:
                _, raw = _read_client_frame(conn)
                msg = json.loads(raw.decode("utf-8"))
                ri = msg.get("realtimeInput") or {}
                if "audio" in ri:
                    audio_chunks += 1
                    captured["last_audio"] = ri["audio"]
                    if audio_chunks == 1:
                        _send_server_frame(
                            conn,
                            server_opcode,
                            json.dumps(
                                {"serverContent": {"interimInputTranscription": {"text": "سلام داک..."}}}
                            ).encode("utf-8"),
                        )
                if ri.get("audioStreamEnd"):
                    captured["audio_chunks"] = audio_chunks
                    for resp in smart_responses:
                        _send_server_frame(conn, server_opcode, json.dumps(resp).encode("utf-8"))
                    break
        finally:
            conn.close()
            srv.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return port, t


class TestGeminiLiveSession(unittest.TestCase):
    def test_verbatim_mode_appends_and_separates_interim(self) -> None:
        captured: dict = {}
        responses = [
            {"serverContent": {"inputTranscription": {"text": "سلام امروز روی Docker", "languageCode": "fa-IR"}}},
            {"serverContent": {"inputTranscription": {"text": "کار می‌کنیم.", "languageCode": "fa-IR"}, "generationComplete": True}},
        ]
        port, t = _start_mock_live_server("VERBATIM", responses, captured)

        interims: list[str] = []
        finals: list[str] = []
        ready = threading.Event()
        sess = GeminiLiveSession(
            api_key="test-key-123",
            language_codes=[],
            mode="VERBATIM",
            custom_vocabulary=["Docker", "Kubernetes"],
            ws_url=f"ws://127.0.0.1:{port}/live",
            on_ready=ready.set,
            on_interim=interims.append,
            on_final=lambda txt, _lang: finals.append(txt),
        )
        sess.start()
        self.assertTrue(ready.wait(timeout=3.0))
        sess.push_audio(b"\x00\x01" * 1600)
        result = sess.finish(drain_timeout=4.0)
        t.join(timeout=3.0)

        self.assertIn("key=test-key-123", str(captured["req"]))
        setup = captured["setup"]["setup"]
        self.assertEqual(setup["model"], "models/gemini-transcribe-live-1")
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["TEXT"])
        self.assertEqual(setup["inputAudioTranscription"]["mode"], "VERBATIM")
        self.assertEqual(setup["inputAudioTranscription"]["customVocabulary"], ["Docker", "Kubernetes"])
        self.assertEqual(captured["last_audio"]["mimeType"], "audio/pcm;rate=16000")
        self.assertEqual(interims, ["سلام داک..."])
        self.assertEqual(result, "سلام امروز روی Docker کار می‌کنیم.")
        self.assertEqual(finals[-1], "سلام امروز روی Docker کار می‌کنیم.")

    def test_smart_mode_replaces_buffer_and_handles_none(self) -> None:
        captured: dict = {}
        responses = [
            {"serverContent": {"inputTranscription": {"text": "اولین جمله"}}},
            {"serverContent": {"inputTranscription": {"text": "اولین جمله، نسخه کامل و تمیز با API."}, "turnComplete": True}},
        ]
        port, t = _start_mock_live_server("SMART", responses, captured, server_opcode=OP_TEXT)

        sess = GeminiLiveSession(
            api_key="k",
            mode="SMART",
            ws_url=f"ws://127.0.0.1:{port}/live",
        )
        sess.start()
        sess.push_audio(b"\x00\x00" * 800)
        result = sess.finish(drain_timeout=4.0)
        t.join(timeout=3.0)

        self.assertEqual(result, "اولین جمله، نسخه کامل و تمیز با API.")

        # SMART delete-all emits None text -> buffer becomes ""
        sess.mode = "SMART"
        sess._apply_final_text(None, "fa-IR")
        self.assertEqual(sess.transcript, "")


if __name__ == "__main__":
    unittest.main()
