"""Core orchestrator bridging WebKit UI, Gemini Live/File STT, Cleanup Engine, Tray, Overlay, and Wayland."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from gi.repository import GLib

from . import (
    APP_NAME,
    APP_NAME_EN,
    APP_VERSION,
    AUTHOR_GITHUB_URL,
    AUTHOR_NAME,
    MODEL_TRANSCRIBE_FILE,
    MODEL_TRANSCRIBE_LIVE,
    REPO_URL,
)
from .audio import AudioRecorder, list_input_devices
from .cleanup import (
    GEMINI_CLEANUP_PRESETS,
    GEMINI_MODEL_THINKING,
    CleanupError,
    cleanup_text,
    fetch_openai_models,
)
from .config import OPENAI_PRESETS, SUGGESTED_TECH_VOCAB, ConfigStore, HistoryStore
from .gemini_live import GeminiLiveSession
from .gemini_transcribe import GeminiFileTranscriber, TranscriptionError
from .overlay import FloatingPillOverlay
from .tray import SystemTray
from .wayland import (
    PasteController,
    apply_gnome_shortcut,
    copy_to_clipboard,
    format_shortcut_display,
    open_external_url,
    set_autostart,
)


class AppController:
    """Thread-safe controller handling all application actions and pushing events to UI."""

    def __init__(
        self,
        *,
        on_show_window: Callable[[], None],
        on_quit: Callable[[], None],
        on_emit_ui: Callable[[str, dict[str, Any]], None],
        on_pick_audio_file: Callable[[Callable[[str], None]], None],
    ) -> None:
        self.config = ConfigStore()
        self.history = HistoryStore(max_items=self.config.get("max_history_items", 200))
        self._on_show_window = on_show_window
        self._on_quit = on_quit
        self._on_emit_ui = on_emit_ui
        self._on_pick_audio_file = on_pick_audio_file

        self.paste_ctrl = PasteController(on_portal_token=self._save_portal_token)
        self.overlay = FloatingPillOverlay(on_stop=self.stop_recording, on_cancel=self.cancel_recording)
        self.tray = SystemTray(
            on_toggle_record=lambda: self.toggle_recording(from_shortcut=True),
            on_cancel_record=self.cancel_recording,
            on_show_window=self._on_show_window,
            on_open_tab=self._open_tab,
            on_copy_last=self.copy_last_transcript,
            on_quit=self._on_quit,
        )

        self._lock = threading.Lock()
        self._state = "idle"  # "idle" | "connecting" | "recording" | "cleaning"
        self._live_session: GeminiLiveSession | None = None
        self._recorder: AudioRecorder | None = None
        self._record_started_at = 0.0
        self._record_from_shortcut = False
        self._record_raw_buffer = ""
        self._record_interim = ""
        self._file_cancel = threading.Event()
        self._last_text = ""

        # Seed last text from history if present
        items = self.history.list_items()
        if items:
            first = items[0]
            self._last_text = (
                first.get("cleaned_text")
                if first.get("active_variant") == "cleaned" and first.get("cleaned_text")
                else first.get("raw_text", "")
            )

    def start_services(self) -> None:
        self.tray.start()
        self._sync_tray()
        # Ensure GNOME shortcut matches saved config silently
        if self.config.get("global_shortcut_enabled", True):
            sc = self.config.get("global_shortcut", "<Super><Alt>r")
            if sc:
                threading.Thread(
                    target=lambda: apply_gnome_shortcut(sc, enabled=True),
                    daemon=True,
                ).start()
        # Silently restore Wayland RemoteDesktop portal session if already approved previously
        tok = self.config.get("portal_restore_token", "")
        if tok:
            threading.Thread(
                target=lambda: self.paste_ctrl.portal.authorize(tok),
                daemon=True,
            ).start()

    def shutdown(self) -> None:
        self.cancel_recording()
        self._file_cancel.set()
        self.overlay.hide()
        self.tray.stop()
        self.paste_ctrl.close()

    def _save_portal_token(self, token: str) -> None:
        if token:
            self.config.update({"portal_restore_token": token})
            self._emit("diagnostics", self.paste_ctrl.diagnostics())

    def _emit(self, event: str, payload: dict[str, Any]) -> None:
        GLib.idle_add(self._on_emit_ui, event, payload)

    def _notify(self, title: str, body: str, urgency: str = "normal") -> None:
        if not self.config.get("notify_on_complete", True) and urgency != "critical":
            return
        try:
            import gi

            gi.require_version("Notify", "0.7")
            from gi.repository import Notify

            if not Notify.is_initted():
                Notify.init(APP_NAME_EN)
            note = Notify.Notification.new(title, body, "avanovis")
            if urgency == "critical":
                note.set_urgency(Notify.Urgency.CRITICAL)
            note.show()
        except Exception:
            pass

    def _open_tab(self, tab: str) -> None:
        self._on_show_window()
        self._emit("navigate", {"tab": tab})

    def _sync_tray(self) -> None:
        shortcut_disp = (
            format_shortcut_display(self.config.get("global_shortcut", ""))
            if self.config.get("global_shortcut_enabled", True)
            else ""
        )
        GLib.idle_add(self.tray.update_state, self._state, shortcut_disp, bool(self._last_text))

    def _set_state(self, state: str) -> None:
        self._state = state
        self._sync_tray()
        self._emit("state", {"state": state})

    def copy_last_transcript(self) -> None:
        if self._last_text:
            copy_to_clipboard(self._last_text)
            self._notify(APP_NAME, "آخرین متن در کلیپ‌بورد کپی شد.")

    def get_bootstrap_data(self) -> dict[str, Any]:
        return {
            "app": {
                "name": APP_NAME,
                "name_en": APP_NAME_EN,
                "version": APP_VERSION,
                "author": AUTHOR_NAME,
                "github_url": AUTHOR_GITHUB_URL,
                "repo_url": REPO_URL,
                "live_model": MODEL_TRANSCRIBE_LIVE,
                "file_model": MODEL_TRANSCRIBE_FILE,
            },
            "config": self.config.get_all(),
            "history": self.history.list_items(),
            "devices": list_input_devices(),
            "diagnostics": self.paste_ctrl.diagnostics(),
            "presets": {
                "openai": OPENAI_PRESETS,
                "gemini_cleanup": GEMINI_CLEANUP_PRESETS,
                "gemini_thinking_map": GEMINI_MODEL_THINKING,
                "suggested_vocab": SUGGESTED_TECH_VOCAB,
            },
            "state": self._state,
        }

    # --- Live Recording ---

    def toggle_recording(self, from_shortcut: bool = False) -> None:
        with self._lock:
            current = self._state
        if current == "idle":
            self.start_recording(from_shortcut=from_shortcut)
        elif current in ("connecting", "recording"):
            self.stop_recording()

    def start_recording(self, from_shortcut: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._state != "idle":
                return {"ok": False, "error": "یک عملیات ضبط یا پردازش هم‌اکنون در حال انجام است."}
            api_key = str(self.config.get("gemini_api_key") or "").strip()
            if not api_key:
                msg = "لطفاً ابتدا کلید Gemini API را در بخش تنظیمات وارد کنید."
                self._notify(APP_NAME, msg, urgency="critical")
                self._emit("toast", {"kind": "error", "message": msg})
                self._open_tab("settings")
                return {"ok": False, "error": msg}

            self._record_from_shortcut = from_shortcut
            self._record_raw_buffer = ""
            self._record_interim = ""
            self._record_started_at = time.monotonic()
            self._set_state("connecting")

        show_pill = bool(self.config.get("show_floating_pill", True)) and from_shortcut
        if show_pill:
            GLib.idle_add(self.overlay.show_state, "connecting", "در حال اتصال به Gemini...")

        self._emit("live_reset", {"from_shortcut": from_shortcut})

        session = GeminiLiveSession(
            api_key=api_key,
            language_codes=self.config.language_codes(),
            mode=self.config.get("stt_live_mode", "VERBATIM"),
            custom_vocabulary=self.config.get("stt_custom_vocabulary", []),
            model=MODEL_TRANSCRIBE_LIVE,
            on_ready=self._on_live_ready,
            on_interim=self._on_live_interim,
            on_final=self._on_live_final,
            on_error=self._on_live_error,
            on_done=self._on_live_done,
        )
        recorder = AudioRecorder(
            device=self.config.get("mic_device", ""),
            on_chunk=session.push_audio,
            on_level=self._on_audio_level,
            on_error=self._on_audio_error,
        )
        with self._lock:
            self._live_session = session
            self._recorder = recorder

        try:
            session.start()
            recorder.start()
            return {"ok": True}
        except Exception as exc:
            self.cancel_recording()
            msg = f"شروع ضبط صدا ناموفق بود: {exc}"
            self._emit("toast", {"kind": "error", "message": msg})
            self._notify(APP_NAME, msg, urgency="critical")
            return {"ok": False, "error": msg}

    def _on_live_ready(self) -> None:
        with self._lock:
            if self._state != "connecting":
                return
            self._set_state("recording")
            from_sc = self._record_from_shortcut
        if from_sc and self.config.get("show_floating_pill", True):
            GLib.idle_add(self.overlay.show_state, "recording", "")

    def _on_audio_level(self, level: float) -> None:
        self._emit("audio_level", {"level": round(level, 3)})
        if self._record_from_shortcut and self.config.get("show_floating_pill", True):
            GLib.idle_add(self.overlay.update_level, level)

    def _on_audio_error(self, message: str) -> None:
        self._emit("toast", {"kind": "error", "message": f"میکروفون: {message}"})

    def _on_live_interim(self, text: str) -> None:
        self._record_interim = text
        self._emit("live_interim", {"text": text})
        if self._record_from_shortcut and self.config.get("show_floating_pill", True):
            GLib.idle_add(self.overlay.update_caption, text)

    def _on_live_final(self, full_buffer: str, lang: str) -> None:
        self._record_raw_buffer = full_buffer
        self._record_interim = ""
        self._emit("live_final", {"text": full_buffer, "language": lang})
        if self._record_from_shortcut and self.config.get("show_floating_pill", True):
            GLib.idle_add(self.overlay.update_caption, full_buffer)

    def _on_live_error(self, message: str) -> None:
        self._emit("toast", {"kind": "error", "message": message})
        if self._record_from_shortcut and self.config.get("show_floating_pill", True):
            GLib.idle_add(self.overlay.show_state, "error", message, 2600)
        self._notify(APP_NAME, message, urgency="critical")

    def _on_live_done(self, _final_text: str) -> None:
        # Finalization is orchestrated in stop_recording worker thread
        pass

    def stop_recording(self) -> dict[str, Any]:
        with self._lock:
            if self._state not in ("connecting", "recording"):
                return {"ok": False}
            recorder = self._recorder
            session = self._live_session
            from_sc = self._record_from_shortcut
            duration = max(0.0, time.monotonic() - self._record_started_at)
            self._recorder = None
            self._live_session = None
            self._set_state("cleaning")

        if from_sc and self.config.get("show_floating_pill", True):
            GLib.idle_add(self.overlay.show_state, "cleaning", "در حال نهایی‌سازی متن...")

        def _finalize() -> None:
            try:
                if recorder is not None:
                    recorder.stop()
                raw_text = ""
                if session is not None:
                    raw_text = session.finish(drain_timeout=8.0).strip()
                if not raw_text and self._record_raw_buffer.strip():
                    raw_text = self._record_raw_buffer.strip()

                if not raw_text:
                    if from_sc and self.config.get("show_floating_pill", True):
                        GLib.idle_add(self.overlay.hide)
                    self._emit("toast", {"kind": "info", "message": "صدایی تشخیص داده نشد."})
                    return

                cleaned_text = ""
                active_variant = "raw"
                cleanup_meta: dict[str, Any] = {}
                cfg = self.config.get_all()
                fix_en = bool(cfg.get("cleanup_fix_english", True))
                clean_t = bool(cfg.get("cleanup_clean_text", True))
                should_clean = (
                    (fix_en or clean_t)
                    and (not from_sc or bool(cfg.get("auto_clean_on_dictation", True)))
                )

                if should_clean:
                    if from_sc and cfg.get("show_floating_pill", True):
                        GLib.idle_add(self.overlay.show_state, "cleaning", "در حال تمیزکاری متن...")
                    try:
                        c_res = cleanup_text(
                            text=raw_text,
                            config=cfg,
                            fix_english=fix_en,
                            clean_text=clean_t,
                        )
                        if not c_res.get("skipped") and c_res.get("text"):
                            cleaned_text = str(c_res["text"]).strip()
                            active_variant = "cleaned"
                            cleanup_meta = {
                                "provider": c_res.get("provider", ""),
                                "model": c_res.get("model", ""),
                                "thinking_level": c_res.get("thinking_level", ""),
                                "duration_ms": c_res.get("duration_ms", 0),
                            }
                    except CleanupError as exc:
                        self._emit(
                            "toast",
                            {
                                "kind": "warning",
                                "message": f"تمیزکاری ناموفق بود؛ متن خام حفظ شد: {exc}",
                            },
                        )

                entry = self.history.add_item(
                    raw_text=raw_text,
                    cleaned_text=cleaned_text,
                    active_variant=active_variant,
                    source="live",
                    duration_sec=duration,
                    cleanup_flags={"fix_english": fix_en and bool(cleaned_text), "clean_text": clean_t and bool(cleaned_text)},
                    cleanup_meta=cleanup_meta,
                    model=MODEL_TRANSCRIBE_LIVE,
                )
                output_text = cleaned_text if active_variant == "cleaned" and cleaned_text else raw_text
                self._last_text = output_text
                self._emit("transcription_complete", {"entry": entry})

                # Hide floating pill BEFORE synthesizing Ctrl+V so focus returns cleanly to target window
                if from_sc and cfg.get("show_floating_pill", True):
                    GLib.idle_add(self.overlay.hide)

                if from_sc:
                    paste_res = self.paste_ctrl.paste_text(
                        output_text,
                        copy_to_clipboard_enabled=bool(cfg.get("copy_to_clipboard", True)),
                        auto_paste=bool(cfg.get("auto_paste", True)),
                        paste_mode=str(cfg.get("paste_mode", "ctrl_v")),
                        restore_clipboard=bool(cfg.get("restore_clipboard", False)),
                        restore_token=str(cfg.get("portal_restore_token", "")),
                    )
                    if paste_res.get("pasted"):
                        self._notify(APP_NAME, "متن در پنجره فعال درج شد.")
                    elif paste_res.get("copied"):
                        self._notify(
                            APP_NAME,
                            "متن در کلیپ‌بورد کپی شد — برای درج Ctrl+V را بزنید.",
                        )
            finally:
                with self._lock:
                    self._set_state("idle")

        threading.Thread(target=_finalize, name="avanovis-finalize", daemon=True).start()
        return {"ok": True}

    def cancel_recording(self) -> dict[str, Any]:
        with self._lock:
            recorder = self._recorder
            session = self._live_session
            self._recorder = None
            self._live_session = None
            was_active = self._state in ("connecting", "recording")
            if was_active:
                self._set_state("idle")
        if recorder is not None:
            recorder.stop()
        if session is not None:
            session.cancel()
        GLib.idle_add(self.overlay.hide)
        if was_active:
            self._emit("live_cancelled", {})
        return {"ok": True}

    # --- File Transcription ---

    def transcribe_file(self, file_path: str) -> dict[str, Any]:
        api_key = str(self.config.get("gemini_api_key") or "").strip()
        if not api_key:
            msg = "لطفاً ابتدا کلید Gemini API را در بخش تنظیمات وارد کنید."
            self._emit("toast", {"kind": "error", "message": msg})
            return {"ok": False, "error": msg}

        path = Path(file_path)
        if not path.is_file():
            msg = "فایل صوتی انتخاب‌شده وجود ندارد."
            self._emit("toast", {"kind": "error", "message": msg})
            return {"ok": False, "error": msg}

        self._file_cancel.clear()

        def _worker() -> None:
            self._emit("file_progress", {"status": "working", "message": "در حال شروع تبدیل فایل...", "filename": path.name})
            try:
                cfg = self.config.get_all()
                transcriber = GeminiFileTranscriber(api_key=api_key)
                mode = str(cfg.get("stt_file_mode", "verbatim"))
                diarization = bool(cfg.get("stt_file_diarization", False)) and mode != "smart"
                # Note: gemini-transcribe-1 supports custom_vocabulary alongside diarization
                res = transcriber.transcribe(
                    path,
                    language_codes=self.config.language_codes(),
                    mode=mode,
                    diarization=diarization,
                    custom_vocabulary=list(cfg.get("stt_custom_vocabulary") or []),
                    model=MODEL_TRANSCRIBE_FILE,
                    on_progress=lambda msg: self._emit(
                        "file_progress", {"status": "working", "message": msg, "filename": path.name}
                    ),
                    cancel_event=self._file_cancel,
                )
                raw_text = str(res.get("text") or "").strip()
                if not raw_text:
                    self._emit("file_progress", {"status": "error", "message": "متنی از این فایل استخراج نشد."})
                    return

                cleaned_text = ""
                active_variant = "raw"
                cleanup_meta: dict[str, Any] = {}
                fix_en = bool(cfg.get("cleanup_fix_english", True))
                clean_t = bool(cfg.get("cleanup_clean_text", True))

                if fix_en or clean_t:
                    self._emit(
                        "file_progress",
                        {"status": "working", "message": "در حال تمیزکاری متن استخراج‌شده...", "filename": path.name},
                    )
                    try:
                        c_res = cleanup_text(
                            text=raw_text,
                            config=cfg,
                            fix_english=fix_en,
                            clean_text=clean_t,
                        )
                        if not c_res.get("skipped") and c_res.get("text"):
                            cleaned_text = str(c_res["text"]).strip()
                            active_variant = "cleaned"
                            cleanup_meta = {
                                "provider": c_res.get("provider", ""),
                                "model": c_res.get("model", ""),
                                "thinking_level": c_res.get("thinking_level", ""),
                                "duration_ms": c_res.get("duration_ms", 0),
                            }
                    except CleanupError as exc:
                        self._emit(
                            "toast",
                            {
                                "kind": "warning",
                                "message": f"فایل تبدیل شد اما تمیزکاری ناموفق بود: {exc}",
                            },
                        )

                entry = self.history.add_item(
                    raw_text=raw_text,
                    cleaned_text=cleaned_text,
                    active_variant=active_variant,
                    source="file",
                    filename=path.name,
                    cleanup_flags={"fix_english": fix_en and bool(cleaned_text), "clean_text": clean_t and bool(cleaned_text)},
                    cleanup_meta=cleanup_meta,
                    segments=res.get("segments") or [],
                    model=MODEL_TRANSCRIBE_FILE,
                )
                self._last_text = cleaned_text if active_variant == "cleaned" and cleaned_text else raw_text
                self._sync_tray()
                self._emit("file_progress", {"status": "done", "message": "تبدیل فایل کامل شد.", "entry": entry})
                self._emit("transcription_complete", {"entry": entry})
                self._notify(APP_NAME, f"تبدیل فایل «{path.name}» انجام شد.")
            except TranscriptionError as exc:
                self._emit("file_progress", {"status": "error", "message": str(exc)})
                self._emit("toast", {"kind": "error", "message": str(exc)})
            except Exception as exc:
                self._emit("file_progress", {"status": "error", "message": f"خطای غیرمنتظره: {exc}"})

        threading.Thread(target=_worker, name="avanovis-file-stt", daemon=True).start()
        return {"ok": True}

    # --- UI Action Dispatch ---

    def handle_ui_message(self, raw_json: str) -> None:
        try:
            msg = json.loads(raw_json)
        except json.JSONDecodeError:
            return
        action = str(msg.get("action") or "")
        req_id = msg.get("reqId")
        data = msg.get("payload") or {}

        def _reply(result: Any) -> None:
            if req_id is not None:
                self._emit("rpc_response", {"reqId": req_id, "result": result})

        if action == "bootstrap":
            _reply(self.get_bootstrap_data())
        elif action == "save_config":
            old_sc = self.config.get("global_shortcut")
            old_sc_en = self.config.get("global_shortcut_enabled")
            old_auto = self.config.get("autostart")
            updated = self.config.update(data if isinstance(data, dict) else {})
            if (
                updated.get("global_shortcut") != old_sc
                or updated.get("global_shortcut_enabled") != old_sc_en
            ):
                apply_gnome_shortcut(
                    str(updated.get("global_shortcut") or ""),
                    enabled=bool(updated.get("global_shortcut_enabled", True)),
                )
            if updated.get("autostart") != old_auto:
                set_autostart(bool(updated.get("autostart", False)))
            self._sync_tray()
            _reply({"ok": True, "config": updated, "diagnostics": self.paste_ctrl.diagnostics()})
        elif action == "start_record":
            _reply(self.start_recording(from_shortcut=False))
        elif action == "stop_record":
            _reply(self.stop_recording())
        elif action == "cancel_record":
            _reply(self.cancel_recording())
        elif action == "pick_audio_file":
            def _picked(path: str) -> None:
                if path:
                    self.transcribe_file(path)
                _reply({"ok": bool(path), "path": path})

            GLib.idle_add(self._on_pick_audio_file, _picked)
        elif action == "transcribe_file_path":
            _reply(self.transcribe_file(str(data.get("path") or "")))
        elif action == "cancel_file":
            self._file_cancel.set()
            _reply({"ok": True})
        elif action == "run_cleanup":
            self._handle_run_cleanup(data, _reply)
        elif action == "switch_variant":
            entry_id = str(data.get("id") or "")
            variant = "cleaned" if data.get("variant") == "cleaned" else "raw"
            updated = self.history.update_item(entry_id, {"active_variant": variant})
            if updated:
                self._last_text = (
                    updated.get("cleaned_text")
                    if updated.get("active_variant") == "cleaned" and updated.get("cleaned_text")
                    else updated.get("raw_text", "")
                )
                self._sync_tray()
            _reply({"ok": bool(updated), "entry": updated})
        elif action == "delete_history":
            ok = self.history.delete_item(str(data.get("id") or ""))
            _reply({"ok": ok})
        elif action == "clear_history":
            self.history.clear()
            _reply({"ok": True})
        elif action == "copy_text":
            ok = copy_to_clipboard(str(data.get("text") or ""))
            _reply({"ok": ok})
        elif action == "refresh_devices":
            _reply({"devices": list_input_devices(), "diagnostics": self.paste_ctrl.diagnostics()})
        elif action == "apply_shortcut":
            binding = str(data.get("binding") or "")
            enabled = bool(data.get("enabled", True))
            res = apply_gnome_shortcut(binding, enabled=enabled)
            if res.get("ok"):
                self.config.update({"global_shortcut": binding, "global_shortcut_enabled": enabled})
                self._sync_tray()
            _reply({**res, "diagnostics": self.paste_ctrl.diagnostics()})
        elif action == "authorize_portal":
            def _auth() -> None:
                tok = str(self.config.get("portal_restore_token") or "")
                res = self.paste_ctrl.portal.authorize(tok)
                _reply({**res, "diagnostics": self.paste_ctrl.diagnostics()})

            threading.Thread(target=_auth, daemon=True).start()
        elif action == "fetch_models":
            def _fetch() -> None:
                try:
                    models = fetch_openai_models(
                        str(data.get("base_url") or ""),
                        str(data.get("api_key") or ""),
                    )
                    _reply({"ok": True, "models": models})
                except CleanupError as exc:
                    _reply({"ok": False, "error": str(exc)})

            threading.Thread(target=_fetch, daemon=True).start()
        elif action == "test_cleanup":
            def _test() -> None:
                cfg = self.config.get_all()
                if isinstance(data.get("override_config"), dict):
                    cfg.update(data["override_config"])
                sample = "امم ببین امروز روی داکر و گیت‌هاب و ای‌پی‌آی کار می‌کنیم، نه یعنی چیزه، روی پروژه‌ی پایتون کار می‌کنیم."
                try:
                    res = cleanup_text(text=sample, config=cfg, fix_english=True, clean_text=True)
                    _reply({"ok": True, "sample": sample, "result": res})
                except CleanupError as exc:
                    _reply({"ok": False, "error": str(exc)})

            threading.Thread(target=_test, daemon=True).start()
        elif action == "open_url":
            open_external_url(str(data.get("url") or ""))
            _reply({"ok": True})
        else:
            _reply({"ok": False, "error": f"Unknown action: {action}"})

    def _handle_run_cleanup(self, data: dict[str, Any], reply: Callable[[Any], None]) -> None:
        raw_text = str(data.get("text") or "").strip()
        entry_id = str(data.get("id") or "")
        fix_en = bool(data.get("fix_english", self.config.get("cleanup_fix_english", True)))
        clean_t = bool(data.get("clean_text", self.config.get("cleanup_clean_text", True)))
        if not raw_text:
            reply({"ok": False, "error": "متنی برای تمیزکاری وارد نشده است."})
            return

        def _worker() -> None:
            try:
                cfg = self.config.get_all()
                res = cleanup_text(text=raw_text, config=cfg, fix_english=fix_en, clean_text=clean_t)
                cleaned = str(res.get("text") or "").strip()
                meta = {
                    "provider": res.get("provider", ""),
                    "model": res.get("model", ""),
                    "thinking_level": res.get("thinking_level", ""),
                    "duration_ms": res.get("duration_ms", 0),
                }
                updated_entry = None
                if entry_id:
                    updated_entry = self.history.update_item(
                        entry_id,
                        {
                            "raw_text": raw_text,
                            "cleaned_text": cleaned if (fix_en or clean_t) else "",
                            "active_variant": "cleaned" if (fix_en or clean_t) and cleaned else "raw",
                            "cleanup_flags": {"fix_english": fix_en, "clean_text": clean_t},
                            "cleanup_meta": meta,
                        },
                    )
                if cleaned:
                    self._last_text = cleaned
                    self._sync_tray()
                reply({"ok": True, "result": res, "entry": updated_entry})
            except CleanupError as exc:
                reply({"ok": False, "error": str(exc)})

        threading.Thread(target=_worker, name="avanovis-cleanup", daemon=True).start()
