//! Cross-platform System Tray menu and state icons (idle / recording / busy).

use tauri::image::Image;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager};

use crate::controller::AppController;

const ICON_IDLE: &[u8] = include_bytes!("../icons/tray-idle.png");
const ICON_REC: &[u8] = include_bytes!("../icons/tray-rec.png");
const ICON_BUSY: &[u8] = include_bytes!("../icons/tray-busy.png");

pub fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let icon = Image::from_bytes(ICON_IDLE)?;
    let menu = build_menu(app, "idle", "", false)?;

    let _tray = TrayIconBuilder::with_id("avanovis-tray")
        .icon(icon)
        .tooltip("آوانویس (Avanovis) — آماده ضبط")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| {
            let ctrl = app.state::<AppController>();
            match event.id().as_ref() {
                "toggle_record" => ctrl.toggle_recording(true),
                "cancel_record" => {
                    let _ = ctrl.cancel_recording();
                }
                "toggle_pill" => ctrl.toggle_pill_visibility(),
                "copy_last" => ctrl.copy_last_transcript(),
                "show_window" => ctrl.show_main_window(),
                "open_settings" => {
                    ctrl.show_main_window();
                    ctrl.emit_ui("navigate", serde_json::json!({ "tab": "settings" }));
                }
                "open_cleanup" => {
                    ctrl.show_main_window();
                    ctrl.emit_ui("navigate", serde_json::json!({ "tab": "cleanup" }));
                }
                "open_about" => {
                    ctrl.show_main_window();
                    ctrl.emit_ui("navigate", serde_json::json!({ "tab": "about" }));
                }
                "quit" => {
                    ctrl.shutdown();
                    app.exit(0);
                }
                _ => {}
            }
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                let app = tray.app_handle();
                if let Some(ctrl) = app.try_state::<AppController>() {
                    ctrl.toggle_main_window();
                }
            }
        })
        .build(app)?;

    Ok(())
}

pub fn update_tray(app: &AppHandle, state: &str, shortcut_label: &str, has_last_text: bool) {
    let Some(tray) = app.tray_by_id("avanovis-tray") else {
        return;
    };
    let (bytes, tooltip) = match state {
        "recording" => (ICON_REC, "آوانویس — در حال ضبط صدا..."),
        "connecting" | "cleaning" => (ICON_BUSY, "آوانویس — در حال پردازش..."),
        _ => (ICON_IDLE, "آوانویس (Avanovis) — آماده ضبط"),
    };
    if let Ok(img) = Image::from_bytes(bytes) {
        let _ = tray.set_icon(Some(img));
    }
    let _ = tray.set_tooltip(Some(tooltip));
    if let Ok(menu) = build_menu(app, state, shortcut_label, has_last_text) {
        let _ = tray.set_menu(Some(menu));
    }
}

fn build_menu(
    app: &AppHandle,
    state: &str,
    shortcut_label: &str,
    has_last_text: bool,
) -> tauri::Result<tauri::menu::Menu<tauri::Wry>> {
    let is_recording = state == "recording" || state == "connecting";
    let rec_label = if is_recording {
        "توقف ضبط و درج متن".to_string()
    } else if !shortcut_label.is_empty() {
        format!("شروع ضبط ({shortcut_label})")
    } else {
        "شروع ضبط".to_string()
    };

    let toggle_rec = MenuItemBuilder::with_id("toggle_record", rec_label).build(app)?;
    let cancel_rec = MenuItemBuilder::with_id("cancel_record", "لغو ضبط جاری")
        .enabled(is_recording)
        .build(app)?;
    let toggle_pill =
        MenuItemBuilder::with_id("toggle_pill", "نمایش / مخفی نوار شناور").build(app)?;
    let copy_last = MenuItemBuilder::with_id("copy_last", "کپی آخرین متن")
        .enabled(has_last_text)
        .build(app)?;
    let show_win = MenuItemBuilder::with_id("show_window", "باز کردن آوانویس").build(app)?;
    let settings = MenuItemBuilder::with_id("open_settings", "تنظیمات").build(app)?;
    let cleanup = MenuItemBuilder::with_id("open_cleanup", "موتور تمیزکاری متن").build(app)?;
    let about = MenuItemBuilder::with_id("open_about", "درباره برنامه").build(app)?;
    let quit = MenuItemBuilder::with_id("quit", "خروج").build(app)?;

    MenuBuilder::new(app)
        .items(&[&toggle_rec, &cancel_rec, &toggle_pill, &copy_last])
        .separator()
        .items(&[&show_win, &settings, &cleanup, &about])
        .separator()
        .item(&quit)
        .build()
}
