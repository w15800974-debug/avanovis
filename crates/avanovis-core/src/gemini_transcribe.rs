use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use base64::{engine::general_purpose::STANDARD as BASE64, Engine as _};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::audio::detect_audio_mime;
use crate::cleanup::extract_http_error_detail;
use crate::config::TranscriptSegment;
use crate::{GEMINI_API_REVISION, GEMINI_REST_BASE, MODEL_TRANSCRIBE_FILE};

pub const INLINE_LIMIT_BYTES: u64 = 6 * 1024 * 1024;
pub const BACKGROUND_LIMIT_BYTES: u64 = 20 * 1024 * 1024;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FileTranscriptionResult {
    pub text: String,
    pub segments: Vec<TranscriptSegment>,
    pub model: String,
    pub mime_type: String,
    pub size_bytes: u64,
}

#[derive(Debug, Clone)]
pub struct TranscriptionError(pub String);

impl std::fmt::Display for TranscriptionError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.0)
    }
}

impl std::error::Error for TranscriptionError {}

pub fn extract_output_text(resp: &Value) -> String {
    if let Some(s) = resp.get("output_text").and_then(|v| v.as_str()) {
        if !s.is_empty() {
            return s.to_string();
        }
    }
    let mut chunks = Vec::new();
    if let Some(steps) = resp.get("steps").and_then(|v| v.as_array()) {
        for step in steps {
            let ty = step.get("type").and_then(|v| v.as_str());
            if ty.is_some() && ty != Some("model_output") {
                continue;
            }
            if let Some(content) = step.get("content").and_then(|v| v.as_array()) {
                for item in content {
                    if item.get("type").and_then(|v| v.as_str()) == Some("text") {
                        if let Some(t) = item.get("text").and_then(|v| v.as_str()) {
                            if !t.is_empty() {
                                chunks.push(t.to_string());
                            }
                        }
                    }
                }
            }
        }
    }
    chunks.join("\n").trim().to_string()
}

/// Extract speaker/segment annotations respecting UTF-8 byte offsets in `word_info`.
pub fn extract_segments(resp: &Value) -> Vec<TranscriptSegment> {
    let mut segments = Vec::new();
    let Some(steps) = resp.get("steps").and_then(|v| v.as_array()) else {
        return segments;
    };
    for step in steps {
        if step.get("type").and_then(|v| v.as_str()) != Some("model_output") {
            continue;
        }
        let Some(content) = step.get("content").and_then(|v| v.as_array()) else {
            continue;
        };
        for item in content {
            if item.get("type").and_then(|v| v.as_str()) != Some("text") {
                continue;
            }
            let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
            let raw_bytes = text.as_bytes();
            let Some(anns) = item.get("annotations").and_then(|v| v.as_array()) else {
                continue;
            };
            for ann in anns {
                let is_word = ann.get("type").and_then(|v| v.as_str()) == Some("word_info")
                    || ann.get("speaker").is_some()
                    || ann.get("start_offset").is_some();
                if !is_word {
                    continue;
                }
                let piece = match (
                    ann.get("start_index").and_then(|v| v.as_u64()),
                    ann.get("end_index").and_then(|v| v.as_u64()),
                ) {
                    (Some(s), Some(e)) => {
                        let s = s as usize;
                        let e = e as usize;
                        if s <= e && e <= raw_bytes.len() {
                            String::from_utf8_lossy(&raw_bytes[s..e]).to_string()
                        } else {
                            String::new()
                        }
                    }
                    _ => String::new(),
                };
                segments.push(TranscriptSegment {
                    text: piece,
                    speaker: ann
                        .get("speaker")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    language: ann
                        .get("language_code")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    start: ann
                        .get("start_offset")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    end: ann
                        .get("end_offset")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                });
            }
        }
    }
    segments
}

pub struct FileTranscribeOptions {
    pub api_key: String,
    pub base_url: String,
    pub inline_limit_bytes: u64,
    pub language_codes: Vec<String>,
    pub mode: String, // "verbatim" | "smart"
    pub diarization: bool,
    pub custom_vocabulary: Vec<String>,
    pub model: String,
    pub cancel: Arc<AtomicBool>,
}

impl Default for FileTranscribeOptions {
    fn default() -> Self {
        Self {
            api_key: String::new(),
            base_url: GEMINI_REST_BASE.to_string(),
            inline_limit_bytes: INLINE_LIMIT_BYTES,
            language_codes: Vec::new(),
            mode: "verbatim".to_string(),
            diarization: false,
            custom_vocabulary: Vec::new(),
            model: MODEL_TRANSCRIBE_FILE.to_string(),
            cancel: Arc::new(AtomicBool::new(false)),
        }
    }
}

pub async fn transcribe_file<F>(
    file_path: &Path,
    opts: FileTranscribeOptions,
    on_progress: F,
) -> Result<FileTranscriptionResult, TranscriptionError>
where
    F: Fn(&str) + Send + Sync,
{
    let api_key = opts.api_key.trim();
    if api_key.is_empty() {
        return Err(TranscriptionError("کلید Gemini API وارد نشده است.".to_string()));
    }
    if !file_path.is_file() {
        return Err(TranscriptionError(format!(
            "فایل صوتی پیدا نشد: {}",
            file_path.display()
        )));
    }
    let meta = tokio::fs::metadata(file_path)
        .await
        .map_err(|e| TranscriptionError(format!("خواندن اطلاعات فایل ناموفق بود: {e}")))?;
    let size = meta.len();
    if size == 0 {
        return Err(TranscriptionError("فایل صوتی انتخاب‌شده خالی است.".to_string()));
    }

    crate::ensure_crypto_provider();
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(300))
        .build()
        .map_err(|e| TranscriptionError(format!("خطا در ایجاد کلاینت HTTP: {e}")))?;

    let base_url = opts.base_url.trim_end_matches('/').to_string();
    let mime_type = detect_audio_mime(file_path);
    let use_background = size > BACKGROUND_LIMIT_BYTES;
    let mut uploaded_name = String::new();

    let result = async {
        let audio_input = if size <= opts.inline_limit_bytes {
            on_progress("در حال آماده‌سازی و ارسال فایل صوتی...");
            let bytes = tokio::fs::read(file_path)
                .await
                .map_err(|e| TranscriptionError(format!("خطا در خواندن فایل: {e}")))?;
            json!({
                "type": "audio",
                "data": BASE64.encode(bytes),
                "mime_type": mime_type,
            })
        } else {
            on_progress("در حال آپلود فایل صوتی به Gemini Files API...");
            let (uri, fname) = upload_file(&client, &base_url, api_key, file_path, mime_type, size).await?;
            uploaded_name = fname;
            json!({
                "type": "audio",
                "uri": uri,
                "mime_type": mime_type,
            })
        };

        if opts.cancel.load(Ordering::SeqCst) {
            return Err(TranscriptionError("عملیات لغو شد.".to_string()));
        }

        let mut tr_cfg = json!({});
        if !opts.language_codes.is_empty() {
            tr_cfg["language_codes"] = json!(opts.language_codes);
        }
        if opts.mode.eq_ignore_ascii_case("smart") {
            tr_cfg["mode"] = json!("smart");
        } else {
            let mut mode_obj = json!({ "type": "verbatim" });
            if opts.diarization {
                mode_obj["diarization_mode"] = json!("speaker");
            }
            tr_cfg["mode"] = mode_obj;
        }
        let vocab: Vec<String> = opts
            .custom_vocabulary
            .iter()
            .map(|t| t.trim().to_string())
            .filter(|t| !t.is_empty())
            .take(1000)
            .collect();
        if !vocab.is_empty() {
            tr_cfg["custom_vocabulary"] = json!(vocab);
        }

        let mut payload = json!({
            "model": opts.model,
            "input": [audio_input],
            "generation_config": {
                "transcription_config": tr_cfg,
            }
        });
        if use_background {
            payload["background"] = json!(true);
        }

        on_progress("در حال تبدیل گفتار به متن با gemini-transcribe-1...");
        let resp = client
            .post(format!("{base_url}/v1beta/interactions"))
            .header("x-goog-api-key", api_key)
            .header("Api-Revision", GEMINI_API_REVISION)
            .header("Content-Type", "application/json")
            .json(&payload)
            .send()
            .await
            .map_err(|e| TranscriptionError(format!("خطا در ارتباط با Gemini API: {e}")))?;

        let status = resp.status().as_u16();
        let body = resp
            .text()
            .await
            .map_err(|e| TranscriptionError(format!("خطا در خواندن پاسخ Gemini API: {e}")))?;
        if status >= 400 {
            let msg = extract_http_error_detail(status, &body);
            return Err(TranscriptionError(format!("HTTP {status}: {msg}")));
        }
        let mut val: Value = serde_json::from_str(&body)
            .map_err(|e| TranscriptionError(format!("پاسخ JSON نامعتبر از Gemini API: {e}")))?;

        let interaction_id = val
            .get("id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let mut i_status = val
            .get("status")
            .and_then(|v| v.as_str())
            .unwrap_or("completed")
            .to_string();

        let poll_deadline = Instant::now() + Duration::from_secs(3600);
        while matches!(i_status.as_str(), "in_progress" | "queued")
            && !interaction_id.is_empty()
            && Instant::now() < poll_deadline
        {
            if opts.cancel.load(Ordering::SeqCst) {
                return Err(TranscriptionError("عملیات لغو شد.".to_string()));
            }
            on_progress("در حال پردازش فایل طولانی در پس‌زمینه...");
            tokio::time::sleep(Duration::from_secs(3)).await;
            let poll_resp = client
                .get(format!("{base_url}/v1beta/interactions/{interaction_id}"))
                .header("x-goog-api-key", api_key)
                .header("Api-Revision", GEMINI_API_REVISION)
                .send()
                .await
                .map_err(|e| TranscriptionError(format!("خطا در بررسی وضعیت پردازش: {e}")))?;
            let ps = poll_resp.status().as_u16();
            let pb = poll_resp
                .text()
                .await
                .map_err(|e| TranscriptionError(format!("خطا در خواندن وضعیت پردازش: {e}")))?;
            if ps >= 400 {
                let msg = extract_http_error_detail(ps, &pb);
                return Err(TranscriptionError(format!("HTTP {ps}: {msg}")));
            }
            val = serde_json::from_str(&pb)
                .map_err(|e| TranscriptionError(format!("پاسخ JSON نامعتبر: {e}")))?;
            i_status = val
                .get("status")
                .and_then(|v| v.as_str())
                .unwrap_or("completed")
                .to_string();
        }

        if i_status == "failed" {
            let err_msg = val
                .get("error")
                .and_then(|e| e.get("message").and_then(|m| m.as_str()).or_else(|| e.as_str()))
                .unwrap_or("خطای نامشخص");
            return Err(TranscriptionError(format!("تبدیل فایل ناموفق بود: {err_msg}")));
        }

        Ok(FileTranscriptionResult {
            text: extract_output_text(&val),
            segments: extract_segments(&val),
            model: opts.model,
            mime_type: mime_type.to_string(),
            size_bytes: size,
        })
    }
    .await;

    if !uploaded_name.is_empty() && std::env::var_os("AVANOVIS_KEEP_UPLOADED_FILES").is_none() {
        let _ = client
            .delete(format!("{base_url}/v1beta/{uploaded_name}"))
            .header("x-goog-api-key", api_key)
            .header("Api-Revision", GEMINI_API_REVISION)
            .timeout(Duration::from_secs(15))
            .send()
            .await;
    }

    result
}

async fn upload_file(
    client: &reqwest::Client,
    base_url: &str,
    api_key: &str,
    file_path: &Path,
    mime_type: &str,
    size: u64,
) -> Result<(String, String), TranscriptionError> {
    let display_name = file_path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("audio");
    let start_resp = client
        .post(format!("{base_url}/upload/v1beta/files"))
        .header("x-goog-api-key", api_key)
        .header("Api-Revision", GEMINI_API_REVISION)
        .header("X-Goog-Upload-Protocol", "resumable")
        .header("X-Goog-Upload-Command", "start")
        .header("X-Goog-Upload-Header-Content-Length", size.to_string())
        .header("X-Goog-Upload-Header-Content-Type", mime_type)
        .header("Content-Type", "application/json")
        .json(&json!({ "file": { "display_name": display_name } }))
        .send()
        .await
        .map_err(|e| TranscriptionError(format!("خطا در شروع آپلود فایل: {e}")))?;

    let status = start_resp.status().as_u16();
    let upload_url = start_resp
        .headers()
        .get("x-goog-upload-url")
        .and_then(|v| v.to_str().ok())
        .map(|s| s.to_string());
    if status >= 400 {
        let body = start_resp.text().await.unwrap_or_default();
        return Err(TranscriptionError(format!(
            "HTTP {status}: {}",
            extract_http_error_detail(status, &body)
        )));
    }
    let Some(upload_url) = upload_url else {
        return Err(TranscriptionError(
            "سرور آدرس آپلود فایل را برنگرداند.".to_string(),
        ));
    };

    let file_bytes = tokio::fs::read(file_path)
        .await
        .map_err(|e| TranscriptionError(format!("خطا در خواندن فایل صوتی: {e}")))?;
    let fin_resp = client
        .post(&upload_url)
        .header("Content-Length", size.to_string())
        .header("X-Goog-Upload-Offset", "0")
        .header("X-Goog-Upload-Command", "upload, finalize")
        .body(file_bytes)
        .timeout(Duration::from_secs(300))
        .send()
        .await
        .map_err(|e| TranscriptionError(format!("خطا در آپلود فایل صوتی: {e}")))?;
    let fs = fin_resp.status().as_u16();
    let fb = fin_resp
        .text()
        .await
        .map_err(|e| TranscriptionError(format!("خطا در خواندن پاسخ آپلود: {e}")))?;
    if fs >= 400 {
        return Err(TranscriptionError(format!(
            "HTTP {fs}: {}",
            extract_http_error_detail(fs, &fb)
        )));
    }
    let info: Value = serde_json::from_str(&fb)
        .map_err(|e| TranscriptionError(format!("پاسخ JSON نامعتبر از Files API: {e}")))?;
    let file_obj = info.get("file").unwrap_or(&info);
    let file_uri = file_obj
        .get("uri")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let file_name = file_obj
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    if file_uri.is_empty() {
        return Err(TranscriptionError("پاسخ آپلود فایل فاقد uri است.".to_string()));
    }

    let mut state = file_obj
        .get("state")
        .and_then(|v| v.as_str())
        .unwrap_or("ACTIVE")
        .to_string();
    let deadline = Instant::now() + Duration::from_secs(180);
    while state == "PROCESSING" && !file_name.is_empty() && Instant::now() < deadline {
        tokio::time::sleep(Duration::from_secs(2)).await;
        let poll = client
            .get(format!("{base_url}/v1beta/{file_name}"))
            .header("x-goog-api-key", api_key)
            .header("Api-Revision", GEMINI_API_REVISION)
            .timeout(Duration::from_secs(30))
            .send()
            .await
            .map_err(|e| TranscriptionError(format!("خطا در بررسی وضعیت فایل: {e}")))?;
        let ps = poll.status().as_u16();
        let pb = poll.text().await.unwrap_or_default();
        if ps >= 400 {
            return Err(TranscriptionError(format!(
                "HTTP {ps}: {}",
                extract_http_error_detail(ps, &pb)
            )));
        }
        let st_val: Value = serde_json::from_str(&pb).unwrap_or(Value::Null);
        state = st_val
            .get("state")
            .and_then(|v| v.as_str())
            .unwrap_or("ACTIVE")
            .to_string();
        if state == "FAILED" {
            return Err(TranscriptionError("پردازش فایل صوتی در سرور ناموفق بود.".to_string()));
        }
    }

    Ok((file_uri, file_name))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    #[test]
    fn utf8_byte_offset_segment_slicing() {
        let text = "امروز Docker";
        let start = "امروز ".len();
        let end = start + "Docker".len();
        let resp = json!({
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "text",
                    "text": text,
                    "annotations": [{
                        "type": "word_info",
                        "start_index": start,
                        "end_index": end,
                        "speaker": "spk:1"
                    }]
                }]
            }]
        });
        let segs = extract_segments(&resp);
        assert_eq!(segs.len(), 1);
        assert_eq!(segs[0].text, "Docker");
        assert_eq!(segs[0].speaker, "spk:1");
    }

    #[tokio::test]
    async fn inline_and_resumable_upload_flow() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let deleted = Arc::new(AtomicBool::new(false));
        let deleted_c = deleted.clone();

        tokio::spawn(async move {
            loop {
                let Ok((mut sock, _)) = listener.accept().await else {
                    break;
                };
                let deleted_c = deleted_c.clone();
                tokio::spawn(async move {
                    let mut buf = vec![0_u8; 65536];
                    let n = sock.read(&mut buf).await.unwrap_or(0);
                    if n == 0 {
                        return;
                    }
                    let req = String::from_utf8_lossy(&buf[..n]);
                    let mut first = req.lines().next().unwrap_or("").split_whitespace();
                    let method = first.next().unwrap_or("");
                    let path = first.next().unwrap_or("");

                    if method == "POST" && path == "/upload/v1beta/files" {
                        let header = format!(
                            "HTTP/1.1 200 OK\r\nX-Goog-Upload-URL: http://{addr}/upload/session/1\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                        );
                        let _ = sock.write_all(header.as_bytes()).await;
                        return;
                    }
                    let resp_body = if method == "POST" && path == "/upload/session/1" {
                        json!({"file": {"name": "files/abc123", "uri": "https://example.invalid/files/abc123", "state": "ACTIVE"}})
                    } else if method == "POST" && path == "/v1beta/interactions" {
                        json!({
                            "id": "int_1",
                            "status": "completed",
                            "steps": [{
                                "type": "model_output",
                                "content": [{
                                    "type": "text",
                                    "text": "سلام Docker خوبی؟",
                                    "annotations": [{
                                        "type": "word_info",
                                        "start_index": 0,
                                        "end_index": "سلام".len(),
                                        "speaker": "spk:0"
                                    }]
                                }]
                            }]
                        })
                    } else if method == "DELETE" && path == "/v1beta/files/abc123" {
                        deleted_c.store(true, Ordering::SeqCst);
                        json!({})
                    } else {
                        json!({})
                    };
                    let bytes = serde_json::to_vec(&resp_body).unwrap();
                    let header = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        bytes.len()
                    );
                    let _ = sock.write_all(header.as_bytes()).await;
                    let _ = sock.write_all(&bytes).await;
                });
            }
        });

        let td = std::env::temp_dir().join(format!("avanovis_tr_{}", uuid::Uuid::new_v4().simple()));
        std::fs::create_dir_all(&td).unwrap();
        let file = td.join("big.mp3");
        std::fs::write(&file, vec![0_u8; 64]).unwrap();

        let res = transcribe_file(
            &file,
            FileTranscribeOptions {
                api_key: "gem-key".to_string(),
                base_url: format!("http://{addr}"),
                inline_limit_bytes: 10,
                diarization: true,
                custom_vocabulary: vec!["Docker".to_string()],
                ..Default::default()
            },
            |_| {},
        )
        .await
        .unwrap();

        assert_eq!(res.text, "سلام Docker خوبی؟");
        assert_eq!(res.segments[0].text, "سلام");
        assert_eq!(res.segments[0].speaker, "spk:0");
        assert!(deleted.load(Ordering::SeqCst));
        let _ = std::fs::remove_dir_all(&td);
    }
}
