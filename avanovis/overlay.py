"""Ultra-lightweight native GTK3 + Cairo + Pango floating recording pill overlay."""

from __future__ import annotations

import math
import time
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402
import cairo  # noqa: E402


class FloatingPillOverlay:
    """Compact transparent pill showing live waveform, timer, interim Persian text, and Stop/Cancel."""

    WIDTH = 420
    HEIGHT = 86

    def __init__(
        self,
        *,
        on_stop: Callable[[], None],
        on_cancel: Callable[[], None],
    ) -> None:
        self._on_stop = on_stop
        self._on_cancel = on_cancel
        self._win: Gtk.Window | None = None
        self._area: Gtk.DrawingArea | None = None
        self._tick_id = 0
        self._state = "idle"
        self._caption = ""
        self._start_ts = 0.0
        self._bars = [0.12] * 14
        self._level = 0.0
        self._hover_btn = ""  # "stop" | "cancel" | ""
        self._hide_timer_id = 0

    def _ensure_window(self) -> Gtk.Window:
        if self._win is not None:
            return self._win

        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title("آوانویس")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_keep_above(True)
        # Crucial for system-wide dictation: do not steal focus from active target app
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

        self._win = win
        self._area = area
        return win

    def _stop_rect(self) -> tuple[float, float, float, float]:
        # Left side (RTL end action): prominent Stop & Insert button
        return (16.0, 22.0, 42.0, 42.0)

    def _cancel_rect(self) -> tuple[float, float, float, float]:
        return (66.0, 26.0, 34.0, 34.0)

    @staticmethod
    def _hit(x: float, y: float, rect: tuple[float, float, float, float]) -> bool:
        rx, ry, rw, rh = rect
        return rx <= x <= rx + rw and ry <= y <= ry + rh

    def _on_motion(self, _widget, event) -> bool:
        prev = self._hover_btn
        if self._hit(event.x, event.y, self._stop_rect()):
            self._hover_btn = "stop"
        elif self._hit(event.x, event.y, self._cancel_rect()):
            self._hover_btn = "cancel"
        else:
            self._hover_btn = ""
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
        if self._hit(event.x, event.y, self._stop_rect()):
            if self._state in ("recording", "connecting"):
                self._on_stop()
            return True
        if self._hit(event.x, event.y, self._cancel_rect()):
            if self._state in ("recording", "connecting"):
                self._on_cancel()
            else:
                self.hide()
            return True
        # Allow dragging pill if user wants to move it
        if self._win:
            self._win.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
        return True

    def show_state(self, state: str, caption: str = "", auto_hide_ms: int = 0) -> None:
        if self._hide_timer_id:
            GLib.source_remove(self._hide_timer_id)
            self._hide_timer_id = 0

        self._state = state
        if state == "connecting" or (state == "recording" and self._start_ts == 0.0):
            self._start_ts = time.monotonic()
        if caption is not None:
            self._caption = caption

        win = self._ensure_window()
        win.set_position(Gtk.WindowPosition.CENTER)
        win.show_all()
        if self._area:
            self._area.queue_draw()

        if not self._tick_id and state in ("connecting", "recording", "cleaning"):
            self._tick_id = GLib.timeout_add(65, self._on_tick)

        if auto_hide_ms > 0:
            self._hide_timer_id = GLib.timeout_add(auto_hide_ms, self._auto_hide_cb)

    def _auto_hide_cb(self) -> bool:
        self._hide_timer_id = 0
        self.hide()
        return False

    def update_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def update_caption(self, caption: str) -> None:
        self._caption = caption
        if self._area and self._win and self._win.get_visible():
            self._area.queue_draw()

    def hide(self) -> None:
        if self._hide_timer_id:
            GLib.source_remove(self._hide_timer_id)
            self._hide_timer_id = 0
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0
        self._start_ts = 0.0
        self._level = 0.0
        self._bars = [0.12] * len(self._bars)
        if self._win:
            self._win.hide()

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

    @staticmethod
    def _rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_text(
        self,
        cr: cairo.Context,
        text: str,
        x: float,
        y: float,
        width: float,
        *,
        font_desc: str,
        rgba: tuple[float, float, float, float],
        align: Pango.Alignment = Pango.Alignment.RIGHT,
        ellipsize: bool = True,
    ) -> None:
        layout = PangoCairo.create_layout(cr)
        layout.set_text(text, -1)
        desc = Pango.FontDescription.from_string(font_desc)
        layout.set_font_description(desc)
        layout.set_alignment(align)
        layout.set_auto_dir(True)
        layout.set_width(int(width * Pango.SCALE))
        if ellipsize:
            layout.set_ellipsize(Pango.EllipsizeMode.START)
            layout.set_single_paragraph_mode(True)
        cr.set_source_rgba(*rgba)
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)

    def _on_draw(self, _widget, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        pad = 6.0
        w = self.WIDTH - pad * 2
        h = self.HEIGHT - pad * 2
        r = 22.0

        # Accent color by state
        if self._state == "recording":
            accent = (0.97, 0.36, 0.36)
            status_label = "در حال ضبط"
        elif self._state == "connecting":
            accent = (0.98, 0.72, 0.24)
            status_label = "در حال اتصال..."
        elif self._state == "cleaning":
            accent = (0.38, 0.65, 0.98)
            status_label = "در حال تمیزکاری..."
        elif self._state == "done":
            accent = (0.20, 0.83, 0.60)
            status_label = "انجام شد"
        else:
            accent = (0.96, 0.45, 0.50)
            status_label = "خطا"

        # Soft outer shadow
        self._rounded_rect(cr, pad, pad + 2, w, h, r)
        cr.set_source_rgba(0, 0, 0, 0.34)
        cr.fill()

        # Glass background
        self._rounded_rect(cr, pad, pad, w, h, r)
        cr.set_source_rgba(0.06, 0.08, 0.13, 0.93)
        cr.fill_preserve()
        cr.set_line_width(1.25)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.48)
        cr.stroke()

        # Live dot on the right (RTL start)
        dot_cx = self.WIDTH - 28.0
        dot_cy = 30.0
        pulse = 0.5 + 0.5 * math.sin(time.monotonic() * 6.5) if self._state == "recording" else 0.4
        cr.arc(dot_cx, dot_cy, 8.0 + pulse * 3.0, 0, 2 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.20 + pulse * 0.15)
        cr.fill()
        cr.arc(dot_cx, dot_cy, 4.8, 0, 2 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 1.0)
        cr.fill()

        # Status text + elapsed timer
        elapsed = int(max(0.0, time.monotonic() - self._start_ts)) if self._start_ts > 0 else 0
        timer_text = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
        self._draw_text(
            cr,
            f"{status_label}   {timer_text}" if self._state in ("recording", "connecting") else status_label,
            116.0,
            19.0,
            self.WIDTH - 156.0,
            font_desc="Vazirmatn SemiBold 10",
            rgba=(0.95, 0.97, 1.0, 0.96),
            align=Pango.Alignment.RIGHT,
            ellipsize=False,
        )

        # Waveform bars or live interim caption
        if self._caption.strip():
            self._draw_text(
                cr,
                self._caption.strip(),
                114.0,
                46.0,
                self.WIDTH - 134.0,
                font_desc="Vazirmatn 9.5",
                rgba=(0.79, 0.84, 0.92, 0.92),
                align=Pango.Alignment.RIGHT,
                ellipsize=True,
            )
        else:
            bar_count = len(self._bars)
            bar_w = 4.0
            gap = 4.5
            total_w = bar_count * bar_w + (bar_count - 1) * gap
            start_x = self.WIDTH - 24.0 - total_w
            base_y = 57.0
            for idx, val in enumerate(self._bars):
                bh = max(4.0, val * 22.0)
                bx = start_x + idx * (bar_w + gap)
                self._rounded_rect(cr, bx, base_y - bh / 2.0, bar_w, bh, 2.0)
                cr.set_source_rgba(accent[0], accent[1], accent[2], 0.45 + 0.5 * val)
                cr.fill()

        # Stop & Insert button
        sx, sy, sw, sh = self._stop_rect()
        cr.arc(sx + sw / 2.0, sy + sh / 2.0, sw / 2.0, 0, 2 * math.pi)
        alpha = 1.0 if self._hover_btn == "stop" else 0.90
        cr.set_source_rgba(accent[0], accent[1], accent[2], alpha)
        cr.fill()
        # Rounded stop square icon
        self._rounded_rect(cr, sx + 14.0, sy + 14.0, 14.0, 14.0, 3.0)
        cr.set_source_rgba(1, 1, 1, 0.96)
        cr.fill()

        # Cancel (X) button
        cx, cy, cw, ch = self._cancel_rect()
        cr.arc(cx + cw / 2.0, cy + ch / 2.0, cw / 2.0, 0, 2 * math.pi)
        bg_a = 0.24 if self._hover_btn == "cancel" else 0.12
        cr.set_source_rgba(1, 1, 1, bg_a)
        cr.fill()
        cr.set_line_width(2.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_source_rgba(0.92, 0.94, 0.98, 0.9)
        pad_x = 12.0
        cr.move_to(cx + pad_x, cy + pad_x)
        cr.line_to(cx + cw - pad_x, cy + ch - pad_x)
        cr.move_to(cx + cw - pad_x, cy + pad_x)
        cr.line_to(cx + pad_x, cy + ch - pad_x)
        cr.stroke()

        return True
