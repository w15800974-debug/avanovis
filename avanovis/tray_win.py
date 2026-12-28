"""Windows System Tray using pystray + Pillow with dynamic idle/rec/busy icons and Persian menu."""

from __future__ import annotations

import threading
from typing import Callable


def _build_tray_icon(state: str):
    from PIL import Image, ImageDraw

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if state == "recording":
        draw.ellipse([6, 6, 58, 58], fill=(244, 63, 94, 58))
        draw.ellipse([16, 16, 48, 48], fill=(244, 63, 94, 255))
        draw.ellipse([26, 26, 38, 38], fill=(255, 255, 255, 255))
        return img

    color = (245, 158, 11, 255) if state in ("connecting", "cleaning") else (56, 189, 248, 255)
    soft = (253, 230, 138, 255) if state in ("connecting", "cleaning") else (241, 245, 249, 255)
    bars = [
        (8, 26, 15, 38, soft),
        (19, 17, 26, 47, soft),
        (30, 9, 37, 55, color),
        (41, 19, 48, 45, soft),
        (52, 26, 59, 38, soft),
    ]
    for x0, y0, x1, y1, fill in bars:
        draw.rounded_rectangle([x0, y0, x1, y1], radius=3.5, fill=fill)
    return img


class WindowsSystemTray:
    """Thread-hosted pystray icon matching Ubuntu StatusNotifierItem actions."""

    def __init__(
        self,
        *,
        on_toggle_record: Callable[[], None],
        on_cancel_record: Callable[[], None],
        on_toggle_pill: Callable[[], None],
        on_show_window: Callable[[], None],
        on_open_tab: Callable[[str], None],
        on_copy_last: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_toggle_record = on_toggle_record
        self._on_cancel_record = on_cancel_record
        self._on_toggle_pill = on_toggle_pill
        self._on_show_window = on_show_window
        self._on_open_tab = on_open_tab
        self._on_copy_last = on_copy_last
        self._on_quit = on_quit

        self._icon = None
        self._state = "idle"
        self._shortcut_label = ""
        self._has_last = False

    def start(self) -> bool:
        try:
            import pystray

            self._icon = pystray.Icon(
                "avanovis",
                _build_tray_icon("idle"),
                "آوانویس — آماده ضبط",
                menu=self._make_menu(pystray),
            )
            threading.Thread(target=self._icon.run, name="avanovis-win-tray", daemon=True).start()
            return True
        except Exception:
            return False

    def _make_menu(self, pystray):
        rec_active = self._state in ("recording", "connecting")
        hint = f" ({self._shortcut_label})" if self._shortcut_label else ""
        rec_label = "توقف ضبط و درج متن" if rec_active else f"شروع ضبط سریع{hint}"
        items = [
            pystray.MenuItem(rec_label, lambda _i, _it: self._on_toggle_record(), default=False),
        ]
        if rec_active:
            items.append(pystray.MenuItem("لغو ضبط جاری", lambda _i, _it: self._on_cancel_record()))
        items.extend(
            [
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("نمایش / مخفی نوار شناور", lambda _i, _it: self._on_toggle_pill()),
                pystray.MenuItem("باز کردن آوانویس", lambda _i, _it: self._on_show_window(), default=True),
                pystray.MenuItem("تبدیل فایل صوتی", lambda _i, _it: self._on_open_tab("file")),
                pystray.MenuItem("کپی آخرین متن", lambda _i, _it: self._on_copy_last(), enabled=lambda _it: self._has_last),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("تنظیمات", lambda _i, _it: self._on_open_tab("settings")),
                pystray.MenuItem("خروج", lambda _i, _it: self._on_quit()),
            ]
        )
        return pystray.Menu(*items)

    def update_state(self, state: str, shortcut_label: str = "", has_last: bool | None = None) -> None:
        self._state = state
        if shortcut_label:
            self._shortcut_label = shortcut_label
        if has_last is not None:
            self._has_last = has_last
        icon = self._icon
        if icon is None:
            return
        try:
            import pystray

            tips = {
                "idle": "آوانویس — آماده ضبط",
                "connecting": "آوانویس — در حال اتصال...",
                "recording": "آوانویس — در حال ضبط صدا...",
                "cleaning": "آوانویس — در حال تمیزکاری متن...",
            }
            icon.icon = _build_tray_icon(state)
            icon.title = tips.get(state, "آوانویس")
            icon.menu = self._make_menu(pystray)
            icon.update_menu()
        except Exception:
            pass

    def notify(self, title: str, message: str) -> None:
        icon = self._icon
        if icon is None:
            return
        try:
            icon.notify(message, title)
        except Exception:
            pass

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
