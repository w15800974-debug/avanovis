"""Native Windows 10/11 integration: RegisterHotKey, CF_UNICODETEXT clipboard, SendInput paste, Registry autostart, single-instance."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from typing import Any, Callable

# Win32 constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_V = 0x56

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

SPECIAL_VK: dict[str, int] = {
    "space": 0x20,
    "return": 0x0D,
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "pageup": 0x21,
    "page_down": 0x22,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
for _n in range(1, 25):
    SPECIAL_VK[f"f{_n}"] = 0x6F + _n

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


def parse_shortcut_win(accel: str) -> tuple[int, int] | None:
    """Convert accelerator string like '<Super><Alt>r' or '<Control><Shift>space' to (win32_mods, vk)."""
    if not accel or not accel.strip():
        return None
    text = accel.strip()
    mods = 0
    for tag, flag in (
        ("<Primary>", MOD_CONTROL),
        ("<Control>", MOD_CONTROL),
        ("<Ctrl>", MOD_CONTROL),
        ("<Alt>", MOD_ALT),
        ("<Shift>", MOD_SHIFT),
        ("<Super>", MOD_WIN),
        ("<Meta>", MOD_WIN),
        ("<Win>", MOD_WIN),
    ):
        if tag.lower() in text.lower():
            mods |= flag
    # Remove all <...> modifier tokens
    key = text
    while "<" in key and ">" in key:
        start = key.index("<")
        end = key.index(">", start)
        key = key[:start] + key[end + 1 :]
    key = key.strip().lower()
    if not key:
        return None
    if key in SPECIAL_VK:
        vk = SPECIAL_VK[key]
    elif len(key) == 1 and "a" <= key <= "z":
        vk = ord(key.upper())
    elif len(key) == 1 and "0" <= key <= "9":
        vk = ord(key)
    else:
        return None
    return mods | MOD_NOREPEAT, vk


def format_shortcut_display(accel: str) -> str:
    if not accel:
        return "تنظیم نشده"
    text = accel
    for old, new in (
        ("<Primary>", "Ctrl + "),
        ("<Control>", "Ctrl + "),
        ("<Ctrl>", "Ctrl + "),
        ("<Super>", "Win + "),
        ("<Meta>", "Win + "),
        ("<Win>", "Win + "),
        ("<Alt>", "Alt + "),
        ("<Shift>", "Shift + "),
    ):
        text = text.replace(old, new)
    parts = [p.strip() for p in text.split("+") if p.strip()]
    if parts:
        last = parts[-1]
        parts[-1] = last.upper() if len(last) == 1 else ("Space" if last.lower() == "space" else last.capitalize())
    return " + ".join(parts)


def open_external_url(url: str) -> bool:
    if not url or not url.startswith(("https://", "http://", "mailto:")):
        return False
    try:
        if hasattr(os, "startfile"):
            os.startfile(url)  # type: ignore[attr-defined]
            return True
    except OSError:
        pass
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def get_exe_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" -m avanovis.app_win'


def get_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "Avanovis")
            return bool(val)
    except OSError:
        return False


def set_autostart(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, "Avanovis", 0, winreg.REG_SZ, f"{get_exe_command()} --hidden")
            else:
                try:
                    winreg.DeleteValue(key, "Avanovis")
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def copy_to_clipboard(text: str) -> bool:
    """Copy UTF-16LE Unicode/Persian text natively via Win32 clipboard."""
    if not text or sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

    data = (text + "\x00").encode("utf-16-le")
    for _ in range(6):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not hmem:
                    return False
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    kernel32.GlobalFree(hmem)
                    return False
                ctypes.memmove(ptr, data, len(data))
                kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                    kernel32.GlobalFree(hmem)
                    return False
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.025)
    return False


def read_clipboard() -> str | None:
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                    return None
                handle = user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return None
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return None
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return None


def _send_paste_keys(shift: bool = False) -> bool:
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32

    def _ev(vk: int, up: bool = False) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki.wVk = vk
        inp.ki.wScan = 0
        inp.ki.dwFlags = KEYEVENTF_KEYUP if up else 0
        inp.ki.time = 0
        inp.ki.dwExtraInfo = 0
        return inp

    seq = [_ev(VK_CONTROL)]
    if shift:
        seq.append(_ev(VK_SHIFT))
    seq.extend([_ev(VK_V), _ev(VK_V, up=True)])
    if shift:
        seq.append(_ev(VK_SHIFT, up=True))
    seq.append(_ev(VK_CONTROL, up=True))

    arr = (_INPUT * len(seq))(*seq)
    sent = user32.SendInput(len(seq), ctypes.byref(arr), ctypes.sizeof(_INPUT))
    return sent == len(seq)


def apply_overlay_exstyle(hwnd: int) -> bool:
    """Apply WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW so pill never steals focus or drops behind."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        get_wl = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_wl = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_wl.argtypes = [wintypes.HWND, ctypes.c_int]
        get_wl.restype = ULONG_PTR
        set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ULONG_PTR]
        set_wl.restype = ULONG_PTR

        ex_style = int(get_wl(hwnd, GWL_EXSTYLE))
        ex_style = (ex_style | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        set_wl(hwnd, GWL_EXSTYLE, ex_style)
        user32.SetWindowPos(
            hwnd,
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
        return True
    except Exception:
        return False


def assert_hwnd_topmost(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        ctypes.windll.user32.SetWindowPos(
            hwnd,
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def get_screen_size() -> tuple[int, int]:
    user32 = ctypes.windll.user32
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def find_hwnd_by_title(title: str) -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.user32.FindWindowW(None, title) or 0)


class WindowsHotkeyManager:
    """Thread-hosted native Win32 RegisterHotKey listener (zero admin required)."""

    HOTKEY_ID = 1

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._binding = ""
        self._enabled = False
        self._registered = False
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._last_error = ""

    @property
    def is_registered(self) -> bool:
        return self._registered

    @property
    def last_error(self) -> str:
        return self._last_error

    def apply(self, binding: str, enabled: bool = True) -> dict[str, Any]:
        self.stop()
        with self._lock:
            self._binding = binding.strip()
            self._enabled = bool(enabled)
            self._last_error = ""
            self._registered = False
            if not self._enabled or not self._binding:
                return {"ok": True, "bound": False, "binding": ""}
            parsed = parse_shortcut_win(self._binding)
            if not parsed:
                self._last_error = f"فرمت شورتکات نامعتبر است: {self._binding}"
                return {"ok": False, "error": self._last_error}
            mods, vk = parsed
            self._stop_event.clear()
            self._ready_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                args=(mods, vk),
                name="avanovis-win-hotkey",
                daemon=True,
            )
            self._thread.start()
        self._ready_event.wait(timeout=2.0)
        if self._registered:
            return {"ok": True, "bound": True, "binding": self._binding, "command": f"{get_exe_command()} --toggle-record"}
        return {"ok": False, "error": self._last_error or "این کلید ترکیبی در ویندوز توسط برنامه دیگری اشغال است."}

    def _loop(self, mods: int, vk: int) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())
        # Ensure message queue exists
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        ok = bool(user32.RegisterHotKey(None, self.HOTKEY_ID, mods, vk))
        if not ok:
            self._last_error = "ثبت شورتکات سراسری در ویندوز ناموفق بود (ممکن است کلید قبلاً استفاده شده باشد)."
            self._registered = False
            self._ready_event.set()
            return
        self._registered = True
        self._ready_event.set()
        try:
            while not self._stop_event.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    try:
                        self._on_trigger()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)
            self._registered = False
            self._thread_id = 0

    def stop(self) -> None:
        self._stop_event.set()
        tid = self._thread_id
        if tid and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        t = self._thread
        self._thread = None
        if t and t is not threading.current_thread():
            t.join(timeout=1.5)


class WindowsPasteController:
    """Native Win32 Unicode clipboard + layout-independent SendInput paste."""

    def __init__(self, hotkey_mgr: WindowsHotkeyManager | None = None) -> None:
        self.hotkey_mgr = hotkey_mgr

    def paste_text(
        self,
        text: str,
        *,
        copy_to_clipboard_enabled: bool = True,
        auto_paste: bool = True,
        paste_mode: str = "ctrl_v",
        restore_clipboard: bool = False,
        restore_token: str = "",  # Unused on Windows; preserves shared interface
    ) -> dict[str, Any]:
        if not text:
            return {"copied": False, "pasted": False, "backend": "none"}
        prev_clip = read_clipboard() if (auto_paste and restore_clipboard) else None
        copied = copy_to_clipboard(text) if (copy_to_clipboard_enabled or auto_paste) else False
        if not auto_paste or not copied:
            return {"copied": copied, "pasted": False, "backend": "clipboard" if copied else "none"}

        time.sleep(0.09)
        pasted = _send_paste_keys(shift=(paste_mode == "ctrl_shift_v"))
        if pasted and restore_clipboard and prev_clip is not None:
            def _restore() -> None:
                time.sleep(0.4)
                copy_to_clipboard(prev_clip)

            threading.Thread(target=_restore, daemon=True).start()
        return {"copied": copied, "pasted": pasted, "backend": "win32_sendinput" if pasted else "clipboard"}

    def diagnostics(self) -> dict[str, Any]:
        hotkey_bound = bool(self.hotkey_mgr and self.hotkey_mgr.is_registered)
        return {
            "platform": "win32",
            "session_type": "windows",
            "desktop": "Windows 10/11",
            "pw_record": False,
            "arecord": False,
            "sounddevice": True,
            "wl_copy": False,
            "xclip": False,
            "win_clipboard": True,
            "ffmpeg": False,
            "portal_available": False,
            "portal_authorized": False,
            "ydotool_installed": False,
            "ydotool_usable": False,
            "wtype": False,
            "xdotool": False,
            "gnome_shortcut": {"supported": False, "bound": hotkey_bound, "binding": "", "command": ""},
            "win_hotkey_bound": hotkey_bound,
            "cli_command": f"{get_exe_command()} --toggle-record",
            "autostart_enabled": get_autostart_enabled(),
            "active_paste_backend": "win32_sendinput",
        }

    def close(self) -> None:
        if self.hotkey_mgr:
            self.hotkey_mgr.stop()
