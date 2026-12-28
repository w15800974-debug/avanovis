#[cfg(target_os = "linux")]
pub mod linux;
#[cfg(target_os = "windows")]
pub mod windows;

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InsertResult {
    pub copied: bool,
    pub inserted: bool,
    pub backend: String,
}

#[cfg(target_os = "linux")]
pub use linux as current;
#[cfg(target_os = "windows")]
pub use windows as current;

pub fn is_windows() -> bool {
    cfg!(target_os = "windows")
}

pub fn copy_to_clipboard(text: &str) -> bool {
    current::copy_to_clipboard(text)
}

pub fn insert_text(
    text: &str,
    config: &Value,
    on_portal_token: &(dyn Fn(String) + Send + Sync),
) -> InsertResult {
    current::insert_text(text, config, on_portal_token)
}

pub fn diagnostics(shortcut_bound: bool, autostart_enabled: bool) -> Value {
    current::diagnostics(shortcut_bound, autostart_enabled)
}

pub fn apply_pill_native_hints(window: &tauri::WebviewWindow) {
    current::apply_pill_native_hints(window);
}

pub fn start_pill_drag(window: &tauri::WebviewWindow, on_moved: Box<dyn Fn(i32, i32) + Send + Sync>) {
    current::start_pill_drag(window, on_moved);
}

pub fn stop_pill_drag() {
    current::stop_pill_drag();
}
