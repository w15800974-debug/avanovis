"""Ultra-lightweight always-on-top floating pill overlay (XWayland helper on GNOME Wayland + native fallback)."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402
import cairo  # noqa: E402

PILL_WIDTH = 448
PILL_HEIGHT = 86


def pill_button_rects(width: int = PILL_WIDTH) -> dict[str, tuple[float, float, float, float]]:
    """Shared geometry for hit-testing and Cairo rendering."""
    return {
        "primary": (16.0, 22.0, 42.0, 42.0),  # Record (idle) / Stop (active)
        "close": (66.0, 26.0, 34.0, 34.0),    # Cancel (active) / Hide (idle)
        "pin": (106.0, 26.0, 34.0, 34.0),     # Always-on-top pin toggle
    }


def _hit_rect(x: float, y: float, rect: tuple[float, float, float, float]) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x <= rx + rw and ry <= y <= ry + rh


def _rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _draw_pin_glyph(cr: cairo.Context, cx: float, cy: float, active: bool) -> None:
    cr.save()
    cr.translate(cx, cy)
    cr.rotate(-math.pi / 4.0)
    color = (0.22, 0.74, 0.97, 1.0) if active else (0.78, 0.83, 0.91, 0.88)
    cr.set_source_rgba(*color)
    cr.set_line_width(1.6)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    # Pin head
    _rounded_rect(cr, -4.5, -7.2, 9.0, 5.8, 1.8)
    if active:
        cr.fill()
    else:
        cr.stroke()
    # Pin collar
    cr.move_to(-6.0, 0.4)
    cr.line_to(6.0, 0.4)
    cr.stroke()
    # Pin needle
    cr.move_to(0.0, 0.4)
    cr.line_to(0.0, 7.6)
    cr.stroke()
    cr.restore()


def _draw_mic_glyph(cr: cairo.Context, cx: float, cy: float) -> None:
    cr.save()
    cr.translate(cx, cy)
    cr.set_source_rgba(1, 1, 1, 0.96)
    cr.set_line_width(1.8)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    _rounded_rect(cr, -3.5, -8.5, 7.0, 11.5, 3.5)
    cr.fill()
    cr.arc(0, -1.5, 6.6, 0.15, math.pi - 0.15)
    cr.stroke()
    cr.move_to(0, 5.2)
    cr.line_to(0, 8.8)
    cr.move_to(-3.5, 8.8)
    cr.line_to(3.5, 8.8)
    cr.stroke()
    cr.restore()


def render_pill_cairo(
    cr: cairo.Context,
    *,
    width: int,
    height: int,
    state: str,
    caption: str,
    start_ts: float,
    bars: list[float],
    pinned: bool,
    hover_btn: str,
) -> None:
    cr.set_operator(cairo.OPERATOR_CLEAR)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)

    pad = 6.0
    w = width - pad * 2
    h = height - pad * 2
    r = 22.0

    if state == "recording":
        accent = (0.97, 0.36, 0.36)
        status_label = "در حال ضبط"
    elif state == "connecting":
        accent = (0.98, 0.72, 0.24)
        status_label = "در حال اتصال..."
    elif state == "cleaning":
        accent = (0.38, 0.65, 0.98)
        status_label = "در حال تمیزکاری..."
    elif state == "done":
        accent = (0.20, 0.83, 0.60)
        status_label = "درج شد"
    elif state == "error":
        accent = (0.96, 0.45, 0.50)
        status_label = "خطا"
    else:
        accent = (0.22, 0.74, 0.97)
        status_label = "آوانویس آماده"

    # Outer shadow
    _rounded_rect(cr, pad, pad + 2, w, h, r)
    cr.set_source_rgba(0, 0, 0, 0.38)
    cr.fill()

    # Obsidian glass pill background
    _rounded_rect(cr, pad, pad, w, h, r)
    cr.set_source_rgba(0.055, 0.075, 0.125, 0.95)
    cr.fill_preserve()
    cr.set_line_width(1.3)
    cr.set_source_rgba(accent[0], accent[1], accent[2], 0.55 if state != "idle" else 0.38)
    cr.stroke()

    # Status dot (RTL right edge)
    dot_cx = width - 28.0
    dot_cy = 30.0
    pulse = 0.5 + 0.5 * math.sin(time.monotonic() * 6.5) if state == "recording" else 0.35
    cr.arc(dot_cx, dot_cy, 8.0 + pulse * 3.0, 0, 2 * math.pi)
    cr.set_source_rgba(accent[0], accent[1], accent[2], 0.18 + pulse * 0.16)
    cr.fill()
    cr.arc(dot_cx, dot_cy, 4.8, 0, 2 * math.pi)
    cr.set_source_rgba(accent[0], accent[1], accent[2], 1.0)
    cr.fill()

    elapsed = int(max(0.0, time.monotonic() - start_ts)) if (start_ts > 0 and state in ("recording", "connecting")) else 0
    timer_text = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
    title = f"{status_label}   {timer_text}" if state in ("recording", "connecting") else status_label

    layout = PangoCairo.create_layout(cr)
    layout.set_text(title, -1)
    layout.set_font_description(Pango.FontDescription.from_string("Vazirmatn SemiBold 10"))
    layout.set_alignment(Pango.Alignment.RIGHT)
    layout.set_auto_dir(True)
    layout.set_width(int((width - 196.0) * Pango.SCALE))
    cr.set_source_rgba(0.95, 0.97, 1.0, 0.97)
    cr.move_to(152.0, 19.0)
    PangoCairo.show_layout(cr, layout)

    # Interim caption or waveform bars
    cap = caption.strip()
    if cap:
        cl = PangoCairo.create_layout(cr)
        cl.set_text(cap, -1)
        cl.set_font_description(Pango.FontDescription.from_string("Vazirmatn 9.5"))
        cl.set_alignment(Pango.Alignment.RIGHT)
        cl.set_auto_dir(True)
        cl.set_width(int((width - 178.0) * Pango.SCALE))
        cl.set_ellipsize(Pango.EllipsizeMode.START)
        cl.set_single_paragraph_mode(True)
        cr.set_source_rgba(0.79, 0.84, 0.92, 0.93)
        cr.move_to(150.0, 46.0)
        PangoCairo.show_layout(cr, cl)
    else:
        bar_count = len(bars)
        bar_w = 4.0
        gap = 4.5
        total_w = bar_count * bar_w + (bar_count - 1) * gap
        start_x = width - 24.0 - total_w
        base_y = 57.0
        for idx, val in enumerate(bars):
            bh = max(4.0, val * 22.0)
            bx = start_x + idx * (bar_w + gap)
            _rounded_rect(cr, bx, base_y - bh / 2.0, bar_w, bh, 2.0)
            cr.set_source_rgba(accent[0], accent[1], accent[2], (0.38 if state == "idle" else 0.45) + 0.5 * val)
            cr.fill()

    rects = pill_button_rects(width)

    # Primary Record / Stop button
    sx, sy, sw, sh = rects["primary"]
    cr.arc(sx + sw / 2.0, sy + sh / 2.0, sw / 2.0, 0, 2 * math.pi)
    cr.set_source_rgba(accent[0], accent[1], accent[2], 1.0 if hover_btn == "primary" else 0.90)
    cr.fill()
    if state in ("recording", "connecting"):
        _rounded_rect(cr, sx + 14.0, sy + 14.0, 14.0, 14.0, 3.0)
        cr.set_source_rgba(1, 1, 1, 0.96)
        cr.fill()
    else:
        _draw_mic_glyph(cr, sx + sw / 2.0, sy + sh / 2.0)

    # Close / Cancel button
    cx, cy, cw, ch = rects["close"]
    cr.arc(cx + cw / 2.0, cy + ch / 2.0, cw / 2.0, 0, 2 * math.pi)
    cr.set_source_rgba(1, 1, 1, 0.25 if hover_btn == "close" else 0.12)
    cr.fill()
    cr.set_line_width(2.0)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_source_rgba(0.92, 0.94, 0.98, 0.92)
    pad_x = 12.0
    cr.move_to(cx + pad_x, cy + pad_x)
    cr.line_to(cx + cw - pad_x, cy + ch - pad_x)
    cr.move_to(cx + cw - pad_x, cy + pad_x)
    cr.line_to(cx + pad_x, cy + ch - pad_x)
    cr.stroke()

    # Pin toggle button
    px, py, pw, ph = rects["pin"]
    cr.arc(px + pw / 2.0, py + ph / 2.0, pw / 2.0, 0, 2 * math.pi)
    if pinned:
        cr.set_source_rgba(0.22, 0.74, 0.97, 0.28 if hover_btn == "pin" else 0.20)
    else:
        cr.set_source_rgba(1, 1, 1, 0.22 if hover_btn == "pin" else 0.10)
    cr.fill()
    if pinned:
        cr.set_line_width(1.1)
        cr.set_source_rgba(0.22, 0.74, 0.97, 0.65)
        cr.arc(px + pw / 2.0, py + ph / 2.0, pw / 2.0 - 0.5, 0, 2 * math.pi)
        cr.stroke()
    _draw_pin_glyph(cr, px + pw / 2.0, py + ph / 2.0, pinned)


class FloatingPillOverlay:
    """In-process native GTK3 + Cairo floating pill (fallback when XWayland subprocess is unavailable)."""

    WIDTH = PILL_WIDTH
    HEIGHT = PILL_HEIGHT

    def __init__(
        self,
        *,
        on_start: Callable[[], None] | None = None,
        on_stop: Callable[[], None],
        on_cancel: Callable[[], None],
        on_close: Callable[[], None] | None = None,
        on_toggle_pin: Callable[[bool], None] | None = None,
        on_moved: Callable[[int, int], None] | None = None,
        initial_pos: tuple[int, int] = (-1, -1),
        pinned: bool = True,
    ) -> None:
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_cancel = on_cancel
        self._on_close = on_close
        self._on_toggle_pin = on_toggle_pin
        self._on_moved = on_moved
        self._win: Gtk.Window | None = None
        self._area: Gtk.DrawingArea | None = None
        self._tick_id = 0
        self._keep_id = 0
        self._hide_timer_id = 0
        self._save_pos_id = 0
        self._state = "idle"
        self._caption = ""
        self._start_ts = 0.0
        self._bars = [0.12] * 14
        self._level = 0.0
        self._hover_btn = ""
        self._pinned = bool(pinned)
        self._pos = initial_pos
        self._pos_initialized = False
        self._visible = False

    @property
    def is_visible(self) -> bool:
        return self._visible

    def _default_position(self, win: Gtk.Window) -> tuple[int, int]:
        display = win.get_display()
        mon = display.get_primary_monitor() or display.get_monitor(0)
        if mon:
            geo = mon.get_workarea() if hasattr(mon, "get_workarea") else mon.get_geometry()
            return (
                geo.x + max(16, (geo.width - self.WIDTH) // 2),
                geo.y + max(16, geo.height - self.HEIGHT - 28),
            )
        return (120, 120)

    def _ensure_window(self) -> Gtk.Window:
        if self._win is not None:
            return self._win

        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title("آوانویس")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_urgency_hint(False)
        win.set_keep_above(True)
        win.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        win.stick()
        win.set_accept_focus(False)
        win.set_focus_on_map(False)
        win.set_app_paintable(True)
        win.set_default_size(self.WIDTH, self.HEIGHT)
        win.set_size_request(self.WIDTH, self.HEIGHT)

        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            win.set_visual(visual)

        area = Gtk.DrawingArea()
        area.set_size_request(self.WIDTH, self.HEIGHT)
        area.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        area.connect("draw", self._on_draw)
        area.connect("button-press-event", self._on_click)
        area.connect("motion-notify-event", self._on_motion)
        area.connect("leave-notify-event", self._on_leave)
        win.add(area)

        win.connect("map-event", self._on_map)
        win.connect("configure-event", self._on_configure)

        self._win = win
        self._area = area
        return win

    def _on_map(self, win: Gtk.Window, _ev) -> bool:
        win.set_keep_above(True)
        win.stick()
        win.set_accept_focus(False)
        if not self._pos_initialized:
            x, y = self._pos
            if x < 0 or y < 0:
                x, y = self._default_position(win)
            win.move(int(x), int(y))
            self._pos_initialized = True
        return False

    def _on_configure(self, _win: Gtk.Window, event) -> bool:
        if self._visible and self._pos_initialized:
            new_pos = (int(event.x), int(event.y))
            if new_pos != self._pos:
                self._pos = new_pos
                if self._save_pos_id:
                    GLib.source_remove(self._save_pos_id)
                self._save_pos_id = GLib.timeout_add(450, self._flush_pos)
        return False

    def _flush_pos(self) -> bool:
        self._save_pos_id = 0
        if self._on_moved and self._pos[0] >= 0 and self._pos[1] >= 0:
            self._on_moved(self._pos[0], self._pos[1])
        return False

    def _reassert_top(self) -> bool:
        if not self._visible or not self._win:
            self._keep_id = 0
            return False
        self._win.set_keep_above(True)
        self._win.stick()
        return True

    def _on_motion(self, _widget, event) -> bool:
        rects = pill_button_rects(self.WIDTH)
        prev = self._hover_btn
        self._hover_btn = ""
        for name, rect in rects.items():
            if _hit_rect(event.x, event.y, rect):
                self._hover_btn = name
                break
        if prev != self._hover_btn and self._area:
            self._area.queue_draw()
        return False

    def _on_leave(self, _widget, _event) -> bool:
        if self._hover_btn:
            self._hover_btn = ""
            if self._area:
                self._area.queue_draw()
        return False

    def _on_click(self, _widget, event) -> bool:
        if event.button != 1:
            return False
        rects = pill_button_rects(self.WIDTH)
        if _hit_rect(event.x, event.y, rects["primary"]):
            if self._state in ("recording", "connecting"):
                self._on_stop()
            elif self._state == "idle" and self._on_start:
                self._on_start()
            return True
        if _hit_rect(event.x, event.y, rects["close"]):
            if self._state in ("recording", "connecting"):
                self._on_cancel()
            else:
                self.hide()
                if self._on_close:
                    self._on_close()
            return True
        if _hit_rect(event.x, event.y, rects["pin"]):
            self._pinned = not self._pinned
            if self._on_toggle_pin:
                self._on_toggle_pin(self._pinned)
            if self._area:
                self._area.queue_draw()
            return True
        if self._win:
            self._win.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
        return True

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)
        if self._area and self._visible:
            self._area.queue_draw()

    def set_position(self, x: int, y: int) -> None:
        self._pos = (int(x), int(y))
        if self._win and x >= 0 and y >= 0:
            self._win.move(int(x), int(y))
            self._pos_initialized = True

    def show_state(self, state: str, caption: str = "", auto_hide_ms: int = 0) -> None:
        if self._hide_timer_id:
            GLib.source_remove(self._hide_timer_id)
            self._hide_timer_id = 0

        self._state = state
        if state == "connecting" or (state == "recording" and self._start_ts == 0.0):
            self._start_ts = time.monotonic()
        elif state == "idle":
            self._start_ts = 0.0
            self._level = 0.0
        if caption is not None:
            self._caption = caption

        win = self._ensure_window()
        if not self._pos_initialized:
            x, y = self._pos
            if x < 0 or y < 0:
                x, y = self._default_position(win)
            win.move(int(x), int(y))
            self._pos_initialized = True
        win.set_keep_above(True)
        win.stick()
        win.show_all()
        self._visible = True
        if self._area:
            self._area.queue_draw()

        if not self._tick_id and state in ("connecting", "recording", "cleaning"):
            self._tick_id = GLib.timeout_add(65, self._on_tick)
        if not self._keep_id:
            self._keep_id = GLib.timeout_add(1600, self._reassert_top)

        if auto_hide_ms > 0:
            self._hide_timer_id = GLib.timeout_add(auto_hide_ms, self._auto_hide_cb)

    def _auto_hide_cb(self) -> bool:
        self._hide_timer_id = 0
        if self._pinned:
            self.show_state("idle", "")
        else:
            self.hide()
        return False

    def update_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def update_caption(self, caption: str) -> None:
        self._caption = caption
        if self._area and self._visible:
            self._area.queue_draw()

    def hide(self) -> None:
        self._visible = False
        if self._hide_timer_id:
            GLib.source_remove(self._hide_timer_id)
            self._hide_timer_id = 0
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0
        if self._keep_id:
            GLib.source_remove(self._keep_id)
            self._keep_id = 0
        self._start_ts = 0.0
        self._level = 0.0
        self._bars = [0.12] * len(self._bars)
        if self._win:
            self._win.hide()

    def close(self) -> None:
        self.hide()
        if self._win:
            self._win.destroy()
            self._win = None

    def _on_tick(self) -> bool:
        if self._state not in ("connecting", "recording", "cleaning"):
            self._tick_id = 0
            return False
        t = time.monotonic()
        n = len(self._bars)
        for i in range(n):
            if self._state == "recording":
                center_weight = 1.0 - abs(i - (n - 1) / 2.0) / (n / 1.8)
                ripple = 0.72 + 0.28 * math.sin(t * 7.5 + i * 0.7)
                target = max(0.10, min(1.0, self._level * (0.45 + 0.85 * center_weight) * ripple + 0.06))
            else:
                target = 0.18 + 0.18 * (0.5 + 0.5 * math.sin(t * 5.0 - i * 0.55))
            self._bars[i] = self._bars[i] * 0.58 + target * 0.42
        if self._area:
            self._area.queue_draw()
        return True

    def _on_draw(self, _widget, cr: cairo.Context) -> bool:
        render_pill_cairo(
            cr,
            width=self.WIDTH,
            height=self.HEIGHT,
            state=self._state,
            caption=self._caption,
            start_ts=self._start_ts,
            bars=self._bars,
            pinned=self._pinned,
            hover_btn=self._hover_btn,
        )
        return True


class XWaylandPillProxy:
    """Runs the floating pill in an isolated GDK_BACKEND=x11 subprocess so GNOME Wayland enforces real Always-On-Top."""

    def __init__(
        self,
        *,
        on_start: Callable[[], None] | None = None,
        on_stop: Callable[[], None],
        on_cancel: Callable[[], None],
        on_close: Callable[[], None] | None = None,
        on_toggle_pin: Callable[[bool], None] | None = None,
        on_moved: Callable[[int, int], None] | None = None,
        initial_pos: tuple[int, int] = (-1, -1),
        pinned: bool = True,
    ) -> None:
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_cancel = on_cancel
        self._on_close = on_close
        self._on_toggle_pin = on_toggle_pin
        self._on_moved = on_moved
        self._pos = initial_pos
        self._pinned = bool(pinned)
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._visible = False
        self._closed = False
        self._fallback: FloatingPillOverlay | None = None

    @property
    def is_visible(self) -> bool:
        if self._fallback is not None:
            return self._fallback.is_visible
        return self._visible

    def _ensure_proc(self) -> bool:
        if self._closed:
            return False
        if self._fallback is not None:
            return False
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if not os.environ.get("DISPLAY"):
                self._fallback = FloatingPillOverlay(
                    on_start=self._on_start,
                    on_stop=self._on_stop,
                    on_cancel=self._on_cancel,
                    on_close=self._on_close,
                    on_toggle_pin=self._on_toggle_pin,
                    on_moved=self._on_moved,
                    initial_pos=self._pos,
                    pinned=self._pinned,
                )
                return False

            env = os.environ.copy()
            env["GDK_BACKEND"] = "x11"
            root_path = str(Path(__file__).resolve().parent.parent)
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{root_path}:{existing_pp}" if existing_pp else root_path
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "avanovis.overlay_x11"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    env=env,
                )
                self._proc = proc
                self._reader = threading.Thread(target=self._read_events, args=(proc,), daemon=True)
                self._reader.start()
            except OSError:
                self._fallback = FloatingPillOverlay(
                    on_start=self._on_start,
                    on_stop=self._on_stop,
                    on_cancel=self._on_cancel,
                    on_close=self._on_close,
                    on_toggle_pin=self._on_toggle_pin,
                    on_moved=self._on_moved,
                    initial_pos=self._pos,
                    pinned=self._pinned,
                )
                return False
        # Push saved initial state
        self._send({"cmd": "init", "x": self._pos[0], "y": self._pos[1], "pinned": self._pinned})
        return True

    def _send(self, obj: dict) -> None:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return
            try:
                proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except OSError:
                pass

    def _read_events(self, proc: subprocess.Popen[str]) -> None:
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ev = msg.get("event")
                if ev == "start" and self._on_start:
                    GLib.idle_add(self._on_start)
                elif ev == "stop":
                    GLib.idle_add(self._on_stop)
                elif ev == "cancel":
                    GLib.idle_add(self._on_cancel)
                elif ev == "close":
                    self._visible = False
                    if self._on_close:
                        GLib.idle_add(self._on_close)
                elif ev == "pin":
                    self._pinned = bool(msg.get("pinned", True))
                    if self._on_toggle_pin:
                        GLib.idle_add(self._on_toggle_pin, self._pinned)
                elif ev == "moved":
                    x = int(msg.get("x", -1))
                    y = int(msg.get("y", -1))
                    if x >= 0 and y >= 0:
                        self._pos = (x, y)
                        if self._on_moved:
                            GLib.idle_add(self._on_moved, x, y)
        except OSError:
            pass

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)
        if self._fallback is not None:
            self._fallback.set_pinned(pinned)
            return
        if self._proc is not None and self._proc.poll() is None:
            self._send({"cmd": "pin", "pinned": self._pinned})

    def set_position(self, x: int, y: int) -> None:
        self._pos = (int(x), int(y))
        if self._fallback is not None:
            self._fallback.set_position(x, y)
            return
        if self._proc is not None and self._proc.poll() is None:
            self._send({"cmd": "move", "x": int(x), "y": int(y)})

    def show_state(self, state: str, caption: str = "", auto_hide_ms: int = 0) -> None:
        if self._ensure_proc():
            self._visible = True
            self._send(
                {
                    "cmd": "show",
                    "state": state,
                    "caption": caption,
                    "auto_hide_ms": int(auto_hide_ms),
                    "pinned": self._pinned,
                }
            )
        elif self._fallback is not None:
            self._fallback.show_state(state, caption, auto_hide_ms)

    def update_level(self, level: float) -> None:
        if self._fallback is not None:
            self._fallback.update_level(level)
            return
        if self._visible and self._proc is not None and self._proc.poll() is None:
            self._send({"cmd": "level", "level": round(float(level), 3)})

    def update_caption(self, caption: str) -> None:
        if self._fallback is not None:
            self._fallback.update_caption(caption)
            return
        if self._visible and self._proc is not None and self._proc.poll() is None:
            self._send({"cmd": "caption", "caption": caption})

    def hide(self) -> None:
        self._visible = False
        if self._fallback is not None:
            self._fallback.hide()
            return
        if self._proc is not None and self._proc.poll() is None:
            self._send({"cmd": "hide"})

    def close(self) -> None:
        self._closed = True
        self._visible = False
        if self._fallback is not None:
            self._fallback.close()
            self._fallback = None
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.2)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.8)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass


def create_pill_overlay(**kwargs):
    """Create the best floating pill implementation for the current Linux desktop."""
    if os.environ.get("DISPLAY"):
        return XWaylandPillProxy(**kwargs)
    return FloatingPillOverlay(**kwargs)
