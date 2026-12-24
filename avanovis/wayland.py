"""Ubuntu Wayland & X11 system integration: global shortcuts, clipboard, auto-paste, autostart."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

GNOME_MEDIA_KEYS_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_CUSTOM_KEY_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
AVANOVIS_KEY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/avanovis/"

# Linux evdev keycodes (layout-independent: works identically on Persian and English layouts!)
EVDEV_LEFTCTRL = 29
EVDEV_LEFTSHIFT = 42
EVDEV_V = 47


def detect_session_type() -> str:
    st = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    if st in ("wayland", "x11"):
        return st
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def detect_desktop() -> str:
    return os.environ.get("XDG_CURRENT_DESKTOP", "").strip() or os.environ.get("DESKTOP_SESSION", "").strip()


def is_gnome_desktop() -> bool:
    desk = detect_desktop().lower()
    return "gnome" in desk or "ubuntu" in desk or "unity" in desk


def get_avanovis_command() -> str:
    found = shutil.which("avanovis")
    if found:
        return found
    # Fallback when running directly from source tree
    repo_bin = Path(__file__).resolve().parent.parent / "bin" / "avanovis"
    if repo_bin.exists():
        return str(repo_bin)
    return f"{sys.executable} -m avanovis"


def format_shortcut_display(accel: str) -> str:
    if not accel:
        return "تنظیم نشده"
    text = accel
    replacements = [
        ("<Primary>", "Ctrl + "),
        ("<Control>", "Ctrl + "),
        ("<Ctrl>", "Ctrl + "),
        ("<Super>", "Super + "),
        ("<Meta>", "Super + "),
        ("<Alt>", "Alt + "),
        ("<Shift>", "Shift + "),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    parts = [p.strip() for p in text.split("+") if p.strip()]
    if parts:
        key = parts[-1]
        if len(key) == 1:
            parts[-1] = key.upper()
        elif key.lower() == "space":
            parts[-1] = "Space"
        else:
            parts[-1] = key.capitalize()
    return " + ".join(parts)


def parse_gsettings_array(raw: str) -> list[str]:
    text = raw.strip()
    if not text or text.startswith("@as []"):
        return []
    if text.startswith("@as "):
        text = text[4:].strip()
    try:
        val = ast.literal_eval(text)
        if isinstance(val, (list, tuple)):
            return [str(x) for x in val]
    except (ValueError, SyntaxError):
        pass
    return []


def format_gsettings_array(items: list[str]) -> str:
    if not items:
        return "@as []"
    quoted = ", ".join(repr(x) for x in items)
    return f"[{quoted}]"


def _run_gsettings(args: list[str], timeout: float = 4.0) -> subprocess.CompletedProcess[str] | None:
    if not shutil.which("gsettings"):
        return None
    try:
        return subprocess.run(
            ["gsettings", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def get_gnome_shortcut_status() -> dict[str, Any]:
    if not is_gnome_desktop() or not shutil.which("gsettings"):
        return {"supported": False, "bound": False, "binding": "", "command": ""}
    res = _run_gsettings(["get", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings"])
    if not res or res.returncode != 0:
        return {"supported": False, "bound": False, "binding": "", "command": ""}
    entries = parse_gsettings_array(res.stdout)
    if AVANOVIS_KEY_PATH not in entries:
        return {"supported": True, "bound": False, "binding": "", "command": ""}
    schema = f"{GNOME_CUSTOM_KEY_SCHEMA}:{AVANOVIS_KEY_PATH}"
    b_res = _run_gsettings(["get", schema, "binding"])
    c_res = _run_gsettings(["get", schema, "command"])
    binding = b_res.stdout.strip().strip("'\"") if b_res and b_res.returncode == 0 else ""
    cmd = c_res.stdout.strip().strip("'\"") if c_res and c_res.returncode == 0 else ""
    return {"supported": True, "bound": bool(binding), "binding": binding, "command": cmd}


def apply_gnome_shortcut(binding: str, enabled: bool = True) -> dict[str, Any]:
    """Safely add, update, or disable Avanovis GNOME custom keybinding without touching other bindings."""
    if not is_gnome_desktop() or not shutil.which("gsettings"):
        return {
            "ok": False,
            "error": "ثبت خودکار شورتکات فقط روی میزکار GNOME/Ubuntu فعال است. در سایر محیط‌ها از دستور CLI استفاده کنید.",
        }
    res = _run_gsettings(["get", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings"])
    if not res or res.returncode != 0:
        return {"ok": False, "error": "امکان خواندن تنظیمات شورتکات GNOME وجود ندارد."}

    entries = parse_gsettings_array(res.stdout)
    schema = f"{GNOME_CUSTOM_KEY_SCHEMA}:{AVANOVIS_KEY_PATH}"

    if not enabled or not binding.strip():
        if AVANOVIS_KEY_PATH in entries:
            entries = [e for e in entries if e != AVANOVIS_KEY_PATH]
            _run_gsettings(["set", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings", format_gsettings_array(entries)])
        return {"ok": True, "bound": False, "binding": ""}

    cmd = f"{get_avanovis_command()} --toggle-record"
    if AVANOVIS_KEY_PATH not in entries:
        entries.append(AVANOVIS_KEY_PATH)
        s_res = _run_gsettings(["set", GNOME_MEDIA_KEYS_SCHEMA, "custom-keybindings", format_gsettings_array(entries)])
        if not s_res or s_res.returncode != 0:
            return {"ok": False, "error": "ثبت مسیر شورتکات در GNOME ناموفق بود."}

    for key, val in (("name", "آوانویس - ضبط سریع"), ("command", cmd), ("binding", binding.strip())):
        r = _run_gsettings(["set", schema, key, val])
        if not r or r.returncode != 0:
            err = r.stderr.strip() if r else "خطای نامشخص"
            return {"ok": False, "error": f"خطا در ثبت {key}: {err}"}

    return {"ok": True, "bound": True, "binding": binding.strip(), "command": cmd}


def get_autostart_path() -> Path:
    cfg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(cfg) / "autostart" / "avanovis.desktop"


def set_autostart(enabled: bool) -> bool:
    path = get_autostart_path()
    try:
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            cmd = f"{get_avanovis_command()} --hidden"
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=آوانویس (Avanovis)\n"
                "Comment=تبدیل صوت به متن فارسی و انگلیسی\n"
                f"Exec={cmd}\n"
                "Icon=avanovis\n"
                "Terminal=false\n"
                "Categories=Utility;AudioVideo;\n"
                "X-GNOME-Autostart-enabled=true\n"
            )
            path.write_text(content, encoding="utf-8")
        else:
            if path.exists():
                path.unlink()
        return True
    except OSError:
        return False


def open_external_url(url: str) -> bool:
    if not url or not url.startswith(("https://", "http://", "mailto:")):
        return False
    try:
        from gi.repository import Gio

        Gio.AppInfo.launch_default_for_uri(url, None)
        return True
    except Exception:
        pass
    if shutil.which("xdg-open"):
        try:
            subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            pass
    return False


def copy_to_clipboard(text: str) -> bool:
    """Copy Unicode/Persian text reliably on Wayland (wl-copy) or X11 (xclip/xsel/Gtk)."""
    if not text:
        return False
    session = detect_session_type()
    encoded = text.encode("utf-8")

    if session == "wayland" and shutil.which("wl-copy"):
        try:
            # Close stdout/stderr so wl-copy's background owner daemon never blocks communicate()
            proc = subprocess.Popen(
                ["wl-copy", "--type", "text/plain;charset=utf-8"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdin is not None
            proc.stdin.write(encoded)
            proc.stdin.close()
            proc.wait(timeout=2.0)
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    if shutil.which("xclip"):
        try:
            proc = subprocess.Popen(
                ["xclip", "-selection", "clipboard", "-in"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdin is not None
            proc.stdin.write(encoded)
            proc.stdin.close()
            proc.wait(timeout=2.0)
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    if shutil.which("xsel"):
        try:
            proc = subprocess.Popen(
                ["xsel", "--clipboard", "--input"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdin is not None
            proc.stdin.write(encoded)
            proc.stdin.close()
            proc.wait(timeout=2.0)
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, Gtk

        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(text, -1)
        cb.store()
        return True
    except Exception:
        return False


def read_clipboard() -> str | None:
    session = detect_session_type()
    if session == "wayland" and shutil.which("wl-paste"):
        try:
            res = subprocess.run(
                ["wl-paste", "--no-newline", "--type", "text/plain;charset=utf-8"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                return res.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("xclip"):
        try:
            res = subprocess.run(
                ["xclip", "-selection", "clipboard", "-out"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                return res.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def _detect_ydotool_version() -> str:
    if not shutil.which("ydotool"):
        return ""
    try:
        res = subprocess.run(["ydotool", "--help"], capture_output=True, text=True, timeout=2.0, check=False)
        out = (res.stdout + res.stderr).lower()
        if "keycodes" in out or "keycode:state" in out or "29:1" in out:
            return "v1"
        res2 = subprocess.run(["ydotool", "key", "--help"], capture_output=True, text=True, timeout=2.0, check=False)
        out2 = (res2.stdout + res2.stderr).lower()
        if ":" in out2 and ("pressed" in out2 or "state" in out2 or "keycode" in out2):
            return "v1"
        return "v0"
    except (OSError, subprocess.SubprocessError):
        return ""


def _is_ydotool_usable() -> bool:
    if not shutil.which("ydotool"):
        return False
    if os.access("/dev/uinput", os.W_OK):
        return True
    uid = os.getuid()
    candidates = [
        os.environ.get("YDOTOOL_SOCKET", ""),
        f"/run/user/{uid}/.ydotool_socket",
        "/tmp/.ydotool_socket",
    ]
    return any(c and os.path.exists(c) for c in candidates)


class PortalRemoteDesktopPaste:
    """Rootless GNOME Wayland keyboard paste via org.freedesktop.portal.RemoteDesktop."""

    DEST = "org.freedesktop.portal.Desktop"
    PATH = "/org/freedesktop/portal/desktop"
    IFACE = "org.freedesktop.portal.RemoteDesktop"
    REQ_IFACE = "org.freedesktop.portal.Request"

    def __init__(self, on_token: Callable[[str], None] | None = None) -> None:
        self._on_token = on_token
        self._lock = threading.Lock()
        self._session_handle: str = ""
        self._bus: Any = None

    @property
    def is_ready(self) -> bool:
        return bool(self._session_handle)

    @classmethod
    def is_available(cls) -> bool:
        try:
            from gi.repository import Gio, GLib

            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            res = bus.call_sync(
                cls.DEST,
                cls.PATH,
                "org.freedesktop.DBus.Properties",
                "Get",
                GLib.Variant("(ss)", (cls.IFACE, "AvailableDeviceTypes")),
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            types = int(res.unpack()[0])
            return bool(types & 1)  # 1 = KEYBOARD
        except Exception:
            return False

    def _sender_prefix(self, bus: Any) -> str:
        return bus.get_unique_name().lstrip(":").replace(".", "_")

    def _call_portal_request(
        self,
        bus: Any,
        method: str,
        params: Any,
        timeout: float = 90.0,
    ) -> tuple[int, dict[str, Any]]:
        from gi.repository import Gio, GLib

        token = f"avanovis_{uuid.uuid4().hex[:12]}"
        req_path = f"/org/freedesktop/portal/desktop/request/{self._sender_prefix(bus)}/{token}"
        done = threading.Event()
        outcome: dict[str, Any] = {"code": 2, "results": {}}

        def _on_response(_conn, _sender, _obj, _iface, _sig, parameters):
            try:
                code, results = parameters.unpack()
                outcome["code"] = int(code)
                outcome["results"] = results if isinstance(results, dict) else {}
            finally:
                done.set()

        sub_id = bus.signal_subscribe(
            self.DEST,
            self.REQ_IFACE,
            "Response",
            req_path,
            None,
            Gio.DBusSignalFlags.NO_MATCH_RULE,
            _on_response,
        )
        # Re-inject handle_token inside options dict
        try:
            reply = bus.call_sync(
                self.DEST,
                self.PATH,
                self.IFACE,
                method,
                params(token),
                None,
                Gio.DBusCallFlags.NONE,
                10000,
                None,
            )
            returned_path = reply.unpack()[0]
            if returned_path != req_path:
                bus.signal_unsubscribe(sub_id)
                sub_id = bus.signal_subscribe(
                    self.DEST,
                    self.REQ_IFACE,
                    "Response",
                    returned_path,
                    None,
                    Gio.DBusSignalFlags.NO_MATCH_RULE,
                    _on_response,
                )
        except Exception:
            bus.signal_unsubscribe(sub_id)
            raise

        # Pump GLib context if called from main thread, else wait on Event
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + timeout
        is_main = threading.current_thread() is threading.main_thread()
        try:
            while not done.is_set() and time.monotonic() < deadline:
                if is_main:
                    ctx.iteration(False)
                    time.sleep(0.01)
                else:
                    done.wait(timeout=0.05)
        finally:
            bus.signal_unsubscribe(sub_id)

        if not done.is_set():
            raise TimeoutError("پاسخ مجوز Wayland RemoteDesktop دریافت نشد.")
        return int(outcome["code"]), outcome["results"]

    def authorize(self, restore_token: str = "") -> dict[str, Any]:
        """Request (or silently restore) persistent keyboard injection permission on Wayland."""
        from gi.repository import Gio, GLib

        with self._lock:
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                self._bus = bus

                def _create_params(tok: str) -> Any:
                    sess_tok = f"avanovis_s_{uuid.uuid4().hex[:10]}"
                    return GLib.Variant(
                        "(a{sv})",
                        (
                            {
                                "handle_token": GLib.Variant("s", tok),
                                "session_handle_token": GLib.Variant("s", sess_tok),
                            },
                        ),
                    )

                code, res = self._call_portal_request(bus, "CreateSession", _create_params, timeout=15.0)
                if code != 0 or not res.get("session_handle"):
                    return {"ok": False, "error": "ایجاد نشست RemoteDesktop ناموفق بود."}
                sess = str(res["session_handle"])

                def _select_params(tok: str) -> Any:
                    opts: dict[str, Any] = {
                        "handle_token": GLib.Variant("s", tok),
                        "types": GLib.Variant("u", 1),  # Keyboard only
                        "persist_mode": GLib.Variant("u", 2),  # Persist until revoked
                    }
                    if restore_token:
                        opts["restore_token"] = GLib.Variant("s", restore_token)
                    return GLib.Variant("(oa{sv})", (sess, opts))

                code2, _ = self._call_portal_request(bus, "SelectDevices", _select_params, timeout=15.0)
                if code2 != 0:
                    return {"ok": False, "error": "انتخاب دستگاه صفحه‌کلید در Portal ناموفق بود."}

                def _start_params(tok: str) -> Any:
                    return GLib.Variant(
                        "(osa{sv})",
                        (sess, "", {"handle_token": GLib.Variant("s", tok)}),
                    )

                code3, res3 = self._call_portal_request(bus, "Start", _start_params, timeout=90.0)
                if code3 != 0:
                    return {"ok": False, "error": "کاربر مجوز جای‌گذاری خودکار Wayland را لغو یا رد کرد."}

                self._session_handle = sess
                new_token = str(res3.get("restore_token") or "")
                if new_token and self._on_token:
                    self._on_token(new_token)
                return {"ok": True, "restore_token": new_token}
            except Exception as exc:
                return {"ok": False, "error": f"خطا در Portal Wayland: {exc}"}

    def send_paste(self, shift: bool = False) -> bool:
        """Emit layout-independent Ctrl+V (or Ctrl+Shift+V) via evdev keycodes."""
        from gi.repository import Gio, GLib

        with self._lock:
            if not self._session_handle or self._bus is None:
                return False
            sess = self._session_handle
            bus = self._bus

        def _key(code: int, state: int) -> None:
            bus.call_sync(
                self.DEST,
                self.PATH,
                self.IFACE,
                "NotifyKeyboardKeycode",
                GLib.Variant("(oa{sv}iu)", (sess, {}, code, state)),
                None,
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )

        try:
            _key(EVDEV_LEFTCTRL, 1)
            if shift:
                _key(EVDEV_LEFTSHIFT, 1)
            time.sleep(0.015)
            _key(EVDEV_V, 1)
            time.sleep(0.02)
            _key(EVDEV_V, 0)
            if shift:
                _key(EVDEV_LEFTSHIFT, 0)
            _key(EVDEV_LEFTCTRL, 0)
            return True
        except Exception:
            with self._lock:
                self._session_handle = ""
            return False

    def close(self) -> None:
        with self._lock:
            sess = self._session_handle
            bus = self._bus
            self._session_handle = ""
        if sess and bus:
            try:
                from gi.repository import Gio

                bus.call_sync(
                    self.DEST,
                    sess,
                    "org.freedesktop.portal.Session",
                    "Close",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    1000,
                    None,
                )
            except Exception:
                pass


class PasteController:
    """Multi-backend Unicode-safe paste into active window (Portal / ydotool / wtype / xdotool)."""

    def __init__(self, on_portal_token: Callable[[str], None] | None = None) -> None:
        self.portal = PortalRemoteDesktopPaste(on_token=on_portal_token)

    def _trigger_ydotool(self, shift: bool) -> bool:
        if not _is_ydotool_usable():
            return False
        ver = _detect_ydotool_version()
        if ver == "v1":
            seq = (
                [
                    f"{EVDEV_LEFTCTRL}:1",
                    f"{EVDEV_LEFTSHIFT}:1",
                    f"{EVDEV_V}:1",
                    f"{EVDEV_V}:0",
                    f"{EVDEV_LEFTSHIFT}:0",
                    f"{EVDEV_LEFTCTRL}:0",
                ]
                if shift
                else [
                    f"{EVDEV_LEFTCTRL}:1",
                    f"{EVDEV_V}:1",
                    f"{EVDEV_V}:0",
                    f"{EVDEV_LEFTCTRL}:0",
                ]
            )
        else:
            seq = ["ctrl+shift+v"] if shift else ["ctrl+v"]
        try:
            res = subprocess.run(
                ["ydotool", "key", *seq],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _trigger_wtype(self, shift: bool) -> bool:
        if not shutil.which("wtype") or is_gnome_desktop():
            return False
        cmd = ["wtype", "-M", "ctrl"]
        if shift:
            cmd.extend(["-M", "shift"])
        cmd.extend(["-k", "v"])
        if shift:
            cmd.extend(["-m", "shift"])
        cmd.extend(["-m", "ctrl"])
        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _trigger_xdotool(self, shift: bool) -> bool:
        if not shutil.which("xdotool"):
            return False
        combo = "ctrl+shift+v" if shift else "ctrl+v"
        try:
            res = subprocess.run(
                ["xdotool", "key", "--clearmodifiers", combo],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def paste_text(
        self,
        text: str,
        *,
        copy_to_clipboard_enabled: bool = True,
        auto_paste: bool = True,
        paste_mode: str = "ctrl_v",
        restore_clipboard: bool = False,
        restore_token: str = "",
    ) -> dict[str, Any]:
        """Copy text to clipboard and optionally synthesize Ctrl+V / Ctrl+Shift+V into focused window."""
        if not text:
            return {"copied": False, "pasted": False, "backend": "none"}

        prev_clip = read_clipboard() if (auto_paste and restore_clipboard) else None
        copied = False
        if copy_to_clipboard_enabled or auto_paste:
            copied = copy_to_clipboard(text)

        if not auto_paste or not copied:
            return {"copied": copied, "pasted": False, "backend": "clipboard" if copied else "none"}

        # Brief settle so target window owns focus cleanly after overlay hides
        time.sleep(0.14)
        shift = paste_mode == "ctrl_shift_v"
        session = detect_session_type()
        pasted = False
        backend = "clipboard"

        if session == "x11":
            if self._trigger_xdotool(shift):
                pasted, backend = True, "xdotool"
        else:
            # 1. Rootless native GNOME/KDE Wayland RemoteDesktop Portal
            if not self.portal.is_ready and restore_token:
                # Try silent restore only when a persisted token already exists
                self.portal.authorize(restore_token)
            if self.portal.is_ready and self.portal.send_paste(shift=shift):
                pasted, backend = True, "portal"
            # 2. ydotool (uinput — works across all Wayland compositors)
            elif self._trigger_ydotool(shift):
                pasted, backend = True, "ydotool"
            # 3. wtype (wlroots compositors: Sway/Hyprland/COSMIC)
            elif self._trigger_wtype(shift):
                pasted, backend = True, "wtype"
            # 4. xdotool fallback (works when focused window is XWayland)
            elif self._trigger_xdotool(shift):
                pasted, backend = True, "xdotool"

        if pasted and restore_clipboard and prev_clip is not None:
            def _restore() -> None:
                time.sleep(0.45)
                copy_to_clipboard(prev_clip)

            threading.Thread(target=_restore, daemon=True).start()

        return {"copied": copied, "pasted": pasted, "backend": backend}

    def diagnostics(self) -> dict[str, Any]:
        session = detect_session_type()
        portal_avail = PortalRemoteDesktopPaste.is_available() if session == "wayland" else False
        ydotool_installed = bool(shutil.which("ydotool"))
        ydotool_usable = _is_ydotool_usable()
        wtype_ok = bool(shutil.which("wtype")) and not is_gnome_desktop()
        xdotool_ok = bool(shutil.which("xdotool"))
        shortcut_status = get_gnome_shortcut_status()

        if session == "x11" and xdotool_ok:
            active_backend = "xdotool"
        elif self.portal.is_ready:
            active_backend = "portal"
        elif ydotool_usable:
            active_backend = "ydotool"
        elif wtype_ok:
            active_backend = "wtype"
        elif session == "wayland" and portal_avail:
            active_backend = "portal_needs_auth"
        elif xdotool_ok:
            active_backend = "xdotool_xwayland_only"
        else:
            active_backend = "clipboard_only"

        return {
            "session_type": session,
            "desktop": detect_desktop(),
            "pw_record": bool(shutil.which("pw-record")),
            "arecord": bool(shutil.which("arecord")),
            "wl_copy": bool(shutil.which("wl-copy")),
            "xclip": bool(shutil.which("xclip")),
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "portal_available": portal_avail,
            "portal_authorized": self.portal.is_ready,
            "ydotool_installed": ydotool_installed,
            "ydotool_usable": ydotool_usable,
            "wtype": bool(shutil.which("wtype")),
            "xdotool": xdotool_ok,
            "gnome_shortcut": shortcut_status,
            "cli_command": f"{get_avanovis_command()} --toggle-record",
            "autostart_enabled": get_autostart_path().exists(),
            "active_paste_backend": active_backend,
        }

    def close(self) -> None:
        self.portal.close()
