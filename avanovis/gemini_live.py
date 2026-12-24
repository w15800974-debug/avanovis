"""Real-time streaming speech-to-text client for gemini-transcribe-live-1 over BidiGenerateContent WS."""

from __future__ import annotations

import base64
import json
import queue
import threading
import time
import urllib.parse
from typing import Callable

from . import GEMINI_WS_URL, MODEL_TRANSCRIBE_LIVE
from .ws_client import OP_BINARY, OP_TEXT, SimpleWebSocket, WebSocketClosed, WebSocketError


class GeminiLiveSession:
    """Streams 16 kHz s16le PCM to `gemini-transcribe-live-1` and emits interim/final transcripts."""

    def __init__(
        self,
        *,
        api_key: str,
        language_codes: list[str] | None = None,
        mode: str = "VERBATIM",
        custom_vocabulary: list[str] | None = None,
        model: str = MODEL_TRANSCRIBE_LIVE,
        ws_url: str | None = None,
        on_ready: Callable[[], None] | None = None,
        on_interim: Callable[[str], None] | None = None,
        on_final: Callable[[str, str], None] | None = None,  # (full_buffer, detected_lang)
        on_error: Callable[[str], None] | None = None,
        on_done: Callable[[str], None] | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.language_codes = list(language_codes or [])
        self.mode = "SMART" if str(mode).upper() == "SMART" else "VERBATIM"
        self.custom_vocabulary = [t.strip() for t in (custom_vocabulary or []) if str(t).strip()][:1000]
        self.model = model
        self.ws_url = ws_url or GEMINI_WS_URL

        self.on_ready = on_ready
        self.on_interim = on_interim
        self.on_final = on_final
        self.on_error = on_error
        self.on_done = on_done

        self._ws: SimpleWebSocket | None = None
        self._audio_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=400)
        self._ready_event = threading.Event()
        self._finish_event = threading.Event()
        self._stop_requested = False
        self._cancelled = False
        self._failed = False
        self._lock = threading.Lock()
        self._buffer = ""
        self._segments: list[str] = []
        self._interim = ""
        self._worker_thread: threading.Thread | None = None
        self._sender_thread: threading.Thread | None = None

    @property
    def transcript(self) -> str:
        with self._lock:
            return self._buffer

    def start(self) -> None:
        if not self.api_key:
            raise ValueError("کلید Gemini API وارد نشده است.")
        self._worker_thread = threading.Thread(target=self._run, name="avanovis-live-ws", daemon=True)
        self._worker_thread.start()

    def push_audio(self, pcm_bytes: bytes) -> None:
        if self._stop_requested or self._cancelled or self._failed or not pcm_bytes:
            return
        try:
            self._audio_queue.put_nowait(pcm_bytes)
        except queue.Full:
            # Drop oldest chunk to keep latency low
            try:
                self._audio_queue.get_nowait()
                self._audio_queue.put_nowait(pcm_bytes)
            except (queue.Empty, queue.Full):
                pass

    def finish(self, drain_timeout: float = 8.0) -> str:
        """Signal audioStreamEnd, drain remaining finalized transcript, and close cleanly."""
        self._stop_requested = True
        try:
            self._audio_queue.put(None, timeout=1.0)
        except queue.Full:
            pass
        if self._worker_thread and self._worker_thread is not threading.current_thread():
            self._worker_thread.join(timeout=drain_timeout + 4.0)
        return self.transcript

    def cancel(self) -> None:
        self._cancelled = True
        self._stop_requested = True
        try:
            self._audio_queue.put_nowait(None)
        except queue.Full:
            pass
        ws = self._ws
        if ws is not None:
            ws.close_socket()
        if self._worker_thread and self._worker_thread is not threading.current_thread():
            self._worker_thread.join(timeout=2.0)

    def _build_ws_url(self) -> str:
        sep = "&" if "?" in self.ws_url else "?"
        return f"{self.ws_url}{sep}key={urllib.parse.quote(self.api_key, safe='')}"

    def _build_setup_message(self) -> dict:
        transcription_cfg: dict = {
            "languageCodes": self.language_codes,
            "mode": self.mode,
        }
        if self.custom_vocabulary:
            transcription_cfg["customVocabulary"] = self.custom_vocabulary
        return {
            "setup": {
                "model": f"models/{self.model}" if not self.model.startswith("models/") else self.model,
                "generationConfig": {
                    "responseModalities": ["TEXT"],
                },
                "inputAudioTranscription": transcription_cfg,
            }
        }

    def _send_audio_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        # Wait until setupComplete before streaming audio chunks
        while not self._ready_event.is_set() and not self._cancelled and not self._failed:
            time.sleep(0.02)
        if self._cancelled or self._failed:
            return
        try:
            while not self._cancelled and not self._failed:
                try:
                    item = self._audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    # Flush stream end (Hybrid VAD)
                    ws.send_text(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
                    self._finish_event.set()
                    return
                b64 = base64.b64encode(item).decode("ascii")
                ws.send_text(
                    json.dumps(
                        {
                            "realtimeInput": {
                                "audio": {
                                    "data": b64,
                                    "mimeType": "audio/pcm;rate=16000",
                                }
                            }
                        }
                    )
                )
        except (OSError, WebSocketError):
            if not self._cancelled and not self._stop_requested:
                self._failed = True

    def _apply_final_text(self, text: str | None, lang: str) -> None:
        with self._lock:
            if self.mode == "SMART":
                # In SMART mode, finalized inputTranscription replaces the cumulative buffer.
                # Treat None/unset as empty string (e.g. voice "Delete everything").
                self._buffer = (text or "").strip()
            else:
                piece = (text or "").strip()
                if piece:
                    self._segments.append(piece)
                    self._buffer = " ".join(self._segments)
            self._interim = ""
            full_text = self._buffer
        if self.on_final:
            self.on_final(full_text, lang)

    def _run(self) -> None:
        ws = SimpleWebSocket(self._build_ws_url(), timeout=20.0)
        self._ws = ws
        drain_deadline: float | None = None
        setup_deadline = time.monotonic() + 20.0
        last_activity_at = time.monotonic()
        try:
            ws.connect()
            ws.send_text(json.dumps(self._build_setup_message(), ensure_ascii=False))
            self._sender_thread = threading.Thread(
                target=self._send_audio_loop, name="avanovis-live-tx", daemon=True
            )
            self._sender_thread.start()

            ws.set_timeout(30.0)
            while not self._cancelled:
                if not self._ready_event.is_set() and time.monotonic() >= setup_deadline:
                    raise WebSocketError("پاسخ اولیه (setupComplete) از Gemini Live دریافت نشد.")
                if self._finish_event.is_set() and drain_deadline is None:
                    drain_deadline = time.monotonic() + 5.5
                if drain_deadline is not None and time.monotonic() >= drain_deadline:
                    break
                if (
                    drain_deadline is not None
                    and time.monotonic() - last_activity_at > 2.2
                    and self._buffer
                ):
                    break

                if not ws.wait_readable(0.4):
                    continue

                try:
                    opcode, payload = ws.recv_message()
                except TimeoutError:
                    continue
                except OSError as exc:
                    if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
                        continue
                    raise

                # Gemini BidiGenerateContent returns JSON messages in OP_BINARY (opcode=2) frames
                if opcode not in (OP_TEXT, OP_BINARY):
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    continue

                if "setupComplete" in msg:
                    self._ready_event.set()
                    last_activity_at = time.monotonic()
                    if self.on_ready:
                        self.on_ready()
                    continue

                if "error" in msg:
                    err = msg["error"]
                    err_msg = err.get("message") if isinstance(err, dict) else str(err)
                    raise WebSocketError(err_msg or "خطا از سمت Gemini Live API")

                sc = msg.get("serverContent")
                if isinstance(sc, dict):
                    last_activity_at = time.monotonic()
                    interim = sc.get("interimInputTranscription")
                    if isinstance(interim, dict):
                        interim_text = interim.get("text") or ""
                        with self._lock:
                            self._interim = interim_text
                        if self.on_interim:
                            self.on_interim(interim_text)

                    final_tr = sc.get("inputTranscription")
                    if isinstance(final_tr, dict):
                        lang = str(final_tr.get("languageCode") or "")
                        self._apply_final_text(final_tr.get("text"), lang)

                    if self._finish_event.is_set() and (
                        sc.get("generationComplete") or sc.get("turnComplete")
                    ):
                        break

                if msg.get("goAway") and self._stop_requested:
                    break

            # If we stopped with only interim text and never received a finalized event, preserve it
            with self._lock:
                if not self._buffer and self._interim.strip():
                    self._buffer = self._interim.strip()
                    self._interim = ""

        except WebSocketClosed as exc:
            if not self._cancelled and not self._stop_requested and exc.code != 1000:
                self._failed = True
                if self.on_error:
                    detail = exc.reason or f"کد {exc.code}"
                    if exc.code == 1007:
                        self.on_error(f"تنظیمات اتصال نامعتبر است ({detail})")
                    elif exc.code == 1008:
                        self.on_error(f"کلید API یا مجوز دسترسی نامعتبر است ({detail})")
                    else:
                        self.on_error(f"اتصال زنده قطع شد: {detail}")
        except Exception as exc:
            if not self._cancelled:
                self._failed = True
                if self.on_error:
                    self.on_error(f"خطا در ضبط زنده: {exc}")
        finally:
            self._ready_event.set()
            ws.close(1000)
            if self._sender_thread and self._sender_thread is not threading.current_thread():
                self._sender_thread.join(timeout=1.5)
            if not self._cancelled and self.on_done:
                self.on_done(self.transcript)
