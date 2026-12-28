use std::collections::{BTreeMap, HashSet};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::RwLock;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use uuid::Uuid;

use crate::MODEL_CLEANUP_GEMINI_DEFAULT;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OpenAiPreset {
    pub label: String,
    pub base_url: String,
    pub hint: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CleanupFlags {
    pub fix_english: bool,
    pub clean_text: bool,
}

impl Default for CleanupFlags {
    fn default() -> Self {
        Self {
            fix_english: false,
            clean_text: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct TranscriptSegment {
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub speaker: String,
    #[serde(default)]
    pub language: String,
    #[serde(default)]
    pub start: String,
    #[serde(default)]
    pub end: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HistoryEntry {
    pub id: String,
    pub created_at: i64,
    pub source: String,
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub duration_sec: f64,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub raw_text: String,
    #[serde(default)]
    pub cleaned_text: String,
    #[serde(default = "default_raw_variant")]
    pub active_variant: String,
    #[serde(default)]
    pub cleanup_flags: CleanupFlags,
    #[serde(default)]
    pub cleanup_meta: Value,
    #[serde(default)]
    pub segments: Vec<TranscriptSegment>,
}

fn default_raw_variant() -> String {
    "raw".to_string()
}

pub fn default_config() -> Value {
    json!({
        "version": 2,
        // Speech-to-text (Gemini)
        "gemini_api_key": "",
        "stt_language_mode": "auto",
        "stt_live_mode": "VERBATIM",
        "stt_file_mode": "verbatim",
        "stt_file_diarization": false,
        "stt_custom_vocabulary": [],
        // System-wide behavior
        "mic_device": "",
        "global_shortcut": "<Super><Alt>r",
        "global_shortcut_enabled": true,
        "auto_paste": true,
        "paste_mode": "ctrl_v",
        "win_input_method": "unicode", // "unicode" | "clipboard_paste"
        "restore_clipboard": false,
        "copy_to_clipboard": true,
        "auto_clean_on_dictation": true,
        "show_floating_pill": true,
        "overlay_pinned": true,
        "overlay_x": -1,
        "overlay_y": -1,
        "minimize_to_tray": true,
        "autostart": false,
        "portal_restore_token": "",
        "notify_on_complete": true,
        // Independent text cleanup engine
        "cleanup_fix_english": true,
        "cleanup_clean_text": true,
        "cleanup_provider": "gemini",
        "cleanup_gemini_api_key": "",
        "cleanup_gemini_model": MODEL_CLEANUP_GEMINI_DEFAULT,
        "cleanup_gemini_thinking": "low",
        "cleanup_openai_base_url": "http://localhost:20128/v1",
        "cleanup_openai_api_key": "",
        "cleanup_openai_model": "",
        "cleanup_openai_reasoning": "default",
        "cleanup_openai_preset": "9router",
        // UI preferences
        "theme": "system",
        "onboarding_dismissed": false,
        "max_history_items": 200,
        "window_width": 1120,
        "window_height": 760
    })
}

pub fn language_codes_for_mode(mode: &str) -> Vec<String> {
    match mode {
        "fa_en" => vec!["fa-IR".to_string(), "en-US".to_string()],
        "fa" => vec!["fa-IR".to_string()],
        "en" => vec!["en-US".to_string()],
        _ => vec![],
    }
}

pub fn openai_presets() -> BTreeMap<String, OpenAiPreset> {
    let mut m = BTreeMap::new();
    m.insert(
        "9router".to_string(),
        OpenAiPreset {
            label: "9Router (محلی)".to_string(),
            base_url: "http://localhost:20128/v1".to_string(),
            hint: "سرور محلی 9Router".to_string(),
        },
    );
    m.insert(
        "ollama".to_string(),
        OpenAiPreset {
            label: "Ollama (محلی)".to_string(),
            base_url: "http://localhost:11434/v1".to_string(),
            hint: "کلید API برای Ollama معمولاً خالی گذاشته می‌شود".to_string(),
        },
    );
    m.insert(
        "lmstudio".to_string(),
        OpenAiPreset {
            label: "LM Studio (محلی)".to_string(),
            base_url: "http://localhost:1234/v1".to_string(),
            hint: "سرور محلی LM Studio".to_string(),
        },
    );
    m.insert(
        "openrouter".to_string(),
        OpenAiPreset {
            label: "OpenRouter (ابری)".to_string(),
            base_url: "https://openrouter.ai/api/v1".to_string(),
            hint: "کلید OpenRouter (sk-or-...)".to_string(),
        },
    );
    m.insert(
        "openai".to_string(),
        OpenAiPreset {
            label: "OpenAI (ابری)".to_string(),
            base_url: "https://api.openai.com/v1".to_string(),
            hint: "کلید OpenAI (sk-...)".to_string(),
        },
    );
    m.insert(
        "custom".to_string(),
        OpenAiPreset {
            label: "سفارشی (Custom)".to_string(),
            base_url: String::new(),
            hint: "هر آدرس Base URL سازگار با OpenAI".to_string(),
        },
    );
    m
}

pub fn suggested_tech_vocab() -> Vec<String> {
    [
        "API",
        "Docker",
        "Kubernetes",
        "Git",
        "GitHub",
        "GitHub Actions",
        "Python",
        "Rust",
        "Tauri",
        "JavaScript",
        "TypeScript",
        "React",
        "Next.js",
        "Node.js",
        "Linux",
        "Ubuntu",
        "Wayland",
        "Windows",
        "PostgreSQL",
        "Redis",
        "JSON",
        "REST",
        "GraphQL",
        "WebSocket",
        "CI/CD",
        "Gemini",
        "OpenAI",
        "OpenRouter",
        "Ollama",
        "9Router",
        "CLI",
        "SDK",
        "LLM",
    ]
    .iter()
    .map(|s| (*s).to_string())
    .collect()
}

pub fn get_config_dir() -> PathBuf {
    #[cfg(target_os = "windows")]
    let path = dirs::config_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Avanovis");

    #[cfg(not(target_os = "windows"))]
    let path = dirs::config_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("avanovis");

    let _ = fs::create_dir_all(&path);
    path
}

pub fn get_data_dir() -> PathBuf {
    #[cfg(target_os = "windows")]
    let path = dirs::data_local_dir()
        .or_else(dirs::config_dir)
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Avanovis");

    #[cfg(not(target_os = "windows"))]
    let path = dirs::data_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("avanovis");

    let _ = fs::create_dir_all(&path);
    path
}

pub fn normalize_vocab(raw: &Value) -> Vec<String> {
    let Some(arr) = raw.as_array() else {
        return Vec::new();
    };
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for item in arr {
        let term = match item {
            Value::String(s) => s.trim().to_string(),
            other => other.to_string().trim_matches('"').trim().to_string(),
        };
        if !term.is_empty() && seen.insert(term.clone()) {
            out.push(term);
        }
        if out.len() >= 1000 {
            break;
        }
    }
    out
}

pub fn atomic_write_json(path: &Path, payload: &Value) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp_name = format!(
        ".{}.{}.tmp",
        path.file_name().and_then(|n| n.to_str()).unwrap_or("data"),
        Uuid::new_v4().simple()
    );
    let tmp_path = path.with_file_name(tmp_name);
    let bytes = serde_json::to_vec_pretty(payload)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;

    let write_res = (|| -> std::io::Result<()> {
        let mut file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&tmp_path)?;
        file.write_all(&bytes)?;
        file.sync_all()?;
        drop(file);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&tmp_path, fs::Permissions::from_mode(0o600));
        }
        fs::rename(&tmp_path, path)?;
        Ok(())
    })();

    if write_res.is_err() {
        let _ = fs::remove_file(&tmp_path);
    }
    write_res
}

fn coerce_field(key: &str, default_val: &Value, candidate: &Value) -> Option<Value> {
    if candidate.is_null() {
        return None;
    }
    if default_val.is_boolean() {
        return Some(Value::Bool(match candidate {
            Value::Bool(b) => *b,
            Value::Number(n) => n.as_i64().unwrap_or(0) != 0,
            Value::String(s) => matches!(s.trim().to_lowercase().as_str(), "true" | "1" | "yes"),
            _ => false,
        }));
    }
    if default_val.is_i64() || default_val.is_u64() {
        let parsed = candidate
            .as_i64()
            .or_else(|| candidate.as_f64().map(|f| f as i64))
            .or_else(|| candidate.as_str().and_then(|s| s.trim().parse::<i64>().ok()))?;
        let val = if key == "overlay_x" || key == "overlay_y" {
            parsed
        } else {
            parsed.max(1)
        };
        return Some(json!(val));
    }
    if key == "stt_custom_vocabulary" {
        return Some(json!(normalize_vocab(candidate)));
    }
    if default_val.is_string() {
        let s = match candidate {
            Value::String(st) => st.clone(),
            other => other.to_string().trim_matches('"').to_string(),
        };
        let normalized = if key.contains("key") || key.contains("url") || key.contains("model") {
            s.trim().to_string()
        } else {
            s
        };
        return Some(Value::String(normalized));
    }
    Some(candidate.clone())
}

pub struct ConfigStore {
    path: PathBuf,
    data: RwLock<Value>,
}

impl ConfigStore {
    pub fn new(path: Option<PathBuf>) -> Self {
        let p = path.unwrap_or_else(|| get_config_dir().join("config.json"));
        let store = Self {
            path: p,
            data: RwLock::new(default_config()),
        };
        store.load();
        store
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn load(&self) -> Value {
        let defaults = default_config();
        let mut merged = defaults.as_object().cloned().unwrap_or_else(Map::new);

        if self.path.exists() {
            if let Ok(raw_text) = fs::read_to_string(&self.path) {
                if let Ok(Value::Object(raw_obj)) = serde_json::from_str::<Value>(&raw_text) {
                    if let Some(def_obj) = defaults.as_object() {
                        for (k, def_val) in def_obj {
                            if let Some(raw_val) = raw_obj.get(k) {
                                if let Some(coerced) = coerce_field(k, def_val, raw_val) {
                                    merged.insert(k.clone(), coerced);
                                }
                            }
                        }
                    }
                    // Tightening legacy file permissions to 0600 on Unix
                    #[cfg(unix)]
                    {
                        use std::os::unix::fs::PermissionsExt;
                        if let Ok(meta) = fs::metadata(&self.path) {
                            let mode = meta.permissions().mode() & 0o777;
                            if mode & 0o077 != 0 {
                                let _ = fs::set_permissions(&self.path, fs::Permissions::from_mode(0o600));
                            }
                        }
                    }
                }
            }
        }
        // Keep schema version synced to v2
        merged.insert("version".to_string(), json!(2));
        let val = Value::Object(merged);
        if let Ok(mut guard) = self.data.write() {
            *guard = val.clone();
        }
        val
    }

    pub fn get_all(&self) -> Value {
        self.data.read().map(|g| g.clone()).unwrap_or_else(|_| default_config())
    }

    pub fn get_str(&self, key: &str) -> String {
        self.data
            .read()
            .ok()
            .and_then(|g| g.get(key).and_then(|v| v.as_str()).map(|s| s.to_string()))
            .unwrap_or_default()
    }

    pub fn get_bool(&self, key: &str, fallback: bool) -> bool {
        self.data
            .read()
            .ok()
            .and_then(|g| g.get(key).and_then(|v| v.as_bool()))
            .unwrap_or(fallback)
    }

    pub fn get_i64(&self, key: &str, fallback: i64) -> i64 {
        self.data
            .read()
            .ok()
            .and_then(|g| g.get(key).and_then(|v| v.as_i64()))
            .unwrap_or(fallback)
    }

    pub fn get_vocab(&self) -> Vec<String> {
        self.data
            .read()
            .ok()
            .and_then(|g| g.get("stt_custom_vocabulary").map(normalize_vocab))
            .unwrap_or_default()
    }

    pub fn language_codes(&self) -> Vec<String> {
        let mode = self.get_str("stt_language_mode");
        language_codes_for_mode(&mode)
    }

    pub fn effective_cleanup_gemini_key(&self) -> String {
        let dedicated = self.get_str("cleanup_gemini_api_key");
        if !dedicated.trim().is_empty() {
            return dedicated.trim().to_string();
        }
        self.get_str("gemini_api_key").trim().to_string()
    }

    pub fn update(&self, patch: &Value) -> std::io::Result<Value> {
        let defaults = default_config();
        let def_obj = defaults.as_object();
        let updated = {
            let mut guard = self.data.write().map_err(|_| {
                std::io::Error::new(std::io::ErrorKind::Other, "config lock poisoned")
            })?;
            if let (Some(target), Some(patch_obj), Some(defs)) =
                (guard.as_object_mut(), patch.as_object(), def_obj)
            {
                for (k, v) in patch_obj {
                    if let Some(def_val) = defs.get(k) {
                        if let Some(coerced) = coerce_field(k, def_val, v) {
                            target.insert(k.clone(), coerced);
                        } else if def_val.is_string() && v.is_null() {
                            target.insert(k.clone(), Value::String(String::new()));
                        }
                    }
                }
            }
            guard.clone()
        };
        atomic_write_json(&self.path, &updated)?;
        Ok(updated)
    }
}

pub struct HistoryStore {
    path: PathBuf,
    max_items: usize,
    items: RwLock<Vec<HistoryEntry>>,
}

impl HistoryStore {
    pub fn new(path: Option<PathBuf>, max_items: usize) -> Self {
        let p = path.unwrap_or_else(|| get_data_dir().join("history.json"));
        let store = Self {
            path: p,
            max_items: max_items.max(10),
            items: RwLock::new(Vec::new()),
        };
        store.load();
        store
    }

    pub fn load(&self) -> Vec<HistoryEntry> {
        let loaded: Vec<HistoryEntry> = if self.path.exists() {
            fs::read_to_string(&self.path)
                .ok()
                .and_then(|s| serde_json::from_str::<Vec<Value>>(&s).ok())
                .map(|arr| {
                    arr.into_iter()
                        .filter_map(|v| {
                            let obj = v.as_object()?;
                            let id = obj.get("id")?.as_str()?;
                            if id.is_empty() {
                                return None;
                            }
                            serde_json::from_value::<HistoryEntry>(v).ok()
                        })
                        .collect()
                })
                .unwrap_or_default()
        } else {
            Vec::new()
        };
        if let Ok(mut guard) = self.items.write() {
            *guard = loaded.clone();
        }
        loaded
    }

    fn save_items(&self, list: &mut Vec<HistoryEntry>) -> std::io::Result<()> {
        if list.len() > self.max_items {
            list.truncate(self.max_items);
        }
        let val = serde_json::to_value(&*list)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        atomic_write_json(&self.path, &val)
    }

    pub fn list_items(&self) -> Vec<HistoryEntry> {
        self.items.read().map(|g| g.clone()).unwrap_or_default()
    }

    pub fn get_item(&self, item_id: &str) -> Option<HistoryEntry> {
        self.items
            .read()
            .ok()
            .and_then(|g| g.iter().find(|x| x.id == item_id).cloned())
    }

    #[allow(clippy::too_many_arguments)]
    pub fn add_item(
        &self,
        raw_text: String,
        cleaned_text: String,
        active_variant: &str,
        source: &str,
        filename: String,
        duration_sec: f64,
        cleanup_flags: CleanupFlags,
        cleanup_meta: Value,
        segments: Vec<TranscriptSegment>,
        model: String,
    ) -> std::io::Result<HistoryEntry> {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs() as i64)
            .unwrap_or(0);
        let variant = if active_variant == "cleaned" && !cleaned_text.is_empty() {
            "cleaned".to_string()
        } else {
            "raw".to_string()
        };
        let entry = HistoryEntry {
            id: Uuid::new_v4().simple().to_string()[..12].to_string(),
            created_at: now,
            source: source.to_string(),
            filename,
            duration_sec: (duration_sec.max(0.0) * 100.0).round() / 100.0,
            model,
            raw_text,
            cleaned_text,
            active_variant: variant,
            cleanup_flags,
            cleanup_meta,
            segments,
        };
        let mut guard = self
            .items
            .write()
            .map_err(|_| std::io::Error::new(std::io::ErrorKind::Other, "history lock poisoned"))?;
        guard.insert(0, entry.clone());
        self.save_items(&mut guard)?;
        Ok(entry)
    }

    pub fn update_item(&self, item_id: &str, patch: &Value) -> std::io::Result<Option<HistoryEntry>> {
        let mut guard = self
            .items
            .write()
            .map_err(|_| std::io::Error::new(std::io::ErrorKind::Other, "history lock poisoned"))?;
        let Some(entry) = guard.iter_mut().find(|x| x.id == item_id) else {
            return Ok(None);
        };
        if let Some(obj) = patch.as_object() {
            if let Some(v) = obj.get("raw_text").and_then(|x| x.as_str()) {
                entry.raw_text = v.to_string();
            }
            if let Some(v) = obj.get("cleaned_text").and_then(|x| x.as_str()) {
                entry.cleaned_text = v.to_string();
            }
            if let Some(v) = obj.get("active_variant").and_then(|x| x.as_str()) {
                entry.active_variant = v.to_string();
            }
            if let Some(v) = obj.get("cleanup_flags") {
                if let Ok(flags) = serde_json::from_value::<CleanupFlags>(v.clone()) {
                    entry.cleanup_flags = flags;
                }
            }
            if let Some(v) = obj.get("cleanup_meta") {
                entry.cleanup_meta = v.clone();
            }
            if let Some(v) = obj.get("segments") {
                if let Ok(segs) = serde_json::from_value::<Vec<TranscriptSegment>>(v.clone()) {
                    entry.segments = segs;
                }
            }
        }
        if entry.active_variant == "cleaned" && entry.cleaned_text.is_empty() {
            entry.active_variant = "raw".to_string();
        }
        let updated = entry.clone();
        self.save_items(&mut guard)?;
        Ok(Some(updated))
    }

    pub fn delete_item(&self, item_id: &str) -> std::io::Result<bool> {
        let mut guard = self
            .items
            .write()
            .map_err(|_| std::io::Error::new(std::io::ErrorKind::Other, "history lock poisoned"))?;
        let before = guard.len();
        guard.retain(|x| x.id != item_id);
        let removed = guard.len() != before;
        if removed {
            self.save_items(&mut guard)?;
        }
        Ok(removed)
    }

    pub fn clear(&self) -> std::io::Result<()> {
        let mut guard = self
            .items
            .write()
            .map_err(|_| std::io::Error::new(std::io::ErrorKind::Other, "history lock poisoned"))?;
        guard.clear();
        self.save_items(&mut guard)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(label: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!("avanovis_test_{}_{}", label, Uuid::new_v4().simple()));
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn config_permissions_and_vocab_normalization() {
        let td = temp_dir("cfg");
        let cfg_path = td.join("config.json");
        let store = ConfigStore::new(Some(cfg_path.clone()));
        store
            .update(&json!({
                "gemini_api_key": "  secret-123  ",
                "stt_custom_vocabulary": ["Docker", " Docker ", "", "API"],
                "overlay_pinned": true,
                "overlay_x": 140,
                "overlay_y": 80,
                "win_input_method": "clipboard_paste"
            }))
            .unwrap();

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&cfg_path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }

        let reloaded = ConfigStore::new(Some(cfg_path));
        assert_eq!(reloaded.get_str("gemini_api_key"), "secret-123");
        assert_eq!(reloaded.get_vocab(), vec!["Docker", "API"]);
        assert!(reloaded.get_bool("overlay_pinned", false));
        assert_eq!(reloaded.get_i64("overlay_x", -1), 140);
        assert_eq!(reloaded.get_i64("overlay_y", -1), 80);
        assert_eq!(reloaded.get_str("win_input_method"), "clipboard_paste");
        let _ = fs::remove_dir_all(&td);
    }

    #[test]
    fn history_preserves_raw_and_reverts() {
        let td = temp_dir("hist");
        let store = HistoryStore::new(Some(td.join("history.json")), 10);
        let entry = store
            .add_item(
                "امم داکر".to_string(),
                "Docker".to_string(),
                "cleaned",
                "live",
                String::new(),
                3.5,
                CleanupFlags {
                    fix_english: true,
                    clean_text: true,
                },
                json!({}),
                vec![],
                "gemini-transcribe-live-1".to_string(),
            )
            .unwrap();
        assert_eq!(entry.active_variant, "cleaned");

        let reverted = store
            .update_item(&entry.id, &json!({ "active_variant": "raw" }))
            .unwrap()
            .unwrap();
        assert_eq!(reverted.active_variant, "raw");
        assert_eq!(reverted.raw_text, "امم داکر");
        assert_eq!(reverted.cleaned_text, "Docker");
        assert!(store.delete_item(&entry.id).unwrap());
        assert!(store.list_items().is_empty());
        let _ = fs::remove_dir_all(&td);
    }

    #[test]
    fn loads_v1_config_compatibly() {
        let td = temp_dir("v1");
        let p = td.join("config.json");
        fs::write(
            &p,
            r#"{"version":1,"gemini_api_key":"k-old","cleanup_provider":"openai_compat","theme":"dark"}"#,
        )
        .unwrap();
        let store = ConfigStore::new(Some(p));
        assert_eq!(store.get_str("gemini_api_key"), "k-old");
        assert_eq!(store.get_str("cleanup_provider"), "openai_compat");
        assert_eq!(store.get_str("theme"), "dark");
        assert_eq!(store.get_str("win_input_method"), "unicode");
        assert!(!store.get_bool("onboarding_dismissed", true));
        let _ = fs::remove_dir_all(&td);
    }
}
