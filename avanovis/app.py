"""GTK3 + WebKit2GTK 4.1 main window & Gio.Application single-instance D-Bus host."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2  # noqa: E402

from . import APP_ID, APP_NAME, APP_OBJECT_PATH, APP_VERSION  # noqa: E402
from .bridge import AppController  # noqa: E402
from .wayland import open_external_url  # noqa: E402

CONTROL_IFACE_XML = f"""
<node>
  <interface name="{APP_ID}">
    <method name="ToggleRecord"/>
    <method name="StopRecord"/>
    <method name="CancelRecord"/>
    <method name="ShowWindow"/>
    <method name="Quit"/>
  </interface>
</node>
"""


def _find_ui_index() -> Path:
    candidates = [
        Path("/usr/share/avanovis/ui/index.html"),
        Path(__file__).resolve().parent / "ui_assets" / "index.html",
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[1]


def _find_app_icon() -> str:
    candidates = [
        Path("/usr/share/icons/hicolor/scalable/apps/avanovis.svg"),
        Path("/usr/share/avanovis/icons/avanovis.svg"),
        Path(__file__).resolve().parent.parent / "packaging" / "avanovis.svg",
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    return ""


class AvanovisApplication(Gtk.Application):
    """Single-instance desktop application staying alive in System Tray."""

    def __init__(self, start_hidden: bool = False, initial_action: str = "") -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._start_hidden = start_hidden
        self._initial_action = initial_action
        self._window: Gtk.ApplicationWindow | None = None
        self._webview: WebKit2.WebView | None = None
        self._ui_ready = False
        self._pending_events: list[tuple[str, dict[str, Any]]] = []
        self._dbus_reg_id = 0
        self._ctrl_info = Gio.DBusNodeInfo.new_for_xml(CONTROL_IFACE_XML)
        self.controller: AppController | None = None

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        GLib.set_application_name(APP_NAME)
        self.hold()  # Keep running in background tray even when window is hidden

        # Expose single-instance D-Bus control methods for ultra-fast Wayland global shortcuts
        bus = self.get_dbus_connection()
        if bus is not None:
            self._dbus_reg_id = bus.register_object(
                APP_OBJECT_PATH,
                self._ctrl_info.interfaces[0],
                self._handle_dbus_call,
                None,
                None,
            )

        self.controller = AppController(
            on_show_window=self.show_window,
            on_quit=self.quit_app,
            on_emit_ui=self.emit_ui_event,
            on_pick_audio_file=self.pick_audio_file,
            on_theme_changed=self._sync_gtk_theme,
        )
        self._sync_gtk_theme(self.controller.config.get("theme", "system"))
        self.controller.start_services()
        self._build_window()

    def _sync_gtk_theme(self, mode: str) -> None:
        settings = Gtk.Settings.get_default()
        if settings is None:
            return
        if mode == "dark":
            settings.set_property("gtk-application-prefer-dark-theme", True)
        elif mode == "light":
            settings.set_property("gtk-application-prefer-dark-theme", False)
        else:
            # Respect desktop color-scheme when set to "system"
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                res = bus.call_sync(
                    "org.freedesktop.portal.Desktop",
                    "/org/freedesktop/portal/desktop",
                    "org.freedesktop.portal.Settings",
                    "Read",
                    GLib.Variant("(ss)", ("org.freedesktop.appearance", "color-scheme")),
                    None,
                    Gio.DBusCallFlags.NONE,
                    500,
                    None,
                )
                scheme = int(res.unpack()[0])
                settings.set_property("gtk-application-prefer-dark-theme", scheme == 1)
            except Exception:
                pass

    def _handle_dbus_call(self, _conn, _sender, _path, _iface, method_name: str, _params, invocation) -> None:
        if method_name == "ToggleRecord" and self.controller:
            GLib.idle_add(self.controller.toggle_recording, True)
        elif method_name == "StopRecord" and self.controller:
            GLib.idle_add(self.controller.stop_recording)
        elif method_name == "CancelRecord" and self.controller:
            GLib.idle_add(self.controller.cancel_recording)
        elif method_name == "ShowWindow":
            GLib.idle_add(self.show_window)
        elif method_name == "Quit":
            GLib.idle_add(self.quit_app)
        invocation.return_value(None)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()[1:]
        if "--toggle-record" in args and self.controller:
            GLib.idle_add(self.controller.toggle_recording, True)
        elif "--stop-record" in args and self.controller:
            GLib.idle_add(self.controller.stop_recording)
        elif "--cancel-record" in args and self.controller:
            GLib.idle_add(self.controller.cancel_recording)
        elif "--show" in args:
            GLib.idle_add(self.show_window)
        elif "--hidden" in args:
            pass
        else:
            if not self._start_hidden or not command_line.get_is_remote():
                if not self._start_hidden:
                    GLib.idle_add(self.show_window)
        self._start_hidden = False
        return 0

    def do_activate(self) -> None:
        if self._initial_action == "toggle" and self.controller:
            self._initial_action = ""
            self.controller.toggle_recording(from_shortcut=True)
            return
        if not self._start_hidden:
            self.show_window()

    def _build_window(self) -> None:
        win = Gtk.ApplicationWindow(application=self)
        win.set_title(f"{APP_NAME} — تبدیل صوت به متن")
        cfg = self.controller.config if self.controller else None
        w = int(cfg.get("window_width", 1120)) if cfg else 1120
        h = int(cfg.get("window_height", 760)) if cfg else 760
        win.set_default_size(max(860, w), max(600, h))
        win.set_size_request(820, 560)
        win.set_wmclass("avanovis", "Avanovis")
        icon_path = _find_app_icon()
        if icon_path:
            try:
                win.set_icon_from_file(icon_path)
            except Exception:
                pass

        ucm = WebKit2.UserContentManager()
        ucm.register_script_message_handler("avanovis")
        ucm.connect("script-message-received::avanovis", self._on_js_message)

        webview = WebKit2.WebView.new_with_user_content_manager(ucm)
        settings = webview.get_settings()
        settings.set_enable_developer_extras(False)
        settings.set_enable_write_console_messages_to_stdout(False)
        settings.set_allow_file_access_from_file_urls(True)
        settings.set_allow_universal_access_from_file_urls(False)
        settings.set_enable_page_cache(False)
        webview.set_background_color(Gdk.RGBA(0.055, 0.067, 0.102, 1.0))

        # Disable noisy default browser context menu for native desktop feel (keep copy/paste inside inputs)
        webview.connect("decide-policy", self._on_decide_policy)
        webview.connect("load-changed", self._on_load_changed)
        webview.connect("drag-data-received", self._on_drag_data_received)

        ui_path = _find_ui_index()
        webview.load_uri(ui_path.as_uri())

        win.add(webview)
        win.connect("delete-event", self._on_delete_event)
        win.connect("configure-event", self._on_configure_event)

        self._window = win
        self._webview = webview

    def _on_drag_data_received(self, _widget, _ctx, _x, _y, data, _info, _time) -> None:
        if not self.controller:
            return
        uris = data.get_uris() if data else []
        for uri in uris:
            if uri.startswith("file://"):
                try:
                    path, _host = GLib.filename_from_uri(uri)
                except Exception:
                    continue
                if path and Path(path).is_file():
                    self.emit_ui_event("navigate", {"tab": "file"})
                    self.controller.transcribe_file(path)
                    break

    def _on_load_changed(self, _webview, event) -> None:
        if event == WebKit2.LoadEvent.FINISHED:
            self._ui_ready = True
            pending, self._pending_events = self._pending_events, []
            for ev, payload in pending:
                self.emit_ui_event(ev, payload)

    def _on_decide_policy(self, _webview, decision, decision_type) -> bool:
        if decision_type in (
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
        ):
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() if action and action.get_request() else ""
            if uri.startswith(("http://", "https://", "mailto:")):
                open_external_url(uri)
                decision.ignore()
                return True
            if uri.startswith("file://") and self.controller:
                try:
                    local_path, _host = GLib.filename_from_uri(uri)
                except Exception:
                    local_path = ""
                audio_exts = {
                    ".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus",
                    ".flac", ".aac", ".webm", ".aiff", ".aif", ".mpeg", ".mpga",
                }
                if local_path and Path(local_path).suffix.lower() in audio_exts and Path(local_path).is_file():
                    self.emit_ui_event("navigate", {"tab": "file"})
                    self.controller.transcribe_file(local_path)
                    decision.ignore()
                    return True
        return False

    def _on_js_message(self, _ucm, js_result) -> None:
        if not self.controller:
            return
        try:
            # Compatible with both WebKitGTK 4.1 newer JSCValue and older bindings
            raw = js_result.get_js_value().to_string()
        except Exception:
            raw = str(js_result)
        self.controller.handle_ui_message(raw)

    def emit_ui_event(self, event: str, payload: dict[str, Any]) -> bool:
        if not self._webview or not self._ui_ready:
            self._pending_events.append((event, payload))
            return False
        data_json = json.dumps({"event": event, "payload": payload}, ensure_ascii=False)
        js = f"window.__avanovisReceive && window.__avanovisReceive({data_json});"
        try:
            self._webview.evaluate_javascript(js, -1, None, None, None, None, None)
        except Exception:
            try:
                self._webview.run_javascript(js, None, None, None)
            except Exception:
                pass
        return False

    def _on_configure_event(self, win: Gtk.ApplicationWindow, _event) -> bool:
        if self.controller and win.get_visible() and not win.is_maximized():
            w, h = win.get_size()
            if w >= 820 and h >= 560:
                self.controller.config.update({"window_width": w, "window_height": h})
        return False

    def _on_delete_event(self, _win, _event) -> bool:
        if self.controller and self.controller.config.get("minimize_to_tray", True):
            self._window.hide()
            return True  # Keep running in system tray
        self.quit_app()
        return True

    def show_window(self) -> bool:
        if self._window is None:
            self._build_window()
        assert self._window is not None
        self._window.show_all()
        self._window.present()
        return False

    def pick_audio_file(self, callback: Callable[[str], None]) -> bool:
        dialog = Gtk.FileChooserDialog(
            title="انتخاب فایل صوتی",
            parent=self._window if self._window and self._window.get_visible() else None,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            "انصراف",
            Gtk.ResponseType.CANCEL,
            "انتخاب و تبدیل",
            Gtk.ResponseType.OK,
        )
        flt = Gtk.FileFilter()
        flt.set_name("فایل‌های صوتی (MP3, WAV, M4A, OGG, FLAC, OPUS, AAC, WEBM)")
        for pat in ("*.mp3", "*.wav", "*.m4a", "*.ogg", "*.oga", "*.opus", "*.flac", "*.aac", "*.webm", "*.aiff", "*.aif"):
            flt.add_pattern(pat)
            flt.add_pattern(pat.upper())
        dialog.add_filter(flt)

        flt_all = Gtk.FileFilter()
        flt_all.set_name("همه فایل‌ها")
        flt_all.add_pattern("*")
        dialog.add_filter(flt_all)

        chosen = ""
        if dialog.run() == Gtk.ResponseType.OK:
            chosen = dialog.get_filename() or ""
        dialog.destroy()
        callback(chosen)
        return False

    def quit_app(self) -> bool:
        if self.controller:
            self.controller.shutdown()
            self.controller = None
        bus = self.get_dbus_connection()
        if bus and self._dbus_reg_id:
            bus.unregister_object(self._dbus_reg_id)
            self._dbus_reg_id = 0
        self.release()
        self.quit()
        return False


def _send_dbus_action(method: str) -> bool:
    """Fast-path IPC to already-running Avanovis daemon (~15ms on Wayland shortcut)."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            APP_ID,
            APP_OBJECT_PATH,
            APP_ID,
            method,
            None,
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            1500,
            None,
        )
        return True
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if "--version" in args or "-v" in args:
        print(f"{APP_NAME} ({APP_ID}) v{APP_VERSION}")
        return 0

    if "--help" in args or "-h" in args:
        print(
            f"{APP_NAME} (Avanovis) v{APP_VERSION}\n"
            "استفاده:\n"
            "  avanovis                  باز کردن پنجره برنامه\n"
            "  avanovis --hidden         اجرا در پس‌زمینه (System Tray)\n"
            "  avanovis --toggle-record  شروع یا توقف ضبط سریع سراسری\n"
            "  avanovis --stop-record    توقف ضبط و درج متن\n"
            "  avanovis --cancel-record  لغو ضبط جاری\n"
            "  avanovis --show           نمایش پنجره اصلی\n"
            "  avanovis --version        نمایش نسخه برنامه\n"
        )
        return 0

    # Try ultra-fast D-Bus call to running instance first
    method_map = {
        "--toggle-record": "ToggleRecord",
        "--stop-record": "StopRecord",
        "--cancel-record": "CancelRecord",
        "--show": "ShowWindow",
    }
    for flag, method in method_map.items():
        if flag in args and _send_dbus_action(method):
            return 0

    start_hidden = "--hidden" in args or "--toggle-record" in args
    initial_action = "toggle" if "--toggle-record" in args else ""
    app = AvanovisApplication(start_hidden=start_hidden, initial_action=initial_action)
    return int(app.run([sys.argv[0], *args]))
