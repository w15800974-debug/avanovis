"""Windows always-on-top, non-activating floating pill overlay powered by Edge WebView2 + Win32 WS_EX_NOACTIVATE."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .platform_win import apply_overlay_exstyle, assert_hwnd_topmost, find_hwnd_by_title, get_cursor_pos, get_screen_size

PILL_TITLE = "آوانویس — نوار شناور"
PILL_WIDTH = 448
PILL_HEIGHT = 86


class _PillApi:
    def __init__(self, handler: Callable[[str], None]) -> None:
        self._handler = handler

    def pill_event(self, raw_json: str) -> None:
        self._handler(raw_json)


class WindowsFloatingPill:
    """Frameless WebView2 floating pill pinned via Win32 WS_EX_TOPMOST | WS_EX_NOACTIVATE."""

    def __init__(
        self,
        *,
        pill_html_path: Path,
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        on_cancel: Callable[[], None],
        on_close: Callable[[], None],
        on_toggle_pin: Callable[[bool], None],
        on_moved: Callable[[int, int], None],
        initial_pos: tuple[int, int] = (-1, -1),
        pinned: bool = True,
    ) -> None:
        self._pill_html_path = pill_html_path
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_cancel = on_cancel
        self._on_close = on_close
        self._on_toggle_pin = on_toggle_pin
        self._on_moved = on_moved
        self._pos = initial_pos
        self._pinned = bool(pinned)
        self._win: Any = None
        self._hwnd = 0
        self._ready = False
        self._visible = False
        self._state = "idle"
        self._caption = ""
        self._hide_timer: threading.Timer | None = None
        self._dragging = False
        self._stop_watchdog = threading.Event()
        self._api = _PillApi(self._handle_event)

    @property
    def is_visible(self) -> bool:
        return self._visible

    def attach_window(self, window: Any) -> None:
        self._win = window
        window.events.loaded += self._on_loaded
        threading.Thread(target=self._topmost_watchdog, name="avanovis-win-pill-top", daemon=True).start()

    def _compute_start_xy(self) -> tuple[int, int]:
        x, y = self._pos
        if x >= 0 and y >= 0:
            return x, y
        sw, sh = get_screen_size()
        return max(16, (sw - PILL_WIDTH) // 2), max(16, sh - PILL_HEIGHT - 64)

    def _on_loaded(self) -> None:
        self._ready = True
        self._ensure_hwnd()
        self._push({"state": self._state, "caption": self._caption, "pinned": self._pinned})
        if self._visible:
            self._apply_topmost_and_show()

    def _ensure_hwnd(self) -> int:
        if self._hwnd:
            return self._hwnd
        hwnd = find_hwnd_by_title(PILL_TITLE)
        if hwnd:
            self._hwnd = hwnd
            apply_overlay_exstyle(hwnd)
        return self._hwnd

    def _apply_topmost_and_show(self) -> None:
        if self._win is None:
            return
        x, y = self._compute_start_xy()
        try:
            self._win.move(int(x), int(y))
            self._win.show()
        except Exception:
            pass
        hwnd = self._ensure_hwnd()
        if hwnd:
            apply_overlay_exstyle(hwnd)

    def _topmost_watchdog(self) -> None:
        while not self._stop_watchdog.is_set():
            if self._visible and self._ready:
                hwnd = self._ensure_hwnd()
                if hwnd:
                    assert_hwnd_topmost(hwnd)
            time.sleep(1.5)

    def _push(self, payload: dict[str, Any]) -> None:
        if self._win is None or not self._ready:
            return
        try:
            js = f"window.__pillUpdate && window.__pillUpdate({json.dumps(payload, ensure_ascii=False)});"
            self._win.evaluate_js(js)
        except Exception:
            pass

    def _handle_event(self, raw_json: str) -> None:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            return
        action = data.get("action")
        if action == "start":
            self._on_start()
        elif action == "stop":
            self._on_stop()
        elif action == "cancel":
            self._on_cancel()
        elif action == "close":
            self.hide()
            self._on_close()
        elif action == "pin":
            self._pinned = bool(data.get("pinned", True))
            self._on_toggle_pin(self._pinned)
        elif action == "drag_start":
            self._start_drag()
        elif action == "drag_end":
            self._dragging = False

    def _start_drag(self) -> None:
        if self._dragging or self._win is None:
            return
        self._dragging = True
        start_cx, start_cy = get_cursor_pos()
        start_wx, start_wy = self._compute_start_xy()

        def _drag_loop() -> None:
            last_x, last_y = start_wx, start_wy
            while self._dragging and self._win is not None:
                cx, cy = get_cursor_pos()
                nx = max(0, start_wx + (cx - start_cx))
                ny = max(0, start_wy + (cy - start_cy))
                if (nx, ny) != (last_x, last_y):
                    last_x, last_y = nx, ny
                    try:
                        self._win.move(nx, ny)
                    except Exception:
                        break
                time.sleep(0.015)
            self._pos = (last_x, last_y)
            self._on_moved(last_x, last_y)

        threading.Thread(target=_drag_loop, daemon=True).start()

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)
        self._push({"pinned": self._pinned})

    def set_position(self, x: int, y: int) -> None:
        self._pos = (int(x), int(y))
        if self._win and x >= 0 and y >= 0:
            try:
                self._win.move(int(x), int(y))
            except Exception:
                pass

    def show_state(self, state: str, caption: str = "", auto_hide_ms: int = 0) -> None:
        if self._hide_timer:
            self._hide_timer.cancel()
            self._hide_timer = None
        self._state = state
        if caption is not None:
            self._caption = caption
        self._visible = True
        self._push({"state": state, "caption": self._caption, "pinned": self._pinned})
        if self._ready:
            self._apply_topmost_and_show()
        if auto_hide_ms > 0:
            def _after() -> None:
                if self._pinned:
                    self.show_state("idle", "")
                else:
                    self.hide()

            t = threading.Timer(auto_hide_ms / 1000.0, _after)
            t.daemon = True
            self._hide_timer = t
            t.start()

    def update_level(self, level: float) -> None:
        if self._visible and self._ready:
            self._push({"level": round(float(level), 3)})

    def update_caption(self, caption: str) -> None:
        self._caption = caption
        if self._visible and self._ready:
            self._push({"caption": caption})

    def hide(self) -> None:
        self._visible = False
        if self._hide_timer:
            self._hide_timer.cancel()
            self._hide_timer = None
        if self._win is not None:
            try:
                self._win.hide()
            except Exception:
                pass

    def close(self) -> None:
        self._stop_watchdog.set()
        self.hide()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
