// Prevents an extra console window on Windows release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--version" || a == "-V") {
        println!("{} {}", avanovis_core::APP_NAME_EN, avanovis_core::APP_VERSION);
        return;
    }
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!(
            "{} {} ({})\n\nUsage:\n  avanovis                 Open main window\n  avanovis --hidden        Start minimized in System Tray\n  avanovis --toggle-record Toggle live recording (global shortcut)\n  avanovis --stop-record   Stop recording and insert text\n  avanovis --cancel-record Cancel active recording\n  avanovis --version       Print version and exit",
            avanovis_core::APP_NAME_EN,
            avanovis_core::APP_VERSION,
            avanovis_core::APP_NAME
        );
        return;
    }

    #[cfg(target_os = "linux")]
    {
        // Under Ubuntu GNOME Wayland, host GTK/WebKit windows via XWayland so the floating pill
        // gets true always-on-top, accept_focus=false, workspace stickiness, and exact positioning.
        let has_wayland = std::env::var_os("WAYLAND_DISPLAY").is_some();
        let has_x11 = std::env::var_os("DISPLAY").is_some();
        let force_native = std::env::var("AVANOVIS_NATIVE_WAYLAND")
            .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
            .unwrap_or(false);
        if has_wayland && has_x11 && !force_native && std::env::var_os("GDK_BACKEND").is_none() {
            std::env::set_var("GDK_BACKEND", "x11");
        }
        // Prevent WebKitGTK DMA-BUF transparent pill glitches on Linux GPUs (Intel/NVIDIA/VM).
        if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
            std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
        }
    }

    avanovis_core::ensure_crypto_provider();
    avanovis_lib::run(args);
}
