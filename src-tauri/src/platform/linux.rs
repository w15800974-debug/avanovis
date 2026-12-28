//! Linux Wayland & X11 integration: RemoteDesktop Portal (zbus), wl-copy/xclip, ydotool/wtype/xdotool, GNOME shortcuts, GTK pill hints.

use std::collections::HashMap;
use std::io::Write;
use std::process::{Command, Stdio};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use avanovis_core::shortcut::{format_gsettings_array, parse_gsettings_array};
use futures_util::StreamExt;
use serde_json::{json, Value};
use tauri::WebviewWindow;
use uuid::Uuid;
use zbus::match_rule::MatchRule;
use zbus::zvariant::{OwnedObjectPath, Value as ZValue};
use zbus::{Connection, MessageStream};

use super::InsertResult;

const GNOME_MEDIA_KEYS_SCHEMA: &str = "org.gnome.settings-daemon.plugins.media-keys";
const GNOME_CUSTOM_KEY_SCHEMA: &str = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding";
const AVANOVIS_KEY_PATH: &str = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/avanovis/";

const PORTAL_DEST: &str = "org.freedesktop.portal.Desktop";
const PORTAL_PATH: &str = "/org/freedesktop/portal/desktop";
const PORTAL_IFACE: &str = "org.freedesktop.portal.RemoteDesktop";

const EVDEV_LEFTCTRL: i32 = 29;
const EVDEV_LEFTSHIFT: i32 = 42;
const EVDEV_V: i32 = 47;

struct PortalState {
    session_handle: Option<String>,
    conn: Option<Connection>,
}

fn portal_state() -> &'static Mutex<PortalState> {
    static STATE: OnceLock<Mutex<PortalState>> = OnceLock::new();
    STATE.get_or_init(|| {
        Mutex::new(PortalState {
            session_handle: None,
            conn: None,
        })
    })
}

fn which_exists(bin: &str) -> bool {
    std::env::var_os("PATH")
        .map(|paths| std::env::split_paths(&paths).any(|p| p.join(bin).is_file()))
        .unwrap_or(false)
}

pub fn detect_session_type() -> String {
    let st = std::env::var("XDG_SESSION_TYPE")
        .unwrap_or_default()
        .trim()
        .to_ascii_lowercase();
    if st == "wayland" || st == "x11" {
        return st;
    }
    if std::env::var_os("WAYLAND_DISPLAY").is_some() {
        return "wayland".to_string();
    }
    if std::env::var_os("DISPLAY").is_some() {
        return "x11".to_string();
    }
    "unknown".to_string()
}

pub fn detect_desktop() -> String {
    std::env::var("XDG_CURRENT_DESKTOP")
        .or_else(|_| std::env::var("DESKTOP_SESSION"))
        .unwrap_or_default()
        .trim()
        .to_string()
}

pub fn is_gnome_desktop() -> bool {
    let d = detect_desktop().to_ascii_lowercase();
    d.contains("gnome") || d.contains("ubuntu") || d.contains("unity")
}

pub fn get_avanovis_command() -> String {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(s) = exe.to_str() {
            return s.to_string();
        }
    }
    "avanovis".to_string()
}

fn run_gsettings(args: &[&str]) -> Option<std::process::Output> {
    if !which_exists("gsettings") {
        return None;
    }
    Command::new("gsettings").args(args).output().ok()
}

pub fn get_gnome_shortcut_status() -> Value {
    if !is_gnome_desktop() || !which_exists("gsettings") {
        return json!({ "supported": false, "bound": false, "binding": "", "command": "" });
    }
    let Some(res) = run_gsettings(&["get", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings"]) else {
        return json!({ "supported": false, "bound": false, "binding": "", "command": "" });
    };
    if !res.status.success() {
        return json!({ "supported": false, "bound": false, "binding": "", "command": "" });
    }
    let entries = parse_gsettings_array(&String::from_utf8_lossy(&res.stdout));
    if !entries.iter().any(|e| e == AVANOVIS_KEY_PATH) {
        return json!({ "supported": true, "bound": false, "binding": "", "command": "" });
    }
    let schema = format!("{GNOME_CUSTOM_KEY_SCHEMA}:{AVANOVIS_KEY_PATH}");
    let binding = run_gsettings(&["get", &schema, "binding"])
        .filter(|o| o.status.success())
        .map(|o| {
            String::from_utf8_lossy(&o.stdout)
                .trim()
                .trim_matches(&['\'', '"'][..])
                .to_string()
        })
        .unwrap_or_default();
    let command = run_gsettings(&["get", &schema, "command"])
        .filter(|o| o.status.success())
        .map(|o| {
            String::from_utf8_lossy(&o.stdout)
                .trim()
                .trim_matches(&['\'', '"'][..])
                .to_string()
        })
        .unwrap_or_default();
    json!({
        "supported": true,
        "bound": !binding.is_empty(),
        "binding": binding,
        "command": command
    })
}

pub fn apply_gnome_shortcut(binding: &str, enabled: bool) -> Value {
    if !is_gnome_desktop() || !which_exists("gsettings") {
        return json!({
            "ok": false,
            "error": "ثبت خودکار شورتکات فقط روی میزکار GNOME/Ubuntu فعال است. در سایر محیط‌ها از دستور CLI استفاده کنید."
        });
    }
    let Some(res) = run_gsettings(&["get", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings"]) else {
        return json!({ "ok": false, "error": "امکان خواندن تنظیمات شورتکات GNOME وجود ندارد." });
    };
    if !res.status.success() {
        return json!({ "ok": false, "error": "امکان خواندن تنظیمات شورتکات GNOME وجود ندارد." });
    }
    let mut entries = parse_gsettings_array(&String::from_utf8_lossy(&res.stdout));
    let schema = format!("{GNOME_CUSTOM_KEY_SCHEMA}:{AVANOVIS_KEY_PATH}");

    if !enabled || binding.trim().is_empty() {
        if entries.iter().any(|e| e == AVANOVIS_KEY_PATH) {
            entries.retain(|e| e != AVANOVIS_KEY_PATH);
            let arr = format_gsettings_array(&entries);
            let _ = run_gsettings(&["set", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings", &arr]);
        }
        return json!({ "ok": true, "bound": false, "binding": "" });
    }

    let cmd = format!("{} --toggle-record", get_avanovis_command());
    if !entries.iter().any(|e| e == AVANOVIS_KEY_PATH) {
        entries.push(AVANOVIS_KEY_PATH.to_string());
        let arr = format_gsettings_array(&entries);
        let Some(sr) = run_gsettings(&["set", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings", &arr]) else {
            return json!({ "ok": false, "error": "ثبت مسیر شورتکات در GNOME ناموفق بود." });
        };
        if !sr.status.success() {
            return json!({ "ok": false, "error": "ثبت مسیر شورتکات در GNOME ناموفق بود." });
        }
    }

    for (key, val) in [
        ("name", "آوانویس - ضبط سریع"),
        ("command", cmd.as_str()),
        ("binding", binding.trim()),
    ] {
        let Some(r) = run_gsettings(&["set", &schema, key, val]) else {
            return json!({ "ok": false, "error": format!("خطا در ثبت {key}") });
        };
        if !r.status.success() {
            let err = String::from_utf8_lossy(&r.stderr).trim().to_string();
            return json!({ "ok": false, "error": format!("خطا در ثبت {key}: {err}") });
        }
    }

    json!({ "ok": true, "bound": true, "binding": binding.trim(), "command": cmd })
}

pub fn copy_to_clipboard(text: &str) -> bool {
    if text.is_empty() {
        return false;
    }
    let session = detect_session_type();
    let bytes = text.as_bytes();

    let try_pipe = |bin: &str, args: &[&str]| -> bool {
        if !which_exists(bin) {
            return false;
        }
        let Ok(mut child) = Command::new(bin)
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        else {
            return false;
        };
        if let Some(mut stdin) = child.stdin.take() {
            if stdin.write_all(bytes).is_err() {
                let _ = child.kill();
                return false;
            }
        }
        child.wait().map(|s| s.success()).unwrap_or(false)
    };

    if session == "wayland" && try_pipe("wl-copy", &["--type", "text/plain;charset=utf-8"]) {
        return true;
    }
    if try_pipe("xclip", &["-selection", "clipboard", "-in"]) {
        return true;
    }
    if try_pipe("xsel", &["--clipboard", "--input"]) {
        return true;
    }
    false
}

pub fn read_clipboard() -> Option<String> {
    let session = detect_session_type();
    if session == "wayland" && which_exists("wl-paste") {
        if let Ok(out) = Command::new("wl-paste")
            .args(["--no-newline", "--type", "text/plain;charset=utf-8"])
            .output()
        {
            if out.status.success() {
                return Some(String::from_utf8_lossy(&out.stdout).to_string());
            }
        }
    }
    if which_exists("xclip") {
        if let Ok(out) = Command::new("xclip")
            .args(["-selection", "clipboard", "-out"])
            .output()
        {
            if out.status.success() {
                return Some(String::from_utf8_lossy(&out.stdout).to_string());
            }
        }
    }
    None
}

fn is_ydotool_usable() -> bool {
    if !which_exists("ydotool") {
        return false;
    }
    if let Ok(meta) = std::fs::metadata("/dev/uinput") {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o222 != 0 {
            return true;
        }
    }
    let uid = std::env::var("UID").unwrap_or_else(|_| "1000".to_string());
    let env_sock = std::env::var("YDOTOOL_SOCKET").unwrap_or_default();
    let candidates = [
        env_sock,
        format!("/run/user/{uid}/.ydotool_socket"),
        "/tmp/.ydotool_socket".to_string(),
    ];
    candidates.iter().any(|p| !p.is_empty() && std::path::Path::new(p).exists())
}

fn trigger_ydotool(shift: bool) -> bool {
    if !is_ydotool_usable() {
        return false;
    }
    let is_v1 = Command::new("ydotool")
        .args(["key", "--help"])
        .output()
        .map(|o| {
            let txt = format!(
                "{}{}",
                String::from_utf8_lossy(&o.stdout),
                String::from_utf8_lossy(&o.stderr)
            )
            .to_ascii_lowercase();
            txt.contains("keycode") || txt.contains(":state") || txt.contains("29:1")
        })
        .unwrap_or(false);

    let seq: Vec<&str> = if is_v1 {
        if shift {
            vec!["29:1", "42:1", "47:1", "47:0", "42:0", "29:0"]
        } else {
            vec!["29:1", "47:1", "47:0", "29:0"]
        }
    } else if shift {
        vec!["ctrl+shift+v"]
    } else {
        vec!["ctrl+v"]
    };

    Command::new("ydotool")
        .arg("key")
        .args(seq)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

fn trigger_wtype(shift: bool) -> bool {
    if !which_exists("wtype") || is_gnome_desktop() {
        return false;
    }
    let mut args = vec!["-M", "ctrl"];
    if shift {
        args.extend(["-M", "shift"]);
    }
    args.extend(["-k", "v"]);
    if shift {
        args.extend(["-m", "shift"]);
    }
    args.extend(["-m", "ctrl"]);
    Command::new("wtype")
        .args(args)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

fn trigger_xdotool(shift: bool) -> bool {
    if !which_exists("xdotool") {
        return false;
    }
    let combo = if shift { "ctrl+shift+v" } else { "ctrl+v" };
    Command::new("xdotool")
        .args(["key", "--clearmodifiers", combo])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

pub fn portal_is_available() -> bool {
    if detect_session_type() != "wayland" {
        return false;
    }
    Command::new("gdbus")
        .args([
            "call",
            "--session",
            "--dest",
            PORTAL_DEST,
            "--object-path",
            PORTAL_PATH,
            "--method",
            "org.freedesktop.DBus.Properties.Get",
            PORTAL_IFACE,
            "AvailableDeviceTypes",
        ])
        .output()
        .map(|o| {
            o.status.success() && {
                let s = String::from_utf8_lossy(&o.stdout);
                s.contains("uint32 1")
                    || s.contains("uint32 3")
                    || s.contains("uint32 5")
                    || s.contains("uint32 7")
            }
        })
        .unwrap_or(false)
}

pub fn portal_is_ready() -> bool {
    portal_state()
        .lock()
        .map(|s| s.session_handle.is_some())
        .unwrap_or(false)
}

pub async fn authorize_portal_async(restore_token: &str) -> Result<String, String> {
    let conn = Connection::session()
        .await
        .map_err(|e| format!("اتصال به D-Bus session ناموفق بود: {e}"))?;
    let unique = conn
        .unique_name()
        .map(|u| u.as_str().trim_start_matches(':').replace('.', "_"))
        .unwrap_or_default();

    // 1. CreateSession
    let tok1 = format!("avanovis_{}", &Uuid::new_v4().simple().to_string()[..12]);
    let sess_tok = format!("avanovis_s_{}", &Uuid::new_v4().simple().to_string()[..10]);
    let req1_path = format!("/org/freedesktop/portal/desktop/request/{unique}/{tok1}");
    let rule1 = MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(PORTAL_DEST)
        .map_err(|e| e.to_string())?
        .interface("org.freedesktop.portal.Request")
        .map_err(|e| e.to_string())?
        .member("Response")
        .map_err(|e| e.to_string())?
        .path(req1_path.as_str())
        .map_err(|e| e.to_string())?
        .build();
    let mut s1 = MessageStream::for_match_rule(rule1, &conn, Some(4))
        .await
        .map_err(|e| e.to_string())?;
    let mut opts1: HashMap<&str, ZValue<'_>> = HashMap::new();
    opts1.insert("handle_token", ZValue::from(tok1.as_str()));
    opts1.insert("session_handle_token", ZValue::from(sess_tok.as_str()));
    let _reply1 = conn
        .call_method(
            Some(PORTAL_DEST),
            PORTAL_PATH,
            Some(PORTAL_IFACE),
            "CreateSession",
            &(opts1,),
        )
        .await
        .map_err(|e| format!("CreateSession ناموفق بود: {e}"))?;
    let (code1, res1) = tokio::time::timeout(Duration::from_secs(15), s1.next())
        .await
        .map_err(|_| "مهلت CreateSession تمام شد.".to_string())?
        .ok_or_else(|| "سیگنال CreateSession دریافت نشد.".to_string())?
        .map_err(|e| e.to_string())?
        .body()
        .deserialize::<(u32, HashMap<String, zbus::zvariant::OwnedValue>)>()
        .map_err(|e| e.to_string())?;
    if code1 != 0 {
        return Err("ایجاد نشست RemoteDesktop ناموفق بود.".to_string());
    }
    let session_handle: String = res1
        .get("session_handle")
        .and_then(|v| match &**v {
            ZValue::Str(s) => Some(s.to_string()),
            ZValue::ObjectPath(p) => Some(p.to_string()),
            _ => None,
        })
        .ok_or_else(|| "پاسخ Portal فاقد session_handle است.".to_string())?;
    let sess_obj = OwnedObjectPath::try_from(session_handle.clone()).map_err(|e| e.to_string())?;

    // 2. SelectDevices
    let tok2 = format!("avanovis_{}", &Uuid::new_v4().simple().to_string()[..12]);
    let req2_path = format!("/org/freedesktop/portal/desktop/request/{unique}/{tok2}");
    let rule2 = MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(PORTAL_DEST)
        .map_err(|e| e.to_string())?
        .interface("org.freedesktop.portal.Request")
        .map_err(|e| e.to_string())?
        .member("Response")
        .map_err(|e| e.to_string())?
        .path(req2_path.as_str())
        .map_err(|e| e.to_string())?
        .build();
    let mut s2 = MessageStream::for_match_rule(rule2, &conn, Some(4))
        .await
        .map_err(|e| e.to_string())?;
    let mut opts2: HashMap<&str, ZValue<'_>> = HashMap::new();
    opts2.insert("handle_token", ZValue::from(tok2.as_str()));
    opts2.insert("types", ZValue::from(1_u32)); // Keyboard only
    opts2.insert("persist_mode", ZValue::from(2_u32)); // Persist until revoked
    if !restore_token.is_empty() {
        opts2.insert("restore_token", ZValue::from(restore_token));
    }
    let _reply2 = conn
        .call_method(
            Some(PORTAL_DEST),
            PORTAL_PATH,
            Some(PORTAL_IFACE),
            "SelectDevices",
            &(&sess_obj, opts2),
        )
        .await
        .map_err(|e| format!("SelectDevices ناموفق بود: {e}"))?;
    let (code2, _) = tokio::time::timeout(Duration::from_secs(15), s2.next())
        .await
        .map_err(|_| "مهلت SelectDevices تمام شد.".to_string())?
        .ok_or_else(|| "سیگنال SelectDevices دریافت نشد.".to_string())?
        .map_err(|e| e.to_string())?
        .body()
        .deserialize::<(u32, HashMap<String, zbus::zvariant::OwnedValue>)>()
        .map_err(|e| e.to_string())?;
    if code2 != 0 {
        return Err("انتخاب دستگاه صفحه‌کلید در Portal ناموفق بود.".to_string());
    }

    // 3. Start (triggers GNOME one-time prompt if restore_token is empty/expired)
    let tok3 = format!("avanovis_{}", &Uuid::new_v4().simple().to_string()[..12]);
    let req3_path = format!("/org/freedesktop/portal/desktop/request/{unique}/{tok3}");
    let rule3 = MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(PORTAL_DEST)
        .map_err(|e| e.to_string())?
        .interface("org.freedesktop.portal.Request")
        .map_err(|e| e.to_string())?
        .member("Response")
        .map_err(|e| e.to_string())?
        .path(req3_path.as_str())
        .map_err(|e| e.to_string())?
        .build();
    let mut s3 = MessageStream::for_match_rule(rule3, &conn, Some(4))
        .await
        .map_err(|e| e.to_string())?;
    let mut opts3: HashMap<&str, ZValue<'_>> = HashMap::new();
    opts3.insert("handle_token", ZValue::from(tok3.as_str()));
    let _reply3 = conn
        .call_method(
            Some(PORTAL_DEST),
            PORTAL_PATH,
            Some(PORTAL_IFACE),
            "Start",
            &(&sess_obj, "", opts3),
        )
        .await
        .map_err(|e| format!("Start ناموفق بود: {e}"))?;
    let (code3, res3) = tokio::time::timeout(Duration::from_secs(90), s3.next())
        .await
        .map_err(|_| "پاسخ مجوز Wayland RemoteDesktop دریافت نشد.".to_string())?
        .ok_or_else(|| "سیگنال Start دریافت نشد.".to_string())?
        .map_err(|e| e.to_string())?
        .body()
        .deserialize::<(u32, HashMap<String, zbus::zvariant::OwnedValue>)>()
        .map_err(|e| e.to_string())?;
    if code3 != 0 {
        return Err("کاربر مجوز جای‌گذاری خودکار Wayland را لغو یا رد کرد.".to_string());
    }

    let new_token = res3
        .get("restore_token")
        .and_then(|v| match &**v {
            ZValue::Str(s) => Some(s.to_string()),
            _ => None,
        })
        .unwrap_or_default();

    if let Ok(mut guard) = portal_state().lock() {
        guard.session_handle = Some(session_handle);
        guard.conn = Some(conn);
    }
    Ok(new_token)
}

fn portal_send_paste_sync(shift: bool) -> bool {
    let (sess, conn) = {
        let Ok(guard) = portal_state().lock() else {
            return false;
        };
        let (Some(s), Some(c)) = (guard.session_handle.clone(), guard.conn.clone()) else {
            return false;
        };
        (s, c)
    };
    let Ok(sess_obj) = OwnedObjectPath::try_from(sess) else {
        return false;
    };
    let Ok(rt) = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    else {
        return false;
    };

    let res = rt.block_on(async move {
        let empty_opts: HashMap<&str, ZValue<'_>> = HashMap::new();
        async fn press(
            conn: &Connection,
            sess_obj: &OwnedObjectPath,
            opts: &HashMap<&str, ZValue<'_>>,
            code: i32,
            state: u32,
        ) -> zbus::Result<()> {
            conn.call_method(
                Some(PORTAL_DEST),
                PORTAL_PATH,
                Some(PORTAL_IFACE),
                "NotifyKeyboardKeycode",
                &(sess_obj, opts, code, state),
            )
            .await?;
            Ok(())
        }
        press(&conn, &sess_obj, &empty_opts, EVDEV_LEFTCTRL, 1).await?;
        if shift {
            press(&conn, &sess_obj, &empty_opts, EVDEV_LEFTSHIFT, 1).await?;
        }
        tokio::time::sleep(Duration::from_millis(15)).await;
        press(&conn, &sess_obj, &empty_opts, EVDEV_V, 1).await?;
        tokio::time::sleep(Duration::from_millis(20)).await;
        press(&conn, &sess_obj, &empty_opts, EVDEV_V, 0).await?;
        if shift {
            press(&conn, &sess_obj, &empty_opts, EVDEV_LEFTSHIFT, 0).await?;
        }
        press(&conn, &sess_obj, &empty_opts, EVDEV_LEFTCTRL, 0).await?;
        Ok::<(), zbus::Error>(())
    });

    if res.is_err() {
        if let Ok(mut guard) = portal_state().lock() {
            guard.session_handle = None;
        }
        return false;
    }
    true
}

pub fn insert_text(
    text: &str,
    config: &Value,
    on_portal_token: &(dyn Fn(String) + Send + Sync),
) -> InsertResult {
    if text.is_empty() {
        return InsertResult {
            copied: false,
            inserted: false,
            backend: "none".to_string(),
        };
    }

    let copy_enabled = config
        .get("copy_to_clipboard")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    let auto_paste = config
        .get("auto_paste")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    let restore_clipboard = config
        .get("restore_clipboard")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let shift = config
        .get("paste_mode")
        .and_then(|v| v.as_str())
        .unwrap_or("ctrl_v")
        == "ctrl_shift_v";
    let restore_token = config
        .get("portal_restore_token")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    let prev_clip = if auto_paste && restore_clipboard {
        read_clipboard()
    } else {
        None
    };

    let copied = if copy_enabled || auto_paste {
        copy_to_clipboard(text)
    } else {
        false
    };

    if !auto_paste || !copied {
        return InsertResult {
            copied,
            inserted: false,
            backend: if copied { "clipboard" } else { "none" }.to_string(),
        };
    }

    std::thread::sleep(Duration::from_millis(140));
    let session = detect_session_type();
    let (inserted, backend) = if session == "x11" {
        if trigger_xdotool(shift) {
            (true, "xdotool")
        } else {
            (false, "clipboard")
        }
    } else {
        if !portal_is_ready() && !restore_token.is_empty() {
            if let Ok(rt) = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
            {
                if let Ok(tok) = rt.block_on(authorize_portal_async(&restore_token)) {
                    if !tok.is_empty() {
                        on_portal_token(tok);
                    }
                }
            }
        }
        if portal_is_ready() && portal_send_paste_sync(shift) {
            (true, "portal")
        } else if trigger_ydotool(shift) {
            (true, "ydotool")
        } else if trigger_wtype(shift) {
            (true, "wtype")
        } else if trigger_xdotool(shift) {
            (true, "xdotool")
        } else {
            (false, "clipboard")
        }
    };

    if inserted && restore_clipboard {
        if let Some(prev) = prev_clip {
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(450));
                copy_to_clipboard(&prev);
            });
        }
    }

    InsertResult {
        copied,
        inserted,
        backend: backend.to_string(),
    }
}

pub fn diagnostics(_shortcut_bound: bool, autostart_enabled: bool) -> Value {
    let session = detect_session_type();
    let portal_avail = portal_is_available();
    let portal_auth = portal_is_ready();
    let ydotool_installed = which_exists("ydotool");
    let ydotool_usable = is_ydotool_usable();
    let wtype_ok = which_exists("wtype") && !is_gnome_desktop();
    let xdotool_ok = which_exists("xdotool");
    let gnome_sc = get_gnome_shortcut_status();

    let active_backend = if session == "x11" && xdotool_ok {
        "xdotool"
    } else if portal_auth {
        "portal"
    } else if ydotool_usable {
        "ydotool"
    } else if wtype_ok {
        "wtype"
    } else if session == "wayland" && portal_avail {
        "portal_needs_auth"
    } else if xdotool_ok {
        "xdotool_xwayland_only"
    } else {
        "clipboard_only"
    };

    json!({
        "platform": "linux",
        "session_type": session,
        "desktop": detect_desktop(),
        "pw_record": which_exists("pw-record"),
        "arecord": which_exists("arecord"),
        "wl_copy": which_exists("wl-copy"),
        "xclip": which_exists("xclip"),
        "portal_available": portal_avail,
        "portal_authorized": portal_auth,
        "ydotool_installed": ydotool_installed,
        "ydotool_usable": ydotool_usable,
        "wtype": which_exists("wtype"),
        "xdotool": xdotool_ok,
        "gnome_shortcut": gnome_sc,
        "cli_command": format!("{} --toggle-record", get_avanovis_command()),
        "autostart_enabled": autostart_enabled,
        "active_paste_backend": active_backend
    })
}

pub fn apply_pill_native_hints(window: &WebviewWindow) {
    use gtk::prelude::*;
    if let Ok(gtk_win) = window.gtk_window() {
        gtk_win.set_accept_focus(false);
        gtk_win.set_focus_on_map(false);
        gtk_win.set_keep_above(true);
        gtk_win.set_skip_taskbar_hint(true);
        gtk_win.set_skip_pager_hint(true);
        gtk_win.stick();
        gtk_win.set_type_hint(gtk::gdk::WindowTypeHint::Utility);
    }
}

pub fn start_pill_drag(window: &WebviewWindow, _on_moved: Box<dyn Fn(i32, i32) + Send + Sync>) {
    let _ = window.start_dragging();
}

pub fn stop_pill_drag() {}
