pub mod audio;
pub mod cleanup;
pub mod config;
pub mod gemini_live;
pub mod gemini_transcribe;
pub mod shortcut;

pub const APP_NAME: &str = "آوانویس";
pub const APP_NAME_EN: &str = "Avanovis";
pub const APP_ID: &str = "io.github.avanovis.app";
pub const APP_VERSION: &str = "2.0.0";

pub const AUTHOR_NAME: &str = "علی حاجیان (Ali Hajjian)";
pub const AUTHOR_GITHUB_URL: &str = "https://github.com/w15800974-debug";
pub const REPO_URL: &str = "https://github.com/w15800974-debug/avanovis";

pub const MODEL_TRANSCRIBE_LIVE: &str = "gemini-transcribe-live-1";
pub const MODEL_TRANSCRIBE_FILE: &str = "gemini-transcribe-1";
pub const MODEL_CLEANUP_GEMINI_DEFAULT: &str = "gemini-helium";

pub const GEMINI_API_REVISION: &str = "2026-05-20";
pub const GEMINI_REST_BASE: &str = "https://generativelanguage.googleapis.com";
pub const GEMINI_WS_URL: &str = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent";

/// Ensure rustls has a deterministic default crypto provider before any TLS request or WS handshake.
#[allow(deprecated)]
pub fn ensure_crypto_provider() {
    let _ = rustls::crypto::ring::default_provider().install_default();
}

/// Minimal RFC 3986 percent-encoder for query parameters (avoids an extra crate dependency).
pub fn percent_encode_query(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for &b in input.as_bytes() {
        let is_unreserved = b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~');
        if is_unreserved {
            out.push(b as char);
        } else {
            out.push('%');
            let hi = b >> 4;
            let lo = b & 0x0f;
            out.push(if hi < 10 { (b'0' + hi) as char } else { (b'A' + hi - 10) as char });
            out.push(if lo < 10 { (b'0' + lo) as char } else { (b'A' + lo - 10) as char });
        }
    }
    out
}
