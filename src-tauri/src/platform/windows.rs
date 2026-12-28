//! Native Windows 10/11 integration:
//! - WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW + WM_MOUSEACTIVATE subclass
//! - Physical-pixel drag loop (zero focus steal, 100% accurate at 125% / 150% DPI)
//! - Direct Unicode typing via SendInput (KEYEVENTF_UNICODE, Persian/ZWNJ/surrogate safe)
//! - Clipboard + Ctrl+V / Ctrl+Shift+V fallback via CF_UNICODETEXT + SendInput

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use serde_json::{json, Value};
use tauri::WebviewWindow;
use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows_sys::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, GetClipboardData, IsClipboardFormatAvailable, OpenClipboard,
    SetClipboardData,
};
use windows_sys::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE};
use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
    SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE,
    VK_CONTROL, VK_RETURN, VK_SHIFT, VK_V,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    CallWindowProcW, GetCursorPos, GetWindowLongPtrW, GetWindowRect, SetWindowLongPtrW,
    SetWindowPos, GWLP_WNDPROC, GWL_EXSTYLE, HWND_TOPMOST, MA_NOACTIVATE, SWP_NOACTIVATE,
    SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, WM_MOUSEACTIVATE, WS_EX_APPWINDOW, WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
};

use super::InsertResult;

const CF_UNICODETEXT: u32 = 13;

static ORIG_WNDPROC: OnceLock<Mutex<isize>> = OnceLock::new();
static DRAG_ACTIVE: AtomicBool = AtomicBool::new(false);

unsafe extern "system" fn pill_wndproc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    if msg == WM_MOUSEACTIVATE {
        return MA_NOACTIVATE as LRESULT;
    }
    let orig = ORIG_WNDPROC
        .get()
        .and_then(|m| m.lock().ok())
        .map(|g| *g)
        .unwrap_or(0);
    if orig != 0 {
        let proc_fn = std::mem::transmute::<
            isize,
            unsafe extern "system" fn(HWND, u32, WPARAM, LPARAM) -> LRESULT,
        >(orig);
        CallWindowProcW(Some(proc_fn), hwnd, msg, wparam, lparam)
    } else {
        0
    }
}

pub fn apply_pill_native_hints(window: &WebviewWindow) {
    let Ok(raw_hwnd) = window.hwnd() else { return };
    let hwnd = raw_hwnd.0 as HWND;
    if hwnd.is_null() {
        return;
    }
    unsafe {
        let ex_style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        let new_style = (ex_style
            | (WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) as isize)
            & !(WS_EX_APPWINDOW as isize);
        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_style);

        let mutex = ORIG_WNDPROC.get_or_init(|| Mutex::new(0));
        if let Ok(mut guard) = mutex.lock() {
            if *guard == 0 {
                let prev = SetWindowLongPtrW(hwnd, GWLP_WNDPROC, pill_wndproc as *const () as isize);
                *guard = prev;
            }
        }

        SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        );
    }
}

pub fn start_pill_drag(window: &WebviewWindow, on_moved: Box<dyn Fn(i32, i32) + Send + Sync>) {
    if DRAG_ACTIVE.swap(true, Ordering::SeqCst) {
        return;
    }
    let Ok(raw_hwnd) = window.hwnd() else {
        DRAG_ACTIVE.store(false, Ordering::SeqCst);
        return;
    };
    let hwnd_val = raw_hwnd.0 as isize;

    std::thread::spawn(move || unsafe {
        let hwnd = hwnd_val as HWND;
        let mut start_cursor = POINT { x: 0, y: 0 };
        let mut rect = RECT {
            left: 0,
            top: 0,
            right: 0,
            bottom: 0,
        };
        if GetCursorPos(&mut start_cursor) == 0 || GetWindowRect(hwnd, &mut rect) == 0 {
            DRAG_ACTIVE.store(false, Ordering::SeqCst);
            return;
        }
        let off_x = start_cursor.x - rect.left;
        let off_y = start_cursor.y - rect.top;
        let mut last_x = rect.left;
        let mut last_y = rect.top;

        while DRAG_ACTIVE.load(Ordering::SeqCst) {
            let mut cur = POINT { x: 0, y: 0 };
            if GetCursorPos(&mut cur) != 0 {
                let nx = cur.x - off_x;
                let ny = cur.y - off_y;
                if nx != last_x || ny != last_y {
                    SetWindowPos(
                        hwnd,
                        std::ptr::null_mut(),
                        nx,
                        ny,
                        0,
                        0,
                        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                    );
                    last_x = nx;
                    last_y = ny;
                }
            }
            std::thread::sleep(Duration::from_millis(8));
        }

        // Re-assert topmost after drag ends
        SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        );
        on_moved(last_x, last_y);
    });
}

pub fn stop_pill_drag() {
    DRAG_ACTIVE.store(false, Ordering::SeqCst);
}

pub fn copy_to_clipboard(text: &str) -> bool {
    if text.is_empty() {
        return false;
    }
    let utf16: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
    let byte_len = utf16.len() * std::mem::size_of::<u16>();

    for _ in 0..6 {
        unsafe {
            if OpenClipboard(std::ptr::null_mut()) != 0 {
                EmptyClipboard();
                let hmem = GlobalAlloc(GMEM_MOVEABLE, byte_len);
                if hmem.is_null() {
                    CloseClipboard();
                    return false;
                }
                let ptr = GlobalLock(hmem) as *mut u16;
                if ptr.is_null() {
                    CloseClipboard();
                    return false;
                }
                std::ptr::copy_nonoverlapping(utf16.as_ptr(), ptr, utf16.len());
                GlobalUnlock(hmem);
                let ok = !SetClipboardData(CF_UNICODETEXT, hmem).is_null();
                CloseClipboard();
                return ok;
            }
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    false
}

pub fn read_clipboard() -> Option<String> {
    for _ in 0..5 {
        unsafe {
            if OpenClipboard(std::ptr::null_mut()) != 0 {
                let mut result = None;
                if IsClipboardFormatAvailable(CF_UNICODETEXT) != 0 {
                    let handle = GetClipboardData(CF_UNICODETEXT);
                    if !handle.is_null() {
                        let ptr = GlobalLock(handle) as *const u16;
                        if !ptr.is_null() {
                            let mut len = 0usize;
                            while *ptr.add(len) != 0 {
                                len += 1;
                            }
                            let slice = std::slice::from_raw_parts(ptr, len);
                            result = Some(String::from_utf16_lossy(slice));
                            GlobalUnlock(handle);
                        }
                    }
                }
                CloseClipboard();
                return result;
            }
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    None
}

fn send_vk_paste(shift: bool) -> bool {
    let ev = |vk: u16, up: bool| INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: vk,
                wScan: 0,
                dwFlags: if up { KEYEVENTF_KEYUP } else { 0 },
                time: 0,
                dwExtraInfo: 0,
            },
        },
    };
    let mut seq = Vec::with_capacity(6);
    seq.push(ev(VK_CONTROL, false));
    if shift {
        seq.push(ev(VK_SHIFT, false));
    }
    seq.push(ev(VK_V, false));
    seq.push(ev(VK_V, true));
    if shift {
        seq.push(ev(VK_SHIFT, true));
    }
    seq.push(ev(VK_CONTROL, true));

    unsafe {
        let sent = SendInput(
            seq.len() as u32,
            seq.as_ptr(),
            std::mem::size_of::<INPUT>() as i32,
        );
        sent == seq.len() as u32
    }
}

/// Directly inject Persian/English Unicode text (including ZWNJ `U+200C`, newlines, and surrogate pairs)
/// without depending on the active physical keyboard layout.
fn send_unicode_direct(text: &str) -> bool {
    if text.is_empty() {
        return false;
    }
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let mut all_ok = true;

    for ch in normalized.chars() {
        let pair = if ch == '\n' {
            vec![
                INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: VK_RETURN,
                            wScan: 0,
                            dwFlags: 0,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                },
                INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: VK_RETURN,
                            wScan: 0,
                            dwFlags: KEYEVENTF_KEYUP,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                },
            ]
        } else {
            let mut buf = [0_u16; 2];
            let units = ch.encode_utf16(&mut buf);
            let mut events = Vec::with_capacity(units.len() * 2);
            for &u in units.iter() {
                events.push(INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: 0,
                            wScan: u,
                            dwFlags: KEYEVENTF_UNICODE,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                });
                events.push(INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: 0,
                            wScan: u,
                            dwFlags: KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                });
            }
            events
        };

        unsafe {
            let sent = SendInput(
                pair.len() as u32,
                pair.as_ptr(),
                std::mem::size_of::<INPUT>() as i32,
            );
            if sent != pair.len() as u32 {
                all_ok = false;
                break;
            }
        }
        // Small pacing prevents Chromium/Electron/VS Code from reordering mixed BiDi input.
        std::thread::sleep(Duration::from_millis(2));
    }

    all_ok
}

pub fn insert_text(
    text: &str,
    config: &Value,
    _on_portal_token: &(dyn Fn(String) + Send + Sync),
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
    let method = config
        .get("win_input_method")
        .and_then(|v| v.as_str())
        .unwrap_or("unicode");

    if !auto_paste {
        let copied = if copy_enabled {
            copy_to_clipboard(text)
        } else {
            false
        };
        return InsertResult {
            copied,
            inserted: false,
            backend: if copied { "clipboard" } else { "none" }.to_string(),
        };
    }

    std::thread::sleep(Duration::from_millis(90));

    if method == "unicode" {
        let copied = if copy_enabled {
            copy_to_clipboard(text)
        } else {
            false
        };
        let typed = send_unicode_direct(text);
        if typed {
            return InsertResult {
                copied,
                inserted: true,
                backend: "win32_unicode".to_string(),
            };
        }
        // Automatic safety fallback: copy to clipboard + paste if direct SendInput failed
        let copied_fb = copied || copy_to_clipboard(text);
        if copied_fb && send_vk_paste(shift) {
            return InsertResult {
                copied: copied_fb,
                inserted: true,
                backend: "win32_clipboard_paste".to_string(),
            };
        }
        return InsertResult {
            copied: copied_fb,
            inserted: false,
            backend: if copied_fb { "clipboard" } else { "none" }.to_string(),
        };
    }

    // Explicit Clipboard + Paste mode (recommended for apps/games that ignore KEYEVENTF_UNICODE)
    let prev_clip = if restore_clipboard {
        read_clipboard()
    } else {
        None
    };
    let copied = copy_to_clipboard(text);
    if !copied {
        return InsertResult {
            copied: false,
            inserted: false,
            backend: "none".to_string(),
        };
    }
    std::thread::sleep(Duration::from_millis(60));
    let pasted = send_vk_paste(shift);
    if pasted && restore_clipboard {
        if let Some(prev) = prev_clip {
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(450));
                copy_to_clipboard(&prev);
            });
        }
    }
    InsertResult {
        copied,
        inserted: pasted,
        backend: if pasted {
            "win32_clipboard_paste"
        } else {
            "clipboard"
        }
        .to_string(),
    }
}

pub fn diagnostics(shortcut_bound: bool, autostart_enabled: bool) -> Value {
    json!({
        "platform": "win32",
        "session_type": "windows",
        "desktop": "Windows 10/11",
        "win_clipboard": true,
        "win_hotkey_bound": shortcut_bound,
        "autostart_enabled": autostart_enabled,
        "cli_command": "avanovis.exe --toggle-record",
        "active_paste_backend": "win32_unicode"
    })
}
