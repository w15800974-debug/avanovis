"""Audio file transcription client for `gemini-transcribe-1` (Interactions API v1beta + Files API)."""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import GEMINI_API_REVISION, GEMINI_REST_BASE, MODEL_TRANSCRIBE_FILE
from .audio import detect_audio_mime

INLINE_LIMIT_BYTES = 6 * 1024 * 1024  # 6 MB inline; larger files use resumable Files API


class TranscriptionError(Exception):
    """Raised when file transcription fails."""


def _http_error_message(exc: urllib.error.HTTPError) -> str:
    body = ""
    try:
        body = exc.read().decode("utf-8", "replace")
    except OSError:
        pass
    finally:
        try:
            exc.close()
        except Exception:
            pass
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and err.get("message"):
                return f"HTTP {exc.code}: {err['message']}"
            if isinstance(err, str):
                return f"HTTP {exc.code}: {err}"
    except json.JSONDecodeError:
        pass
    snippet = body.strip()[:300]
    return f"HTTP {exc.code}: {snippet or exc.reason}"


def _extract_output_text(resp: dict[str, Any]) -> str:
    if isinstance(resp.get("output_text"), str) and resp["output_text"]:
        return resp["output_text"]
    chunks: list[str] = []
    for step in resp.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if step.get("type") not in ("model_output", None):
            continue
        for item in step.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                chunks.append(str(item["text"]))
    return "\n".join(chunks).strip()


def _extract_segments(resp: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract speaker/segment annotations respecting UTF-8 byte offsets in word_info."""
    segments: list[dict[str, Any]] = []
    for step in resp.get("steps") or []:
        if not isinstance(step, dict) or step.get("type") != "model_output":
            continue
        for item in step.get("content") or []:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            text = str(item.get("text") or "")
            raw_bytes = text.encode("utf-8")
            for ann in item.get("annotations") or []:
                if not isinstance(ann, dict):
                    continue
                if ann.get("type") == "word_info" or "speaker" in ann or "start_offset" in ann:
                    start_i = ann.get("start_index")
                    end_i = ann.get("end_index")
                    piece = ""
                    if isinstance(start_i, int) and isinstance(end_i, int) and 0 <= start_i <= end_i <= len(raw_bytes):
                        piece = raw_bytes[start_i:end_i].decode("utf-8", "replace")
                    segments.append(
                        {
                            "text": piece,
                            "speaker": str(ann.get("speaker") or ""),
                            "language": str(ann.get("language_code") or ""),
                            "start": ann.get("start_offset") or "",
                            "end": ann.get("end_offset") or "",
                        }
                    )
    return segments


class GeminiFileTranscriber:
    """Uploads (when needed) and transcribes audio files using `gemini-transcribe-1` on v1beta."""

    def __init__(self, *, api_key: str, base_url: str = GEMINI_REST_BASE, timeout: float = 180.0) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {
            "x-goog-api-key": self.api_key,
            "Api-Revision": GEMINI_API_REVISION,
        }
        if extra:
            hdrs.update(extra)
        return hdrs

    def _upload_file(self, file_path: Path, mime_type: str) -> tuple[str, str]:
        """Resumable upload to Gemini Files API; returns (file_uri, file_name)."""
        size = file_path.stat().st_size
        start_url = f"{self.base_url}/upload/v1beta/files"
        meta = json.dumps({"file": {"display_name": file_path.name}}).encode("utf-8")
        req = urllib.request.Request(
            start_url,
            data=meta,
            method="POST",
            headers=self._headers(
                {
                    "X-Goog-Upload-Protocol": "resumable",
                    "X-Goog-Upload-Command": "start",
                    "X-Goog-Upload-Header-Content-Length": str(size),
                    "X-Goog-Upload-Header-Content-Type": mime_type,
                    "Content-Type": "application/json",
                }
            ),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                upload_url = resp.headers.get("X-Goog-Upload-URL") or resp.headers.get("x-goog-upload-url")
        except urllib.error.HTTPError as exc:
            raise TranscriptionError(_http_error_message(exc)) from exc
        except OSError as exc:
            raise TranscriptionError(f"خطا در شروع آپلود فایل: {exc}") from exc

        if not upload_url:
            raise TranscriptionError("سرور آدرس آپلود فایل را برنگرداند.")

        file_bytes = file_path.read_bytes()
        upload_req = urllib.request.Request(
            upload_url,
            data=file_bytes,
            method="POST",
            headers={
                "Content-Length": str(size),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
        )
        try:
            with urllib.request.urlopen(upload_req, timeout=max(self.timeout, 300.0)) as resp:
                info = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TranscriptionError(_http_error_message(exc)) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise TranscriptionError(f"خطا در آپلود فایل صوتی: {exc}") from exc

        file_obj = info.get("file") if isinstance(info.get("file"), dict) else info
        file_uri = str(file_obj.get("uri") or "")
        file_name = str(file_obj.get("name") or "")
        if not file_uri:
            raise TranscriptionError("پاسخ آپلود فایل فاقد uri است.")

        # Wait briefly if the file is still PROCESSING
        state = str(file_obj.get("state") or "ACTIVE")
        deadline = time.monotonic() + 180.0
        while state == "PROCESSING" and file_name and time.monotonic() < deadline:
            time.sleep(2.0)
            poll_req = urllib.request.Request(
                f"{self.base_url}/v1beta/{file_name}",
                headers=self._headers(),
                method="GET",
            )
            try:
                with urllib.request.urlopen(poll_req, timeout=30.0) as resp:
                    status_obj = json.loads(resp.read().decode("utf-8"))
                state = str(status_obj.get("state") or "ACTIVE")
                if state == "FAILED":
                    raise TranscriptionError("پردازش فایل صوتی در سرور ناموفق بود.")
            except urllib.error.HTTPError as exc:
                raise TranscriptionError(_http_error_message(exc)) from exc

        return file_uri, file_name

    def _delete_file(self, file_name: str) -> None:
        if not file_name:
            return
        req = urllib.request.Request(
            f"{self.base_url}/v1beta/{file_name}",
            headers=self._headers(),
            method="DELETE",
        )
        try:
            with urllib.request.urlopen(req, timeout=15.0):
                pass
        except Exception:
            pass

    def transcribe(
        self,
        file_path: str | Path,
        *,
        language_codes: list[str] | None = None,
        mode: str = "verbatim",
        diarization: bool = False,
        custom_vocabulary: list[str] | None = None,
        model: str = MODEL_TRANSCRIBE_FILE,
        on_progress: Callable[[str], None] | None = None,
        cancel_event: Any | None = None,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise TranscriptionError("کلید Gemini API وارد نشده است.")
        path = Path(file_path)
        if not path.is_file():
            raise TranscriptionError(f"فایل صوتی پیدا نشد: {path}")

        size = path.stat().st_size
        if size == 0:
            raise TranscriptionError("فایل صوتی انتخاب‌شده خالی است.")

        mime_type = detect_audio_mime(path)
        uploaded_name = ""
        use_background = size > 20 * 1024 * 1024  # Avoid HTTP timeouts on large audio files

        try:
            if size <= INLINE_LIMIT_BYTES:
                if on_progress:
                    on_progress("در حال آماده‌سازی و ارسال فایل صوتی...")
                audio_b64 = base64.b64encode(path.read_bytes()).decode("ascii")
                audio_input: dict[str, Any] = {
                    "type": "audio",
                    "data": audio_b64,
                    "mime_type": mime_type,
                }
            else:
                if on_progress:
                    on_progress("در حال آپلود فایل صوتی به Gemini Files API...")
                file_uri, uploaded_name = self._upload_file(path, mime_type)
                audio_input = {
                    "type": "audio",
                    "uri": file_uri,
                    "mime_type": mime_type,
                }

            if cancel_event and cancel_event.is_set():
                raise TranscriptionError("عملیات لغو شد.")

            clean_vocab = [t.strip() for t in (custom_vocabulary or []) if str(t).strip()][:1000]
            t_mode = "smart" if str(mode).lower() == "smart" else "verbatim"

            transcription_cfg: dict[str, Any] = {}
            if language_codes:
                transcription_cfg["language_codes"] = list(language_codes)
            if t_mode == "smart":
                transcription_cfg["mode"] = "smart"
            else:
                mode_obj: dict[str, Any] = {"type": "verbatim"}
                if diarization:
                    mode_obj["diarization_mode"] = "speaker"
                transcription_cfg["mode"] = mode_obj
            if clean_vocab:
                transcription_cfg["custom_vocabulary"] = clean_vocab

            payload: dict[str, Any] = {
                "model": model,
                "input": [audio_input],
                "generation_config": {
                    "transcription_config": transcription_cfg,
                },
            }
            if use_background:
                payload["background"] = True

            if on_progress:
                on_progress("در حال تبدیل گفتار به متن با gemini-transcribe-1...")

            req = urllib.request.Request(
                f"{self.base_url}/v1beta/interactions",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                method="POST",
                headers=self._headers({"Content-Type": "application/json"}),
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    result = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raise TranscriptionError(_http_error_message(exc)) from exc
            except (OSError, json.JSONDecodeError) as exc:
                raise TranscriptionError(f"خطا در ارتباط با Gemini API: {exc}") from exc

            # Poll if background execution is active
            interaction_id = str(result.get("id") or "")
            status = str(result.get("status") or "completed")
            poll_deadline = time.monotonic() + 3600.0
            while status in ("in_progress", "queued") and interaction_id and time.monotonic() < poll_deadline:
                if cancel_event and cancel_event.is_set():
                    raise TranscriptionError("عملیات لغو شد.")
                if on_progress:
                    on_progress("در حال پردازش فایل طولانی در پس‌زمینه...")
                time.sleep(3.0)
                poll_req = urllib.request.Request(
                    f"{self.base_url}/v1beta/interactions/{interaction_id}",
                    headers=self._headers(),
                    method="GET",
                )
                try:
                    with urllib.request.urlopen(poll_req, timeout=60.0) as resp:
                        result = json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    raise TranscriptionError(_http_error_message(exc)) from exc
                status = str(result.get("status") or "completed")

            if status == "failed":
                err = result.get("error") or {}
                err_msg = err.get("message") if isinstance(err, dict) else str(err)
                raise TranscriptionError(f"تبدیل فایل ناموفق بود: {err_msg}")

            text = _extract_output_text(result)
            segments = _extract_segments(result)
            return {
                "text": text,
                "segments": segments,
                "model": model,
                "mime_type": mime_type,
                "size_bytes": size,
            }
        finally:
            if uploaded_name and not os.environ.get("AVANOVIS_KEEP_UPLOADED_FILES"):
                self._delete_file(uploaded_name)
