//! Thread-safe Tauri v2 application controller orchestrating live/file STT, cleanup, tray, floating pill, shortcuts, and OS insertion.

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

use avanovis_core::cleanup::{
    cleanup_text, fetch_openai_models, gemini_cleanup_presets, gemini_model_thinking_map,
};
use avanovis_core::config::{
    openai_presets, suggested_tech_vocab, CleanupFlags, ConfigStore, HistoryStore,
};
use avanovis_core::gemini_live::{
    start_live_session, LiveCallbacks, LiveSessionConfig, LiveSessionHandle,
};
use avanovis_core::gemini_transcribe::{transcribe_file, FileTranscribeOptions};
use avanovis_core::shortcut::{format_shortcut_display, format_shortcut_tauri};
use avanovis_core::{
    APP_NAME, APP_NAME_EN, APP_VERSION, AUTHOR_GITHUB_URL, AUTHOR_NAME, MODEL_TRANSCRIBE_FILE,
    MODEL_TRANSCRIBE_LIVE, REPO_URL,
};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, WebviewWindow};
use tauri_plugin_autostart::ManagerExt as AutostartExt;
use tauri_plugin_global_shortcut::GlobalShortcutExt;
use tauri_plugin_notification::NotificationExt;

use crate::audio_capture::{list_input_devices, AudioRecorder};
use crate::platform;
use crate::tray;

struct InnerState {
    rec_state: String,
    live_session: Option<LiveSessionHandle>,
    recorder: Option<AudioRecorder>,
    record_started_at: Option<Instant>,
    record_from_shortcut: bool,
    record_raw_buffer: String,
    last_text: String,
    shortcut_bound: bool,
    active_tauri_shortcut: Option<String>,
    pill_visible: bool,
}

#[derive(Clone)]
pub struct AppController {
    app: AppHandle,
    pub config: Arc<ConfigStore>,
    pub history: Arc<HistoryStore>,
    inner: Arc<Mutex<InnerState>>,
    file_cancel: Arc<AtomicBool>,
    pill_gen: Arc<AtomicU64>,
}

impl AppController {
    pub fn new(app: AppHandle) -> Self {
        let config = Arc::new(ConfigStore::new(None));
        let max_hist = config.get_i64("max_history_items", 200).max(10) as usize;
        let history = Arc::new(HistoryStore::new(None, max_hist));

        let last_text = history
            .list_items()
            .into_iter()
            .next()
            .map(|first| {
                if first.active_variant == "cleaned" && !first.cleaned_text.is_empty() {
                    first.cleaned_text
                } else {
                    first.raw_text
                }
            })
            .unwrap_or_default();

        Self {
            app,
            config,
            history,
            inner: Arc::new(Mutex::new(InnerState {
                rec_state: "idle".to_string(),
                live_session: None,
                recorder: None,
                record_started_at: None,
                record_from_shortcut: false,
                record_raw_buffer: String::new(),
                last_text,
                shortcut_bound: false,
                active_tauri_shortcut: None,
                pill_visible: false,
            })),
            file_cancel: Arc::new(AtomicBool::new(false)),
            pill_gen: Arc::new(AtomicU64::new(0)),
        }
    }

    pub fn start_services(&self, args: &[String]) {
        let start_hidden = args.iter().any(|a| a == "--hidden");
        let start_toggle = args.iter().any(|a| a == "--toggle-record");

        if start_hidden {
            if let Some(main_win) = self.app.get_webview_window("main") {
                let _ = main_win.hide();
            }
        }

        // Configure floating pill native hints & saved clamped position
        if let Some(pill) = self.app.get_webview_window("pill") {
            platform::apply_pill_native_hints(&pill);
            self.restore_pill_position(&pill);
        }

        // Register global shortcut cleanly per OS
        if self.config.get_bool("global_shortcut_enabled", true) {
            let sc = self.config.get_str("global_shortcut");
            if !sc.is_empty() {
                let _ = self.apply_shortcut(&sc, true);
            }
        }

        // Show pinned floating pill right away on startup if enabled
        if self.config.get_bool("show_floating_pill", true)
            && self.config.get_bool("overlay_pinned", true)
        {
            self.show_pill_state("idle", "", 0);
        }

        // Attempt silent Wayland RemoteDesktop portal restore when token already exists
        #[cfg(target_os = "linux")]
        {
            let tok = self.config.get_str("portal_restore_token");
            if !tok.is_empty() {
                let ctrl = self.clone();
                tauri::async_runtime::spawn(async move {
                    if let Ok(new_tok) = platform::linux::authorize_portal_async(&tok).await {
                        if !new_tok.is_empty() {
                            let _ = ctrl.config.update(&json!({ "portal_restore_token": new_tok }));
                        }
                        let d = ctrl.diagnostics_snapshot();
                        ctrl.emit_ui("diagnostics", d);
                    }
                });
            }
        }

        self.sync_tray();

        if start_toggle {
            let ctrl = self.clone();
            tauri::async_runtime::spawn(async move {
                tokio::time::sleep(std::time::Duration::from_millis(350)).await;
                ctrl.toggle_recording(true);
            });
        }
    }

    pub fn handle_cli_args(&self, args: &[String]) {
        if args.iter().any(|a| a == "--toggle-record") {
            self.toggle_recording(true);
        } else if args.iter().any(|a| a == "--stop-record") {
            self.stop_recording();
        } else if args.iter().any(|a| a == "--cancel-record") {
            self.cancel_recording();
        } else if !args.iter().any(|a| a == "--hidden") {
            self.show_main_window();
        }
    }

    pub fn shutdown(&self) {
        self.cancel_recording();
        self.file_cancel.store(true, Ordering::SeqCst);
        platform::stop_pill_drag();
        if let Some(pill) = self.app.get_webview_window("pill") {
            let _ = pill.hide();
        }
    }

    // --- Window & Pill Helpers ---

    pub fn show_main_window(&self) {
        if let Some(win) = self.app.get_webview_window("main") {
            let _ = win.show();
            let _ = win.unminimize();
            let _ = win.set_focus();
        }
    }

    pub fn toggle_main_window(&self) {
        if let Some(win) = self.app.get_webview_window("main") {
            if win.is_visible().unwrap_or(false) {
                let _ = win.hide();
            } else {
                let _ = win.show();
                let _ = win.unminimize();
                let _ = win.set_focus();
            }
        }
    }

    fn restore_pill_position(&self, pill: &WebviewWindow) {
        let saved_x = self.config.get_i64("overlay_x", -1) as i32;
        let saved_y = self.config.get_i64("overlay_y", -1) as i32;
        let pill_size = pill.outer_size().unwrap_or(tauri::PhysicalSize {
            width: 448,
            height: 86,
        });

        let monitors = pill.available_monitors().unwrap_or_default();
        if saved_x >= 0 && saved_y >= 0 {
            let inside_any = monitors.iter().any(|m| {
                let pos = m.position();
                let size = m.size();
                saved_x >= pos.x - 40
                    && saved_y >= pos.y - 40
                    && saved_x < pos.x + size.width as i32 - 40
                    && saved_y < pos.y + size.height as i32 - 30
            });
            if inside_any {
                let _ = pill.set_position(PhysicalPosition::new(saved_x, saved_y));
                return;
            }
        }

        // Default position: bottom-center of primary monitor, comfortably above taskbar/dock
        if let Ok(Some(mon)) = pill.primary_monitor() {
            let pos = mon.position();
            let size = mon.size();
            let scale = mon.scale_factor();
            let margin_bottom = (74.0 * scale) as i32;
            let x = pos.x + ((size.width as i32 - pill_size.width as i32) / 2).max(16);
            let y = pos.y + (size.height as i32 - pill_size.height as i32 - margin_bottom).max(24);
            let _ = pill.set_position(PhysicalPosition::new(x, y));
        }
    }

    pub fn show_pill_state(&self, state: &str, caption: &str, auto_hide_ms: u64) {
        let gen = self.pill_gen.fetch_add(1, Ordering::SeqCst) + 1;
        let pinned = self.config.get_bool("overlay_pinned", true);
        if let Some(pill) = self.app.get_webview_window("pill") {
            platform::apply_pill_native_hints(&pill);
            let _ = pill.set_always_on_top(pinned);
            let _ = pill.show();
            platform::apply_pill_native_hints(&pill);
        }
        if let Ok(mut g) = self.inner.lock() {
            g.pill_visible = true;
        }
        let _ = self.app.emit_to(
            "pill",
            "pill_update",
            json!({
                "state": state,
                "caption": caption,
                "pinned": pinned
            }),
        );

        if auto_hide_ms > 0 {
            let ctrl = self.clone();
            tauri::async_runtime::spawn(async move {
                tokio::time::sleep(std::time::Duration::from_millis(auto_hide_ms)).await;
                if ctrl.pill_gen.load(Ordering::SeqCst) != gen {
                    return;
                }
                let rec_state = ctrl.current_state();
                if rec_state != "idle" {
                    return;
                }
                if ctrl.config.get_bool("overlay_pinned", true) {
                    ctrl.show_pill_state("idle", "", 0);
                } else {
                    ctrl.hide_pill();
                }
            });
        }
    }

    pub fn hide_pill(&self) {
        self.pill_gen.fetch_add(1, Ordering::SeqCst);
        if let Some(pill) = self.app.get_webview_window("pill") {
            let _ = pill.hide();
        }
        if let Ok(mut g) = self.inner.lock() {
            g.pill_visible = false;
        }
    }

    pub fn toggle_pill_visibility(&self) {
        let vis = self
            .app
            .get_webview_window("pill")
            .and_then(|w| w.is_visible().ok())
            .unwrap_or(false);
        if vis {
            self.hide_pill();
        } else {
            let st = self.current_state();
            self.show_pill_state(&st, "", 0);
        }
    }

    pub fn handle_pill_action(&self, payload: Value) {
        let action = payload.get("action").and_then(|v| v.as_str()).unwrap_or("");
        match action {
            "start" => {
                let _ = self.start_recording(true);
            }
            "stop" => {
                let _ = self.stop_recording();
            }
            "cancel" => {
                self.cancel_recording();
            }
            "close" => {
                self.hide_pill();
            }
            "pin" => {
                let pinned = payload.get("pinned").and_then(|v| v.as_bool()).unwrap_or(true);
                if let Ok(updated) = self.config.update(&json!({ "overlay_pinned": pinned })) {
                    if let Some(pill) = self.app.get_webview_window("pill") {
                        let _ = pill.set_always_on_top(pinned);
                        platform::apply_pill_native_hints(&pill);
                    }
                    self.emit_ui("config_updated", json!({ "config": updated }));
                }
            }
            "drag_start" => {
                if let Some(pill) = self.app.get_webview_window("pill") {
                    let ctrl = self.clone();
                    platform::start_pill_drag(
                        &pill,
                        Box::new(move |x, y| {
                            if x >= 0 && y >= 0 {
                                let _ = ctrl.config.update(&json!({
                                    "overlay_x": x,
                                    "overlay_y": y
                                }));
                            }
                        }),
                    );
                }
            }
            "drag_end" => {
                platform::stop_pill_drag();
                if let Some(pill) = self.app.get_webview_window("pill") {
                    if let Ok(pos) = pill.outer_position() {
                        if pos.x >= 0 && pos.y >= 0 {
                            let _ = self.config.update(&json!({
                                "overlay_x": pos.x,
                                "overlay_y": pos.y
                            }));
                        }
                    }
                }
            }
            "ready" => {
                let st = self.current_state();
                let pinned = self.config.get_bool("overlay_pinned", true);
                let _ = self.app.emit_to(
                    "pill",
                    "pill_update",
                    json!({
                        "state": st,
                        "caption": "",
                        "pinned": pinned
                    }),
                );
            }
            _ => {}
        }
    }

    pub fn emit_ui(&self, event: &str, payload: Value) {
        let _ = self.app.emit_to(
            "main",
            "avanovis_event",
            json!({ "event": event, "payload": payload }),
        );
    }

    fn emit_pill_level(&self, level: f32) {
        let vis = self.inner.lock().map(|g| g.pill_visible).unwrap_or(false);
        if vis && self.config.get_bool("show_floating_pill", true) {
            let _ = self.app.emit_to("pill", "pill_update", json!({ "level": level }));
        }
    }

    fn emit_pill_caption(&self, caption: &str) {
        let vis = self.inner.lock().map(|g| g.pill_visible).unwrap_or(false);
        if vis && self.config.get_bool("show_floating_pill", true) {
            let _ = self
                .app
                .emit_to("pill", "pill_update", json!({ "caption": caption }));
        }
    }

    pub fn notify(&self, title: &str, body: &str, critical: bool) {
        if !critical && !self.config.get_bool("notify_on_complete", true) {
            return;
        }
        let _ = self.app.notification().builder().title(title).body(body).show();
    }

    pub fn current_state(&self) -> String {
        self.inner
            .lock()
            .map(|g| g.rec_state.clone())
            .unwrap_or_else(|_| "idle".to_string())
    }

    fn set_state(&self, new_state: &str) {
        if let Ok(mut g) = self.inner.lock() {
            g.rec_state = new_state.to_string();
        }
        self.sync_tray();
        self.emit_ui("state", json!({ "state": new_state }));
    }

    fn sync_tray(&self) {
        let (st, has_last) = self
            .inner
            .lock()
            .map(|g| (g.rec_state.clone(), !g.last_text.is_empty()))
            .unwrap_or_else(|_| ("idle".to_string(), false));
        let sc = if self.config.get_bool("global_shortcut_enabled", true) {
            format_shortcut_display(&self.config.get_str("global_shortcut"), platform::is_windows())
        } else {
            String::new()
        };
        tray::update_tray(&self.app, &st, &sc, has_last);
    }

    pub fn copy_last_transcript(&self) {
        let txt = self
            .inner
            .lock()
            .map(|g| g.last_text.clone())
            .unwrap_or_default();
        if !txt.is_empty() {
            platform::copy_to_clipboard(&txt);
            self.notify(APP_NAME, "آخرین متن در کلیپ‌بورد کپی شد.", false);
        }
    }

    // --- Shortcut & Autostart ---

    pub fn apply_shortcut(&self, binding: &str, enabled: bool) -> Value {
        #[cfg(target_os = "linux")]
        {
            if platform::linux::is_gnome_desktop()
                && platform::linux::detect_session_type() == "wayland"
            {
                let res = platform::linux::apply_gnome_shortcut(binding, enabled);
                if let Ok(mut g) = self.inner.lock() {
                    g.shortcut_bound = res.get("bound").and_then(|v| v.as_bool()).unwrap_or(false);
                }
                return res;
            }
        }

        // Windows & X11: native global shortcut plugin
        let old = self
            .inner
            .lock()
            .ok()
            .and_then(|mut g| g.active_tauri_shortcut.take());
        if let Some(old_sc) = old {
            let _ = self.app.global_shortcut().unregister(old_sc.as_str());
        }

        if !enabled || binding.trim().is_empty() {
            if let Ok(mut g) = self.inner.lock() {
                g.shortcut_bound = false;
            }
            return json!({ "ok": true, "bound": false, "binding": "" });
        }

        let Some(tauri_sc) = format_shortcut_tauri(binding) else {
            return json!({ "ok": false, "error": format!("فرمت شورتکات نامعتبر است: {binding}") });
        };

        match self.app.global_shortcut().register(tauri_sc.as_str()) {
            Ok(()) => {
                if let Ok(mut g) = self.inner.lock() {
                    g.shortcut_bound = true;
                    g.active_tauri_shortcut = Some(tauri_sc);
                }
                json!({ "ok": true, "bound": true, "binding": binding.trim() })
            }
            Err(e) => {
                if let Ok(mut g) = self.inner.lock() {
                    g.shortcut_bound = false;
                }
                json!({
                    "ok": false,
                    "error": format!("ثبت شورتکات سراسری ناموفق بود (ممکن است توسط برنامه دیگری اشغال باشد): {e}")
                })
            }
        }
    }

    pub fn set_autostart(&self, enabled: bool) -> bool {
        if enabled {
            self.app.autolaunch().enable().is_ok()
        } else {
            self.app.autolaunch().disable().is_ok()
        }
    }

    pub fn diagnostics_snapshot(&self) -> Value {
        let sc_bound = self
            .inner
            .lock()
            .map(|g| g.shortcut_bound)
            .unwrap_or(false);
        let auto_on = self.app.autolaunch().is_enabled().unwrap_or(false);
        platform::diagnostics(sc_bound, auto_on)
    }

    pub fn bootstrap_data(&self) -> Value {
        let diag = self.diagnostics_snapshot();
        json!({
            "app": {
                "name": APP_NAME,
                "name_en": APP_NAME_EN,
                "version": APP_VERSION,
                "author": AUTHOR_NAME,
                "github_url": AUTHOR_GITHUB_URL,
                "repo_url": REPO_URL,
                "live_model": MODEL_TRANSCRIBE_LIVE,
                "file_model": MODEL_TRANSCRIBE_FILE,
                "platform": if platform::is_windows() { "win32" } else { "linux" }
            },
            "config": self.config.get_all(),
            "history": self.history.list_items(),
            "devices": list_input_devices(),
            "diagnostics": diag,
            "presets": {
                "openai": openai_presets(),
                "gemini_cleanup": gemini_cleanup_presets(),
                "gemini_thinking_map": gemini_model_thinking_map(),
                "suggested_vocab": suggested_tech_vocab(),
            },
            "state": self.current_state()
        })
    }

    // --- Live Recording ---

    pub fn toggle_recording(&self, from_shortcut: bool) {
        let cur = self.current_state();
        if cur == "idle" {
            let _ = self.start_recording(from_shortcut);
        } else if cur == "connecting" || cur == "recording" {
            let _ = self.stop_recording();
        }
    }

    pub fn start_recording(&self, from_shortcut: bool) -> Value {
        let api_key = self.config.get_str("gemini_api_key").trim().to_string();
        if api_key.is_empty() {
            let msg = "لطفاً ابتدا کلید Gemini API را در بخش تنظیمات وارد کنید.".to_string();
            self.notify(APP_NAME, &msg, true);
            self.emit_ui("toast", json!({ "kind": "error", "message": msg }));
            self.show_main_window();
            self.emit_ui("navigate", json!({ "tab": "settings" }));
            return json!({ "ok": false, "error": msg });
        }

        let mut can_start = false;
        if let Ok(mut g) = self.inner.lock() {
            if g.rec_state == "idle" {
                g.rec_state = "connecting".to_string();
                g.record_from_shortcut = from_shortcut;
                g.record_raw_buffer.clear();
                g.record_started_at = Some(Instant::now());
                can_start = true;
            }
        }
        if !can_start {
            return json!({ "ok": false, "error": "یک عملیات ضبط یا پردازش هم‌اکنون در حال انجام است." });
        }

        self.sync_tray();
        self.emit_ui("state", json!({ "state": "connecting" }));

        let pill_vis = self.inner.lock().map(|g| g.pill_visible).unwrap_or(false);
        if self.config.get_bool("show_floating_pill", true) && (from_shortcut || pill_vis) {
            self.show_pill_state("connecting", "در حال اتصال به Gemini...", 0);
        }
        self.emit_ui("live_reset", json!({ "from_shortcut": from_shortcut }));

        let ctrl_ready = self.clone();
        let ctrl_interim = self.clone();
        let ctrl_final = self.clone();
        let ctrl_err = self.clone();

        let live_cfg = LiveSessionConfig {
            api_key,
            language_codes: self.config.language_codes(),
            mode: self.config.get_str("stt_live_mode"),
            custom_vocabulary: self.config.get_vocab(),
            model: MODEL_TRANSCRIBE_LIVE.to_string(),
            ..Default::default()
        };

        let session = match start_live_session(
            live_cfg,
            LiveCallbacks {
                on_ready: Arc::new(move || {
                    let from_sc = {
                        let Ok(mut g) = ctrl_ready.inner.lock() else { return };
                        if g.rec_state != "connecting" {
                            return;
                        }
                        g.rec_state = "recording".to_string();
                        g.record_from_shortcut
                    };
                    ctrl_ready.sync_tray();
                    ctrl_ready.emit_ui("state", json!({ "state": "recording" }));
                    let vis = ctrl_ready.inner.lock().map(|g| g.pill_visible).unwrap_or(false);
                    if ctrl_ready.config.get_bool("show_floating_pill", true) && (from_sc || vis) {
                        ctrl_ready.show_pill_state("recording", "", 0);
                    }
                }),
                on_interim: Arc::new(move |text| {
                    ctrl_interim.emit_ui("live_interim", json!({ "text": text }));
                    ctrl_interim.emit_pill_caption(&text);
                }),
                on_final: Arc::new(move |full, lang| {
                    if let Ok(mut g) = ctrl_final.inner.lock() {
                        g.record_raw_buffer = full.clone();
                    }
                    ctrl_final.emit_ui("live_final", json!({ "text": full, "language": lang }));
                    ctrl_final.emit_pill_caption(&full);
                }),
                on_error: Arc::new(move |err| {
                    ctrl_err.emit_ui("toast", json!({ "kind": "error", "message": err }));
                    let vis = ctrl_err.inner.lock().map(|g| g.pill_visible).unwrap_or(false);
                    if ctrl_err.config.get_bool("show_floating_pill", true) && vis {
                        ctrl_err.show_pill_state("error", &err, 2600);
                    }
                    ctrl_err.notify(APP_NAME, &err, true);
                }),
            },
        ) {
            Ok(s) => s,
            Err(e) => {
                self.set_state("idle");
                self.emit_ui("toast", json!({ "kind": "error", "message": e }));
                return json!({ "ok": false, "error": e });
            }
        };

        // Pipe audio chunks safely via shared session handle
        let session_arc = Arc::new(Mutex::new(Some(session)));
        let s_for_chunk = session_arc.clone();
        let ctrl_lvl = self.clone();
        let ctrl_aerr = self.clone();

        let recorder_res = AudioRecorder::start(
            self.config.get_str("mic_device"),
            Arc::new(move |chunk| {
                if let Ok(guard) = s_for_chunk.lock() {
                    if let Some(ref sess) = *guard {
                        sess.push_audio(chunk);
                    }
                }
            }),
            Arc::new(move |level| {
                ctrl_lvl.emit_ui("audio_level", json!({ "level": (level * 1000.0).round() / 1000.0 }));
                ctrl_lvl.emit_pill_level(level);
            }),
            Arc::new(move |msg| {
                ctrl_aerr.emit_ui(
                    "toast",
                    json!({ "kind": "error", "message": format!("میکروفون: {msg}") }),
                );
            }),
        );

        match recorder_res {
            Ok(rec) => {
                if let Ok(mut g) = self.inner.lock() {
                    if let Ok(mut s_guard) = session_arc.lock() {
                        g.live_session = s_guard.take();
                    }
                    g.recorder = Some(rec);
                }
                json!({ "ok": true })
            }
            Err(e) => {
                if let Ok(mut s_guard) = session_arc.lock() {
                    if let Some(mut sess) = s_guard.take() {
                        sess.cancel();
                    }
                }
                self.set_state("idle");
                if self.config.get_bool("overlay_pinned", true) {
                    self.show_pill_state("idle", "", 0);
                } else {
                    self.hide_pill();
                }
                let msg = format!("شروع ضبط صدا ناموفق بود: {e}");
                self.emit_ui("toast", json!({ "kind": "error", "message": msg }));
                self.notify(APP_NAME, &msg, true);
                json!({ "ok": false, "error": msg })
            }
        }
    }

    pub fn stop_recording(&self) -> Value {
        let (recorder, session, from_sc, duration, fallback_buf, pill_was_vis) = {
            let Ok(mut g) = self.inner.lock() else {
                return json!({ "ok": false });
            };
            if g.rec_state != "connecting" && g.rec_state != "recording" {
                return json!({ "ok": false });
            }
            g.rec_state = "cleaning".to_string();
            let dur = g
                .record_started_at
                .take()
                .map(|t| t.elapsed().as_secs_f64())
                .unwrap_or(0.0);
            (
                g.recorder.take(),
                g.live_session.take(),
                g.record_from_shortcut,
                dur,
                g.record_raw_buffer.clone(),
                g.pill_visible,
            )
        };

        self.sync_tray();
        self.emit_ui("state", json!({ "state": "cleaning" }));

        let pill_active = self.config.get_bool("show_floating_pill", true) && (from_sc || pill_was_vis);
        if pill_active {
            self.show_pill_state("cleaning", "در حال نهایی‌سازی متن...", 0);
        }

        let ctrl = self.clone();
        tauri::async_runtime::spawn(async move {
            // Stop audio capture on blocking thread
            if let Some(mut rec) = recorder {
                let _ = tokio::task::spawn_blocking(move || rec.stop()).await;
            }

            let mut raw_text = match session {
                Some(sess) => sess.finish().await.trim().to_string(),
                None => String::new(),
            };
            if raw_text.is_empty() && !fallback_buf.trim().is_empty() {
                raw_text = fallback_buf.trim().to_string();
            }

            let cfg = ctrl.config.get_all();
            let pinned = cfg
                .get("overlay_pinned")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);

            if raw_text.is_empty() {
                if pill_active {
                    if pinned {
                        ctrl.show_pill_state("idle", "", 0);
                    } else {
                        ctrl.hide_pill();
                    }
                }
                ctrl.emit_ui("toast", json!({ "kind": "info", "message": "صدایی تشخیص داده نشد." }));
                ctrl.set_state("idle");
                return;
            }

            let fix_en = cfg
                .get("cleanup_fix_english")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            let clean_t = cfg
                .get("cleanup_clean_text")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            let auto_clean_dict = cfg
                .get("auto_clean_on_dictation")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            let should_clean = (fix_en || clean_t) && (!from_sc || auto_clean_dict);

            let mut cleaned_text = String::new();
            let mut active_variant = "raw";
            let mut cleanup_meta = json!({});

            if should_clean {
                if pill_active {
                    ctrl.show_pill_state("cleaning", "در حال تمیزکاری متن...", 0);
                }
                match cleanup_text(&raw_text, &cfg, Some(fix_en), Some(clean_t)).await {
                    Ok(res) if !res.skipped && !res.text.trim().is_empty() => {
                        cleaned_text = res.text.trim().to_string();
                        active_variant = "cleaned";
                        cleanup_meta = json!({
                            "provider": res.provider,
                            "model": res.model,
                            "thinking_level": res.thinking_level,
                            "duration_ms": res.duration_ms
                        });
                    }
                    Ok(_) => {}
                    Err(e) => {
                        ctrl.emit_ui(
                            "toast",
                            json!({
                                "kind": "warning",
                                "message": format!("تمیزکاری ناموفق بود؛ متن خام حفظ شد: {e}")
                            }),
                        );
                    }
                }
            }

            let output_text = if active_variant == "cleaned" && !cleaned_text.is_empty() {
                cleaned_text.clone()
            } else {
                raw_text.clone()
            };

            if let Ok(entry) = ctrl.history.add_item(
                raw_text,
                cleaned_text.clone(),
                active_variant,
                "live",
                String::new(),
                duration,
                CleanupFlags {
                    fix_english: fix_en && !cleaned_text.is_empty(),
                    clean_text: clean_t && !cleaned_text.is_empty(),
                },
                cleanup_meta,
                vec![],
                MODEL_TRANSCRIBE_LIVE.to_string(),
            ) {
                if let Ok(mut g) = ctrl.inner.lock() {
                    g.last_text = output_text.clone();
                }
                ctrl.emit_ui("transcription_complete", json!({ "entry": entry }));
            }

            if pill_active && !pinned {
                ctrl.hide_pill();
            }

            if from_sc {
                let ctrl_tok = ctrl.clone();
                let cfg_ins = cfg.clone();
                let out_ins = output_text.clone();
                let ins = tokio::task::spawn_blocking(move || {
                    platform::insert_text(&out_ins, &cfg_ins, &|tok| {
                        let _ = ctrl_tok.config.update(&json!({ "portal_restore_token": tok }));
                        let d = ctrl_tok.diagnostics_snapshot();
                        ctrl_tok.emit_ui("diagnostics", d);
                    })
                })
                .await
                .unwrap_or(platform::InsertResult {
                    copied: false,
                    inserted: false,
                    backend: "none".to_string(),
                });

                if ins.inserted {
                    if pill_active && pinned {
                        ctrl.show_pill_state("done", "متن در پنجره فعال درج شد.", 1800);
                    }
                    ctrl.notify(APP_NAME, "متن در پنجره فعال درج شد.", false);
                } else if ins.copied {
                    if pill_active && pinned {
                        ctrl.show_pill_state("done", "در کلیپ‌بورد کپی شد (Ctrl+V)", 2400);
                    }
                    ctrl.notify(
                        APP_NAME,
                        "متن در کلیپ‌بورد کپی شد — برای درج Ctrl+V را بزنید.",
                        false,
                    );
                }
            } else if pill_active && pinned {
                ctrl.show_pill_state("done", "رونویسی آماده است.", 1600);
            }

            ctrl.set_state("idle");
        });

        json!({ "ok": true })
    }

    pub fn cancel_recording(&self) -> Value {
        let (recorder, session, was_active, pill_was_vis) = {
            let Ok(mut g) = self.inner.lock() else {
                return json!({ "ok": true });
            };
            let active = g.rec_state == "connecting" || g.rec_state == "recording";
            if active {
                g.rec_state = "idle".to_string();
            }
            (g.recorder.take(), g.live_session.take(), active, g.pill_visible)
        };
        if let Some(mut rec) = recorder {
            std::thread::spawn(move || rec.stop());
        }
        if let Some(mut sess) = session {
            sess.cancel();
        }
        if self.config.get_bool("overlay_pinned", true) && pill_was_vis {
            self.show_pill_state("idle", "", 0);
        } else {
            self.hide_pill();
        }
        if was_active {
            self.sync_tray();
            self.emit_ui("state", json!({ "state": "idle" }));
            self.emit_ui("live_cancelled", json!({}));
        }
        json!({ "ok": true })
    }

    // --- File Transcription ---

    pub fn transcribe_file_path(&self, file_path: String) -> Value {
        let api_key = self.config.get_str("gemini_api_key").trim().to_string();
        if api_key.is_empty() {
            let msg = "لطفاً ابتدا کلید Gemini API را در بخش تنظیمات وارد کنید.".to_string();
            self.emit_ui("toast", json!({ "kind": "error", "message": msg }));
            return json!({ "ok": false, "error": msg });
        }
        let path = PathBuf::from(&file_path);
        if !path.is_file() {
            let msg = "فایل صوتی انتخاب‌شده وجود ندارد.".to_string();
            self.emit_ui("toast", json!({ "kind": "error", "message": msg }));
            return json!({ "ok": false, "error": msg });
        }

        self.file_cancel.store(false, Ordering::SeqCst);
        let cancel_flag = self.file_cancel.clone();
        let ctrl = self.clone();

        tauri::async_runtime::spawn(async move {
            let fname = path
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("audio")
                .to_string();
            ctrl.emit_ui(
                "file_progress",
                json!({
                    "status": "working",
                    "message": "در حال شروع تبدیل فایل...",
                    "filename": fname
                }),
            );

            let cfg = ctrl.config.get_all();
            let mode = cfg
                .get("stt_file_mode")
                .and_then(|v| v.as_str())
                .unwrap_or("verbatim")
                .to_string();
            let diarization = cfg
                .get("stt_file_diarization")
                .and_then(|v| v.as_bool())
                .unwrap_or(false)
                && mode != "smart";

            let ctrl_p = ctrl.clone();
            let fname_p = fname.clone();
            let tr_res = transcribe_file(
                &path,
                FileTranscribeOptions {
                    api_key,
                    language_codes: ctrl.config.language_codes(),
                    mode,
                    diarization,
                    custom_vocabulary: ctrl.config.get_vocab(),
                    model: MODEL_TRANSCRIBE_FILE.to_string(),
                    cancel: cancel_flag,
                    ..Default::default()
                },
                move |msg| {
                    ctrl_p.emit_ui(
                        "file_progress",
                        json!({
                            "status": "working",
                            "message": msg,
                            "filename": fname_p
                        }),
                    );
                },
            )
            .await;

            let res = match tr_res {
                Ok(r) => r,
                Err(e) => {
                    let msg = e.to_string();
                    ctrl.emit_ui("file_progress", json!({ "status": "error", "message": msg }));
                    ctrl.emit_ui("toast", json!({ "kind": "error", "message": msg }));
                    return;
                }
            };

            let raw_text = res.text.trim().to_string();
            if raw_text.is_empty() {
                ctrl.emit_ui(
                    "file_progress",
                    json!({ "status": "error", "message": "متنی از این فایل استخراج نشد." }),
                );
                return;
            }

            let fix_en = cfg
                .get("cleanup_fix_english")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            let clean_t = cfg
                .get("cleanup_clean_text")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);

            let mut cleaned_text = String::new();
            let mut active_variant = "raw";
            let mut cleanup_meta = json!({});

            if fix_en || clean_t {
                ctrl.emit_ui(
                    "file_progress",
                    json!({
                        "status": "working",
                        "message": "در حال تمیزکاری متن استخراج‌شده...",
                        "filename": fname
                    }),
                );
                match cleanup_text(&raw_text, &cfg, Some(fix_en), Some(clean_t)).await {
                    Ok(c) if !c.skipped && !c.text.trim().is_empty() => {
                        cleaned_text = c.text.trim().to_string();
                        active_variant = "cleaned";
                        cleanup_meta = json!({
                            "provider": c.provider,
                            "model": c.model,
                            "thinking_level": c.thinking_level,
                            "duration_ms": c.duration_ms
                        });
                    }
                    Ok(_) => {}
                    Err(e) => {
                        ctrl.emit_ui(
                            "toast",
                            json!({
                                "kind": "warning",
                                "message": format!("فایل تبدیل شد اما تمیزکاری ناموفق بود: {e}")
                            }),
                        );
                    }
                }
            }

            if let Ok(entry) = ctrl.history.add_item(
                raw_text.clone(),
                cleaned_text.clone(),
                active_variant,
                "file",
                fname.clone(),
                0.0,
                CleanupFlags {
                    fix_english: fix_en && !cleaned_text.is_empty(),
                    clean_text: clean_t && !cleaned_text.is_empty(),
                },
                cleanup_meta,
                res.segments,
                MODEL_TRANSCRIBE_FILE.to_string(),
            ) {
                let last = if active_variant == "cleaned" && !cleaned_text.is_empty() {
                    cleaned_text
                } else {
                    raw_text
                };
                if let Ok(mut g) = ctrl.inner.lock() {
                    g.last_text = last;
                }
                ctrl.sync_tray();
                ctrl.emit_ui(
                    "file_progress",
                    json!({
                        "status": "done",
                        "message": "تبدیل فایل کامل شد.",
                        "entry": entry
                    }),
                );
                ctrl.emit_ui("transcription_complete", json!({ "entry": entry }));
                ctrl.notify(APP_NAME, &format!("تبدیل فایل «{fname}» انجام شد."), false);
            }
        });

        json!({ "ok": true })
    }

    pub fn cancel_file(&self) {
        self.file_cancel.store(true, Ordering::SeqCst);
    }

    pub async fn dispatch_rpc(&self, action: &str, payload: Value) -> Value {
        match action {
            "bootstrap" => {
                let ctrl = self.clone();
                tokio::task::spawn_blocking(move || ctrl.bootstrap_data())
                    .await
                    .unwrap_or_else(|_| json!({}))
            }
            "save_config" => {
                let old_sc = self.config.get_str("global_shortcut");
                let old_sc_en = self.config.get_bool("global_shortcut_enabled", true);
                let old_auto = self.config.get_bool("autostart", false);
                let old_pinned = self.config.get_bool("overlay_pinned", true);
                let old_show = self.config.get_bool("show_floating_pill", true);

                let Ok(updated) = self.config.update(&payload) else {
                    return json!({ "ok": false, "error": "ذخیره تنظیمات ناموفق بود." });
                };

                let new_sc = self.config.get_str("global_shortcut");
                let new_sc_en = self.config.get_bool("global_shortcut_enabled", true);
                if new_sc != old_sc || new_sc_en != old_sc_en {
                    self.apply_shortcut(&new_sc, new_sc_en);
                }

                let new_auto = self.config.get_bool("autostart", false);
                if new_auto != old_auto {
                    self.set_autostart(new_auto);
                }

                let new_pinned = self.config.get_bool("overlay_pinned", true);
                let new_show = self.config.get_bool("show_floating_pill", true);
                if new_pinned != old_pinned {
                    if let Some(pill) = self.app.get_webview_window("pill") {
                        let _ = pill.set_always_on_top(new_pinned);
                        platform::apply_pill_native_hints(&pill);
                    }
                }
                if new_show != old_show || new_pinned != old_pinned {
                    if new_show && new_pinned {
                        let st = self.current_state();
                        self.show_pill_state(&st, "", 0);
                    } else if !new_show && self.current_state() == "idle" {
                        self.hide_pill();
                    }
                }

                self.sync_tray();
                let ctrl = self.clone();
                let diag = tokio::task::spawn_blocking(move || ctrl.diagnostics_snapshot())
                    .await
                    .unwrap_or_else(|_| json!({}));
                json!({ "ok": true, "config": updated, "diagnostics": diag })
            }
            "start_record" => self.start_recording(false),
            "stop_record" => self.stop_recording(),
            "cancel_record" => self.cancel_recording(),
            "toggle_pill" => {
                self.toggle_pill_visibility();
                let vis = self.inner.lock().map(|g| g.pill_visible).unwrap_or(false);
                json!({ "ok": true, "visible": vis })
            }
            "pick_audio_file" => {
                use tauri_plugin_dialog::DialogExt;
                let picked = tokio::task::spawn_blocking({
                    let app = self.app.clone();
                    move || {
                        app.dialog()
                            .file()
                            .set_title("انتخاب فایل صوتی")
                            .add_filter(
                                "Audio files",
                                &["mp3", "wav", "m4a", "ogg", "opus", "flac", "aac", "webm", "aiff", "aif"],
                            )
                            .blocking_pick_file()
                    }
                })
                .await
                .ok()
                .flatten();

                if let Some(fp) = picked {
                    let path_str = match fp.into_path() {
                        Ok(pb) => pb.to_string_lossy().to_string(),
                        Err(e) => return json!({ "ok": false, "error": format!("مسیر فایل نامعتبر است: {e}") }),
                    };
                    self.transcribe_file_path(path_str.clone());
                    json!({ "ok": true, "path": path_str })
                } else {
                    json!({ "ok": false, "path": "" })
                }
            }
            "transcribe_file_path" => {
                let p = payload
                    .get("path")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                self.transcribe_file_path(p)
            }
            "cancel_file" => {
                self.cancel_file();
                json!({ "ok": true })
            }
            "run_cleanup" => self.handle_run_cleanup(payload).await,
            "switch_variant" => {
                let id = payload.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let variant = if payload.get("variant").and_then(|v| v.as_str()) == Some("cleaned")
                {
                    "cleaned"
                } else {
                    "raw"
                };
                match self
                    .history
                    .update_item(id, &json!({ "active_variant": variant }))
                {
                    Ok(Some(entry)) => {
                        let last = if entry.active_variant == "cleaned"
                            && !entry.cleaned_text.is_empty()
                        {
                            entry.cleaned_text.clone()
                        } else {
                            entry.raw_text.clone()
                        };
                        if let Ok(mut g) = self.inner.lock() {
                            g.last_text = last;
                        }
                        self.sync_tray();
                        json!({ "ok": true, "entry": entry })
                    }
                    _ => json!({ "ok": false, "entry": Value::Null }),
                }
            }
            "delete_history" => {
                let id = payload.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let ok = self.history.delete_item(id).unwrap_or(false);
                json!({ "ok": ok })
            }
            "clear_history" => {
                let _ = self.history.clear();
                json!({ "ok": true })
            }
            "copy_text" => {
                let txt = payload
                    .get("text")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let ok = tokio::task::spawn_blocking(move || platform::copy_to_clipboard(&txt))
                    .await
                    .unwrap_or(false);
                json!({ "ok": ok })
            }
            "refresh_devices" => {
                let ctrl = self.clone();
                tokio::task::spawn_blocking(move || {
                    json!({
                        "devices": list_input_devices(),
                        "diagnostics": ctrl.diagnostics_snapshot()
                    })
                })
                .await
                .unwrap_or_else(|_| json!({ "devices": [], "diagnostics": {} }))
            }
            "apply_shortcut" => {
                let binding = payload
                    .get("binding")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let enabled = payload
                    .get("enabled")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(true);
                let mut res = self.apply_shortcut(&binding, enabled);
                if res.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
                    let _ = self.config.update(&json!({
                        "global_shortcut": binding,
                        "global_shortcut_enabled": enabled
                    }));
                    self.sync_tray();
                }
                let ctrl = self.clone();
                let diag = tokio::task::spawn_blocking(move || ctrl.diagnostics_snapshot())
                    .await
                    .unwrap_or_else(|_| json!({}));
                if let Some(obj) = res.as_object_mut() {
                    obj.insert("diagnostics".to_string(), diag);
                }
                res
            }
            "authorize_portal" => {
                #[cfg(target_os = "linux")]
                {
                    let tok = self.config.get_str("portal_restore_token");
                    match platform::linux::authorize_portal_async(&tok).await {
                        Ok(new_tok) => {
                            if !new_tok.is_empty() {
                                let _ = self
                                    .config
                                    .update(&json!({ "portal_restore_token": new_tok }));
                            }
                            let ctrl = self.clone();
                            let diag =
                                tokio::task::spawn_blocking(move || ctrl.diagnostics_snapshot())
                                    .await
                                    .unwrap_or_else(|_| json!({}));
                            json!({ "ok": true, "diagnostics": diag })
                        }
                        Err(e) => {
                            let ctrl = self.clone();
                            let diag =
                                tokio::task::spawn_blocking(move || ctrl.diagnostics_snapshot())
                                    .await
                                    .unwrap_or_else(|_| json!({}));
                            json!({ "ok": false, "error": e, "diagnostics": diag })
                        }
                    }
                }
                #[cfg(not(target_os = "linux"))]
                {
                    json!({ "ok": true, "diagnostics": self.diagnostics_snapshot() })
                }
            }
            "fetch_models" => {
                let base_url = payload
                    .get("base_url")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                let api_key = payload
                    .get("api_key")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                match fetch_openai_models(base_url, api_key).await {
                    Ok(models) => json!({ "ok": true, "models": models }),
                    Err(e) => json!({ "ok": false, "error": e.to_string() }),
                }
            }
            "test_cleanup" => {
                let mut cfg = self.config.get_all();
                if let (Some(target), Some(ov)) = (
                    cfg.as_object_mut(),
                    payload.get("override_config").and_then(|v| v.as_object()),
                ) {
                    for (k, v) in ov {
                        target.insert(k.clone(), v.clone());
                    }
                }
                let sample = "امم ببین امروز روی داکر و گیت‌هاب و ای‌پی‌آی کار می‌کنیم، نه یعنی چیزه، روی پروژه‌ی پایتون کار می‌کنیم.";
                match cleanup_text(sample, &cfg, Some(true), Some(true)).await {
                    Ok(res) => json!({ "ok": true, "sample": sample, "result": res }),
                    Err(e) => json!({ "ok": false, "error": e.to_string() }),
                }
            }
            "open_url" => {
                let url = payload.get("url").and_then(|v| v.as_str()).unwrap_or("");
                if url.starts_with("https://")
                    || url.starts_with("http://")
                    || url.starts_with("mailto:")
                {
                    use tauri_plugin_opener::OpenerExt;
                    let _ = self.app.opener().open_url(url, None::<&str>);
                }
                json!({ "ok": true })
            }
            _ => json!({ "ok": false, "error": format!("Unknown action: {action}") }),
        }
    }

    async fn handle_run_cleanup(&self, payload: Value) -> Value {
        let raw_text = payload
            .get("text")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if raw_text.is_empty() {
            return json!({ "ok": false, "error": "متنی برای تمیزکاری وارد نشده است." });
        }
        let entry_id = payload.get("id").and_then(|v| v.as_str()).unwrap_or("");
        let fix_en = payload
            .get("fix_english")
            .and_then(|v| v.as_bool())
            .unwrap_or_else(|| self.config.get_bool("cleanup_fix_english", true));
        let clean_t = payload
            .get("clean_text")
            .and_then(|v| v.as_bool())
            .unwrap_or_else(|| self.config.get_bool("cleanup_clean_text", true));

        let cfg = self.config.get_all();
        match cleanup_text(&raw_text, &cfg, Some(fix_en), Some(clean_t)).await {
            Ok(res) => {
                let cleaned = res.text.trim().to_string();
                let meta = json!({
                    "provider": res.provider,
                    "model": res.model,
                    "thinking_level": res.thinking_level,
                    "duration_ms": res.duration_ms
                });
                let updated_entry = if !entry_id.is_empty() {
                    let active = if (fix_en || clean_t) && !cleaned.is_empty() {
                        "cleaned"
                    } else {
                        "raw"
                    };
                    self.history
                        .update_item(
                            entry_id,
                            &json!({
                                "raw_text": raw_text,
                                "cleaned_text": if fix_en || clean_t { cleaned.clone() } else { String::new() },
                                "active_variant": active,
                                "cleanup_flags": { "fix_english": fix_en, "clean_text": clean_t },
                                "cleanup_meta": meta
                            }),
                        )
                        .ok()
                        .flatten()
                } else {
                    None
                };
                if !cleaned.is_empty() {
                    if let Ok(mut g) = self.inner.lock() {
                        g.last_text = cleaned;
                    }
                    self.sync_tray();
                }
                json!({ "ok": true, "result": res, "entry": updated_entry })
            }
            Err(e) => json!({ "ok": false, "error": e.to_string() }),
        }
    }
}
