mod audio_capture;
mod controller;
mod platform;
mod tray;

use controller::AppController;
use serde_json::Value;
use tauri::{Manager, WindowEvent};
use tauri_plugin_autostart::MacosLauncher;
use tauri_plugin_global_shortcut::ShortcutState;

#[tauri::command]
async fn avanovis_rpc(
    controller: tauri::State<'_, AppController>,
    action: String,
    payload: Value,
) -> Result<Value, String> {
    Ok(controller.dispatch_rpc(&action, payload).await)
}

#[tauri::command]
fn pill_action(controller: tauri::State<'_, AppController>, payload: Value) {
    controller.handle_pill_action(payload);
}

pub fn run(args: Vec<String>) {
    let args_setup = args.clone();
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            if let Some(ctrl) = app.try_state::<AppController>() {
                ctrl.handle_cli_args(&argv);
            }
        }))
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            Some(vec!["--hidden"]),
        ))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, _shortcut, event| {
                    if event.state() == ShortcutState::Pressed {
                        if let Some(ctrl) = app.try_state::<AppController>() {
                            ctrl.toggle_recording(true);
                        }
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![avanovis_rpc, pill_action])
        .on_window_event(|window, event| {
            let label = window.label().to_string();
            if let WindowEvent::CloseRequested { api, .. } = event {
                if label == "main" {
                    let minimize = window
                        .app_handle()
                        .try_state::<AppController>()
                        .map(|c| c.config.get_bool("minimize_to_tray", true))
                        .unwrap_or(true);
                    if minimize {
                        api.prevent_close();
                        let _ = window.hide();
                    } else if let Some(ctrl) = window.app_handle().try_state::<AppController>() {
                        ctrl.shutdown();
                        window.app_handle().exit(0);
                    }
                } else if label == "pill" {
                    api.prevent_close();
                    if let Some(ctrl) = window.app_handle().try_state::<AppController>() {
                        ctrl.hide_pill();
                    }
                }
            }
            if label == "pill" {
                if let WindowEvent::Moved(pos) = event {
                    if pos.x >= 0 && pos.y >= 0 {
                        if let Some(ctrl) = window.app_handle().try_state::<AppController>() {
                            let _ = ctrl.config.update(&serde_json::json!({
                                "overlay_x": pos.x,
                                "overlay_y": pos.y
                            }));
                        }
                    }
                }
            }
        })
        .setup(move |app| {
            let ctrl = AppController::new(app.handle().clone());
            app.manage(ctrl.clone());
            tray::setup_tray(app.handle())?;
            ctrl.start_services(&args_setup);
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running Avanovis");
}
