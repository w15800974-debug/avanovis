"""Windows 10/11 desktop host powered by pywebview (Edge WebView2) + pystray + Win32 integration."""

from __future__ import annotations

import ctypes
import json
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from . import APP_NAME, APP_VERSION
from .bridge import AppController
from .overlay_win import PILL_HEIGHT, PILL_TITLE, PILL_WIDTH, WindowsFloatingPill
from .platform_win import WindowsHotkeyManager, WindowsPasteController, open_external_url

SINGLE_INSTANCE_MUTEX = "Local\\AvanovisSingleInstanceMutex"
IPC_EVENT_TOGGLE = "Local\\AvanovisToggleRecordEvent"
IPC_EVENT_SHOW = "Local\\AvanovisShowWindowEvent"
IPC_EVENT_STOP = "Local\\AvanovisStopRecordEvent"
IPC_EVENT_CANCEL = "Local\\AvanovisCancelRecordEvent"


def _find_ui_dir() -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        cand = base / "avanovis" / "ui_assets"
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent / "ui_assets"


class _MainApi:
    def __init__(self, handler: Callable[[str], None]) -> None:
        self._handler = handler

    def post_message(self, raw_json: str) -> None:
        self._handler(raw_json)


def _signal_named_event(name: str) -> bool:
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenEventW(0x0002, False, name)  # EVENT_MODIFY_STATE
    if not handle:
        return False
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def _start_ipc_listener(name: str, callback: Callable[[], None], stop_flag: threading.Event) -> None:
    if sys.platform != "win32":
        return
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateEventW(None, False, False, name)
    if not handle:
        return

    def _loop() -> None:
        try:
            while not stop_flag.is_set():
                res = kernel32.WaitForSingleObject(handle, 300)
                if res == 0:  # WAIT_OBJECT_0
                    callback()
        finally:
            kernel32.CloseHandle(handle)

    threading.Thread(target=_loop, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if "--version" in args or "-v" in args:
        print(f"{APP_NAME} (Avanovis) v{APP_VERSION}")
        return 0

    # Single-instance mutex check on Windows
    mutex = None
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        mutex = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        already_running = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
        if already_running:
            if "--toggle-record" in args:
                _signal_named_event(IPC_EVENT_TOGGLE)
            elif "--stop-record" in args:
                _signal_named_event(IPC_EVENT_STOP)
            elif "--cancel-record" in args:
                _signal_named_event(IPC_EVENT_CANCEL)
            else:
                _signal_named_event(IPC_EVENT_SHOW)
            return 0

    import webview

    ui_dir = _find_ui_dir()
    index_url = (ui_dir / "index.html").as_uri()
    pill_url = (ui_dir / "pill.html").as_uri()

    main_win_ref: dict[str, Any] = {"win": None, "ready": False, "pending": []}
    stop_flag = threading.Event()
    controller_ref: dict[str, AppController | None] = {"ctrl": None}

    def _emit_ui(event: str, payload: dict[str, Any]) -> None:
        win = main_win_ref["win"]
        if not win or not main_win_ref["ready"]:
            main_win_ref["pending"].append((event, payload))
            return
        data_json = json.dumps({"event": event, "payload": payload}, ensure_ascii=False)
        js = f"window.__avanovisReceive && window.__avanovisReceive({data_json});"
        try:
            win.evaluate_js(js)
        except Exception:
            pass

    def _show_window() -> None:
        win = main_win_ref["win"]
        if win is not None:
            try:
                win.show()
                win.restore()
            except Exception:
                pass

    def _pick_audio_file(callback: Callable[[str], None]) -> None:
        win = main_win_ref["win"]
        if win is None:
            callback("")
            return
        try:
            result = win.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=(
                    "Audio Files (*.mp3;*.wav;*.m4a;*.ogg;*.opus;*.flac;*.aac;*.webm;*.aiff)",
                    "All files (*.*)",
                ),
            )
            chosen = result[0] if result and len(result) > 0 else ""
            callback(str(chosen))
        except Exception:
            callback("")

    def _quit_app() -> None:
        stop_flag.set()
        ctrl = controller_ref["ctrl"]
        controller_ref["ctrl"] = None
        if ctrl is not None:
            ctrl.shutdown()
        win = main_win_ref["win"]
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    hotkey_mgr = WindowsHotkeyManager(
        on_trigger=lambda: controller_ref["ctrl"] and controller_ref["ctrl"].toggle_recording(from_shortcut=True)
    )
    paste_ctrl = WindowsPasteController(hotkey_mgr=hotkey_mgr)

    pill = WindowsFloatingPill(
        pill_html_path=ui_dir / "pill.html",
        on_start=lambda: controller_ref["ctrl"] and controller_ref["ctrl"].start_recording(from_shortcut=True),
        on_stop=lambda: controller_ref["ctrl"] and controller_ref["ctrl"].stop_recording(),
        on_cancel=lambda: controller_ref["ctrl"] and controller_ref["ctrl"].cancel_recording(),
        on_close=lambda: controller_ref["ctrl"] and controller_ref["ctrl"].on_pill_closed(),
        on_toggle_pin=lambda p: controller_ref["ctrl"] and controller_ref["ctrl"].on_pill_pin_changed(p),
        on_moved=lambda x, y: controller_ref["ctrl"] and controller_ref["ctrl"].on_pill_moved(x, y),
    )

    ctrl = AppController(
        on_show_window=_show_window,
        on_quit=_quit_app,
        on_emit_ui=_emit_ui,
        on_pick_audio_file=_pick_audio_file,
        paste_ctrl_override=paste_ctrl,
        overlay_override=pill,
        hotkey_mgr_override=hotkey_mgr,
    )
    controller_ref["ctrl"] = ctrl
    pill.set_pinned(bool(ctrl.config.get("overlay_pinned", True)))
    pill.set_position(int(ctrl.config.get("overlay_x", -1)), int(ctrl.config.get("overlay_y", -1)))

    start_hidden = "--hidden" in args or "--toggle-record" in args
    main_api = _MainApi(ctrl.handle_ui_message)

    main_win = webview.create_window(
        f"{APP_NAME} — تبدیل صوت به متن",
        url=index_url,
        width=int(ctrl.config.get("window_width", 1120)),
        height=int(ctrl.config.get("window_height", 760)),
        min_size=(820, 560),
        hidden=start_hidden,
        background_color="#0b0e16",
        js_api=main_api,
    )
    main_win_ref["win"] = main_win

    pill_win = webview.create_window(
        PILL_TITLE,
        url=pill_url,
        width=PILL_WIDTH,
        height=PILL_HEIGHT,
        frameless=True,
        on_top=True,
        transparent=True,
        resizable=False,
        hidden=True,
        js_api=pill._api,
    )
    pill.attach_window(pill_win)

    def _on_loaded() -> None:
        main_win_ref["ready"] = True
        pending, main_win_ref["pending"] = main_win_ref["pending"], []
        for ev, payload in pending:
            _emit_ui(ev, payload)

    def _on_closing() -> bool:
        if controller_ref["ctrl"] and controller_ref["ctrl"].config.get("minimize_to_tray", True):
            main_win.hide()
            return False  # Stay running in System Tray
        _quit_app()
        return True

    main_win.events.loaded += _on_loaded
    main_win.events.closing += _on_closing

    _start_ipc_listener(IPC_EVENT_TOGGLE, lambda: ctrl.toggle_recording(from_shortcut=True), stop_flag)
    _start_ipc_listener(IPC_EVENT_STOP, lambda: ctrl.stop_recording(), stop_flag)
    _start_ipc_listener(IPC_EVENT_CANCEL, lambda: ctrl.cancel_recording(), stop_flag)
    _start_ipc_listener(IPC_EVENT_SHOW, _show_window, stop_flag)

    def _after_start() -> None:
        ctrl.start_services()
        if "--toggle-record" in args:
            ctrl.toggle_recording(from_shortcut=True)

    webview.start(_after_start, gui="edgechromium")
    stop_flag.set()
    if controller_ref["ctrl"] is not None:
        controller_ref["ctrl"].shutdown()
    if mutex and sys.platform == "win32":
        ctypes.windll.kernel32.CloseHandle(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
