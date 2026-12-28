use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use base64::{engine::general_purpose::STANDARD as BASE64, Engine as _};
use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use tokio::sync::{mpsc, Notify};
use tokio_tungstenite::tungstenite::protocol::CloseFrame;
use tokio_tungstenite::tungstenite::Message;

use crate::{percent_encode_query, GEMINI_WS_URL, MODEL_TRANSCRIBE_LIVE};

pub enum LiveCommand {
    Audio(Vec<u8>),
    Finish,
    Cancel,
}

#[derive(Clone)]
pub struct LiveCallbacks {
    pub on_ready: Arc<dyn Fn() + Send + Sync>,
    pub on_interim: Arc<dyn Fn(String) + Send + Sync>,
    pub on_final: Arc<dyn Fn(String, String) + Send + Sync>,
    pub on_error: Arc<dyn Fn(String) + Send + Sync>,
}

pub struct LiveSessionConfig {
    pub api_key: String,
    pub language_codes: Vec<String>,
    pub mode: String, // "VERBATIM" | "SMART"
    pub custom_vocabulary: Vec<String>,
    pub model: String,
    pub ws_url: String,
}

impl Default for LiveSessionConfig {
    fn default() -> Self {
        Self {
            api_key: String::new(),
            language_codes: Vec::new(),
            mode: "VERBATIM".to_string(),
            custom_vocabulary: Vec::new(),
            model: MODEL_TRANSCRIBE_LIVE.to_string(),
            ws_url: GEMINI_WS_URL.to_string(),
        }
    }
}

pub struct LiveSessionHandle {
    tx: mpsc::Sender<LiveCommand>,
    transcript: Arc<Mutex<String>>,
    join: Option<tokio::task::JoinHandle<String>>,
}

impl LiveSessionHandle {
    pub fn push_audio(&self, pcm_bytes: Vec<u8>) {
        if pcm_bytes.is_empty() {
            return;
        }
        let _ = self.tx.try_send(LiveCommand::Audio(pcm_bytes));
    }

    pub fn transcript(&self) -> String {
        self.transcript.lock().map(|g| g.clone()).unwrap_or_default()
    }

    pub async fn finish(mut self) -> String {
        let _ = self.tx.send(LiveCommand::Finish).await;
        if let Some(j) = self.join.take() {
            match tokio::time::timeout(Duration::from_secs(12), j).await {
                Ok(Ok(final_txt)) => return final_txt,
                _ => return self.transcript(),
            }
        }
        self.transcript()
    }

    pub fn cancel(&mut self) {
        let _ = self.tx.try_send(LiveCommand::Cancel);
        if let Some(j) = self.join.take() {
            j.abort();
        }
    }
}

pub fn apply_final_text(
    mode: &str,
    text: Option<&str>,
    buffer: &mut String,
    segments: &mut Vec<String>,
) -> String {
    if mode.eq_ignore_ascii_case("SMART") {
        // In SMART mode finalized inputTranscription replaces cumulative buffer (null => clear all).
        *buffer = text.unwrap_or("").trim().to_string();
    } else {
        let piece = text.unwrap_or("").trim();
        if !piece.is_empty() {
            segments.push(piece.to_string());
            *buffer = segments.join(" ");
        }
    }
    buffer.clone()
}

pub fn build_setup_message(cfg: &LiveSessionConfig) -> Value {
    let model = if cfg.model.starts_with("models/") {
        cfg.model.clone()
    } else {
        format!("models/{}", cfg.model)
    };
    let mode = if cfg.mode.eq_ignore_ascii_case("SMART") {
        "SMART"
    } else {
        "VERBATIM"
    };
    let mut tr_cfg = json!({
        "languageCodes": cfg.language_codes,
        "mode": mode,
    });
    let vocab: Vec<String> = cfg
        .custom_vocabulary
        .iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .take(1000)
        .collect();
    if !vocab.is_empty() {
        tr_cfg["customVocabulary"] = json!(vocab);
    }
    json!({
        "setup": {
            "model": model,
            "generationConfig": {
                "responseModalities": ["TEXT"]
            },
            "inputAudioTranscription": tr_cfg
        }
    })
}

pub fn start_live_session(cfg: LiveSessionConfig, callbacks: LiveCallbacks) -> Result<LiveSessionHandle, String> {
    if cfg.api_key.trim().is_empty() {
        return Err("کلید Gemini API وارد نشده است.".to_string());
    }
    crate::ensure_crypto_provider();
    let (tx, rx) = mpsc::channel::<LiveCommand>(256);
    let transcript = Arc::new(Mutex::new(String::new()));
    let transcript_ref = transcript.clone();

    let join = tokio::spawn(async move {
        run_live_loop(cfg, rx, callbacks, transcript_ref).await
    });

    Ok(LiveSessionHandle {
        tx,
        transcript,
        join: Some(join),
    })
}

async fn run_live_loop(
    cfg: LiveSessionConfig,
    mut rx: mpsc::Receiver<LiveCommand>,
    callbacks: LiveCallbacks,
    shared_buffer: Arc<Mutex<String>>,
) -> String {
    let sep = if cfg.ws_url.contains('?') { '&' } else { '?' };
    let full_url = format!("{}{sep}key={}", cfg.ws_url, percent_encode_query(cfg.api_key.trim()));

    let connect_res = tokio::time::timeout(
        Duration::from_secs(20),
        tokio_tungstenite::connect_async(&full_url),
    )
    .await;

    let (ws_stream, _) = match connect_res {
        Ok(Ok(pair)) => pair,
        Ok(Err(e)) => {
            (callbacks.on_error)(format!("خطا در اتصال زنده به Gemini: {e}"));
            return String::new();
        }
        Err(_) => {
            (callbacks.on_error)("زمان انتظار برای اتصال به Gemini Live به پایان رسید.".to_string());
            return String::new();
        }
    };

    let (mut sink, mut stream) = ws_stream.split();
    let setup_msg = build_setup_message(&cfg);
    if let Err(e) = sink.send(Message::Text(setup_msg.to_string().into())).await {
        (callbacks.on_error)(format!("ارسال پیکربندی اولیه ناموفق بود: {e}"));
        return String::new();
    }

    let ready_notify = Arc::new(Notify::new());
    let ready_flag = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let cancelled = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let stop_requested = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let finish_sent = Arc::new(std::sync::atomic::AtomicBool::new(false));

    let mode = if cfg.mode.eq_ignore_ascii_case("SMART") {
        "SMART".to_string()
    } else {
        "VERBATIM".to_string()
    };

    let mut buffer = String::new();
    let mut segments: Vec<String> = Vec::new();
    let mut interim = String::new();
    let mut drain_deadline: Option<Instant> = None;
    let mut last_activity = Instant::now();
    let setup_deadline = Instant::now() + Duration::from_secs(20);
    let mut pending_audio: Vec<Vec<u8>> = Vec::new();
    let mut finish_pending = false;

    loop {
        if cancelled.load(std::sync::atomic::Ordering::SeqCst) {
            break;
        }
        if !ready_flag.load(std::sync::atomic::Ordering::SeqCst) && Instant::now() >= setup_deadline {
            (callbacks.on_error)("پاسخ اولیه (setupComplete) از Gemini Live دریافت نشد.".to_string());
            break;
        }
        if finish_sent.load(std::sync::atomic::Ordering::SeqCst) && drain_deadline.is_none() {
            drain_deadline = Some(Instant::now() + Duration::from_millis(5500));
        }
        if let Some(deadline) = drain_deadline {
            if Instant::now() >= deadline {
                break;
            }
            if !buffer.is_empty() && last_activity.elapsed() > Duration::from_millis(2200) {
                break;
            }
        }

        // Flush queued audio/finish once setupComplete arrived
        if ready_flag.load(std::sync::atomic::Ordering::SeqCst) {
            for chunk in pending_audio.drain(..) {
                let b64 = BASE64.encode(&chunk);
                let payload = json!({
                    "realtimeInput": {
                        "audio": {
                            "data": b64,
                            "mimeType": "audio/pcm;rate=16000"
                        }
                    }
                });
                if sink.send(Message::Text(payload.to_string().into())).await.is_err() {
                    break;
                }
            }
            if finish_pending && !finish_sent.load(std::sync::atomic::Ordering::SeqCst) {
                finish_pending = false;
                let end_msg = json!({ "realtimeInput": { "audioStreamEnd": true } });
                let _ = sink.send(Message::Text(end_msg.to_string().into())).await;
                finish_sent.store(true, std::sync::atomic::Ordering::SeqCst);
                drain_deadline = Some(Instant::now() + Duration::from_millis(5500));
            }
        }

        tokio::select! {
            cmd = rx.recv(), if !finish_sent.load(std::sync::atomic::Ordering::SeqCst) => {
                match cmd {
                    Some(LiveCommand::Audio(pcm)) => {
                        if ready_flag.load(std::sync::atomic::Ordering::SeqCst) {
                            let b64 = BASE64.encode(&pcm);
                            let payload = json!({
                                "realtimeInput": {
                                    "audio": {
                                        "data": b64,
                                        "mimeType": "audio/pcm;rate=16000"
                                    }
                                }
                            });
                            if sink.send(Message::Text(payload.to_string().into())).await.is_err() {
                                if !stop_requested.load(std::sync::atomic::Ordering::SeqCst) {
                                    (callbacks.on_error)("ارسال داده صوتی قطع شد.".to_string());
                                }
                                break;
                            }
                        } else if pending_audio.len() < 100 {
                            pending_audio.push(pcm);
                        }
                    }
                    Some(LiveCommand::Finish) | None => {
                        stop_requested.store(true, std::sync::atomic::Ordering::SeqCst);
                        if ready_flag.load(std::sync::atomic::Ordering::SeqCst) {
                            let end_msg = json!({ "realtimeInput": { "audioStreamEnd": true } });
                            let _ = sink.send(Message::Text(end_msg.to_string().into())).await;
                            finish_sent.store(true, std::sync::atomic::Ordering::SeqCst);
                            drain_deadline = Some(Instant::now() + Duration::from_millis(5500));
                        } else {
                            finish_pending = true;
                        }
                    }
                    Some(LiveCommand::Cancel) => {
                        cancelled.store(true, std::sync::atomic::Ordering::SeqCst);
                        break;
                    }
                }
            }
            ws_item = stream.next() => {
                let Some(frame_res) = ws_item else {
                    break;
                };
                match frame_res {
                    Ok(Message::Text(txt)) => {
                        if handle_server_json(
                            txt.as_str(),
                            &mode,
                            &ready_flag,
                            &ready_notify,
                            &callbacks,
                            &mut buffer,
                            &mut segments,
                            &mut interim,
                            &shared_buffer,
                            &mut last_activity,
                            finish_sent.load(std::sync::atomic::Ordering::SeqCst),
                            stop_requested.load(std::sync::atomic::Ordering::SeqCst),
                        ) {
                            break;
                        }
                    }
                    Ok(Message::Binary(bin)) => {
                        // Gemini BidiGenerateContent returns JSON messages in binary frames.
                        let text = String::from_utf8_lossy(&bin);
                        if handle_server_json(
                            &text,
                            &mode,
                            &ready_flag,
                            &ready_notify,
                            &callbacks,
                            &mut buffer,
                            &mut segments,
                            &mut interim,
                            &shared_buffer,
                            &mut last_activity,
                            finish_sent.load(std::sync::atomic::Ordering::SeqCst),
                            stop_requested.load(std::sync::atomic::Ordering::SeqCst),
                        ) {
                            break;
                        }
                    }
                    Ok(Message::Close(frame)) => {
                        if !cancelled.load(std::sync::atomic::Ordering::SeqCst)
                            && !stop_requested.load(std::sync::atomic::Ordering::SeqCst)
                        {
                            if let Some(CloseFrame { code, reason }) = frame {
                                let code_u16: u16 = code.into();
                                if code_u16 != 1000 {
                                    let detail = if reason.is_empty() {
                                        format!("کد {code_u16}")
                                    } else {
                                        reason.to_string()
                                    };
                                    let msg = match code_u16 {
                                        1007 => format!("تنظیمات اتصال نامعتبر است ({detail})"),
                                        1008 => format!("کلید API یا مجوز دسترسی نامعتبر است ({detail})"),
                                        _ => format!("اتصال زنده قطع شد: {detail}"),
                                    };
                                    (callbacks.on_error)(msg);
                                }
                            }
                        }
                        break;
                    }
                    Ok(_) => {}
                    Err(e) => {
                        if !cancelled.load(std::sync::atomic::Ordering::SeqCst)
                            && !stop_requested.load(std::sync::atomic::Ordering::SeqCst)
                        {
                            (callbacks.on_error)(format!("خطا در ارتباط ضبط زنده: {e}"));
                        }
                        break;
                    }
                }
            }
            _ = tokio::time::sleep(Duration::from_millis(250)) => {}
        }
    }

    // Preserve interim text if session ended without a finalized event
    if buffer.is_empty() && !interim.trim().is_empty() {
        buffer = interim.trim().to_string();
        if let Ok(mut g) = shared_buffer.lock() {
            *g = buffer.clone();
        }
    }

    let _ = sink.send(Message::Close(None)).await;
    buffer
}

#[allow(clippy::too_many_arguments)]
fn handle_server_json(
    raw: &str,
    mode: &str,
    ready_flag: &Arc<std::sync::atomic::AtomicBool>,
    ready_notify: &Arc<Notify>,
    callbacks: &LiveCallbacks,
    buffer: &mut String,
    segments: &mut Vec<String>,
    interim: &mut String,
    shared_buffer: &Arc<Mutex<String>>,
    last_activity: &mut Instant,
    finish_sent: bool,
    stop_requested: bool,
) -> bool {
    let Ok(msg) = serde_json::from_str::<Value>(raw) else {
        return false;
    };
    if msg.get("setupComplete").is_some() {
        ready_flag.store(true, std::sync::atomic::Ordering::SeqCst);
        ready_notify.notify_waiters();
        *last_activity = Instant::now();
        (callbacks.on_ready)();
        return false;
    }
    if let Some(err) = msg.get("error") {
        let err_msg = err
            .get("message")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .unwrap_or_else(|| err.to_string());
        (callbacks.on_error)(format!("خطا در ضبط زنده: {err_msg}"));
        return true;
    }
    if let Some(sc) = msg.get("serverContent") {
        *last_activity = Instant::now();
        if let Some(it) = sc.get("interimInputTranscription") {
            let txt = it.get("text").and_then(|v| v.as_str()).unwrap_or("").to_string();
            *interim = txt.clone();
            (callbacks.on_interim)(txt);
        }
        if let Some(ft) = sc.get("inputTranscription") {
            let lang = ft
                .get("languageCode")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let text_opt = ft.get("text").and_then(|v| v.as_str());
            let full = apply_final_text(mode, text_opt, buffer, segments);
            interim.clear();
            if let Ok(mut g) = shared_buffer.lock() {
                *g = full.clone();
            }
            (callbacks.on_final)(full, lang);
        }
        if finish_sent
            && (sc.get("generationComplete").and_then(|v| v.as_bool()).unwrap_or(false)
                || sc.get("turnComplete").and_then(|v| v.as_bool()).unwrap_or(false))
        {
            return true;
        }
    }
    if msg.get("goAway").is_some() && stop_requested {
        return true;
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;
    use tokio_tungstenite::accept_async;

    #[test]
    fn smart_and_verbatim_buffer_logic() {
        let mut buf = String::new();
        let mut segs = Vec::new();
        assert_eq!(apply_final_text("VERBATIM", Some("سلام Docker"), &mut buf, &mut segs), "سلام Docker");
        assert_eq!(
            apply_final_text("VERBATIM", Some("خوبی؟"), &mut buf, &mut segs),
            "سلام Docker خوبی؟"
        );

        let mut sbuf = String::new();
        let mut ssegs = Vec::new();
        assert_eq!(apply_final_text("SMART", Some("اول"), &mut sbuf, &mut ssegs), "اول");
        assert_eq!(apply_final_text("SMART", Some("اول و دوم."), &mut sbuf, &mut ssegs), "اول و دوم.");
        assert_eq!(apply_final_text("SMART", None, &mut sbuf, &mut ssegs), "");
    }

    #[tokio::test]
    async fn live_session_streams_binary_frames() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();

        let server = tokio::spawn(async move {
            let (tcp, _) = listener.accept().await.unwrap();
            let mut ws = accept_async(tcp).await.unwrap();
            // Receive setup
            let setup = ws.next().await.unwrap().unwrap();
            let setup_json: Value = serde_json::from_str(setup.to_text().unwrap()).unwrap();
            assert_eq!(setup_json["setup"]["model"], "models/gemini-transcribe-live-1");
            // Reply with binary JSON frame (mimicking Gemini BidiGenerateContent)
            ws.send(Message::Binary(json!({"setupComplete": {}}).to_string().into_bytes().into()))
                .await
                .unwrap();

            while let Some(Ok(msg)) = ws.next().await {
                if let Message::Text(t) = msg {
                    let v: Value = serde_json::from_str(t.as_str()).unwrap();
                    if v.pointer("/realtimeInput/audio").is_some() {
                        ws.send(Message::Binary(
                            json!({"serverContent": {"interimInputTranscription": {"text": "سلام داک..."}}})
                                .to_string()
                                .into_bytes()
                                .into(),
                        ))
                        .await
                        .unwrap();
                    }
                    if v.pointer("/realtimeInput/audioStreamEnd").and_then(|b| b.as_bool()) == Some(true) {
                        ws.send(Message::Binary(
                            json!({"serverContent": {"inputTranscription": {"text": "سلام Docker", "languageCode": "fa-IR"}}})
                                .to_string()
                                .into_bytes()
                                .into(),
                        ))
                        .await
                        .unwrap();
                        ws.send(Message::Binary(
                            json!({"serverContent": {"inputTranscription": {"text": "خوبی؟", "languageCode": "fa-IR"}, "generationComplete": true}})
                                .to_string()
                                .into_bytes()
                                .into(),
                        ))
                        .await
                        .unwrap();
                        break;
                    }
                }
            }
        });

        let ready = Arc::new(Notify::new());
        let interims = Arc::new(Mutex::new(Vec::new()));
        let finals = Arc::new(Mutex::new(Vec::new()));

        let ready_c = ready.clone();
        let interims_c = interims.clone();
        let finals_c = finals.clone();

        let handle = start_live_session(
            LiveSessionConfig {
                api_key: "test-key".to_string(),
                language_codes: vec![],
                mode: "VERBATIM".to_string(),
                custom_vocabulary: vec!["Docker".to_string()],
                model: MODEL_TRANSCRIBE_LIVE.to_string(),
                ws_url: format!("ws://{addr}/live"),
            },
            LiveCallbacks {
                on_ready: Arc::new(move || ready_c.notify_waiters()),
                on_interim: Arc::new(move |t| interims_c.lock().unwrap().push(t)),
                on_final: Arc::new(move |t, _| finals_c.lock().unwrap().push(t)),
                on_error: Arc::new(|e| panic!("unexpected error: {e}")),
            },
        )
        .unwrap();

        tokio::time::timeout(Duration::from_secs(3), ready.notified())
            .await
            .unwrap();
        handle.push_audio(vec![1_u8; 3200]);
        let result = handle.finish().await;
        server.await.unwrap();

        assert_eq!(result, "سلام Docker خوبی؟");
        assert_eq!(*interims.lock().unwrap(), vec!["سلام داک..."]);
        assert_eq!(finals.lock().unwrap().last().map(|s| s.as_str()), Some("سلام Docker خوبی؟"));
    }
}
