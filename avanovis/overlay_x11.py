"""Dedicated XWayland (GDK_BACKEND=x11) subprocess hosting the always-on-top floating pill overlay."""

from __future__ import annotations

import json
import os
import sys
import threading

os.environ["GDK_BACKEND"] = "x11"

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .overlay import FloatingPillOverlay  # noqa: E402


def _emit(event: str, **extra) -> None:
    msg = {"event": event, **extra}
    try:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except OSError:
        pass


def main() -> int:
    overlay = FloatingPillOverlay(
        on_start=lambda: _emit("start"),
        on_stop=lambda: _emit("stop"),
        on_cancel=lambda: _emit("cancel"),
        on_close=lambda: _emit("close"),
        on_toggle_pin=lambda pinned: _emit("pin", pinned=bool(pinned)),
        on_moved=lambda x, y: _emit("moved", x=int(x), y=int(y)),
        pinned=True,
    )

    def _handle_cmd(cmd: dict) -> bool:
        action = cmd.get("cmd")
        if action == "init":
            overlay.set_pinned(bool(cmd.get("pinned", True)))
            x, y = int(cmd.get("x", -1)), int(cmd.get("y", -1))
            if x >= 0 and y >= 0:
                overlay.set_position(x, y)
        elif action == "show":
            if "pinned" in cmd:
                overlay.set_pinned(bool(cmd["pinned"]))
            overlay.show_state(
                str(cmd.get("state") or "idle"),
                str(cmd.get("caption") or ""),
                int(cmd.get("auto_hide_ms") or 0),
            )
        elif action == "level":
            overlay.update_level(float(cmd.get("level") or 0.0))
        elif action == "caption":
            overlay.update_caption(str(cmd.get("caption") or ""))
        elif action == "pin":
            overlay.set_pinned(bool(cmd.get("pinned", True)))
        elif action == "move":
            overlay.set_position(int(cmd.get("x", -1)), int(cmd.get("y", -1)))
        elif action == "hide":
            overlay.hide()
        elif action == "quit":
            overlay.close()
            Gtk.main_quit()
        return False

    def _stdin_loop() -> None:
        try:
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    cmd = json.loads(line)
                except json.JSONDecodeError:
                    continue
                GLib.idle_add(_handle_cmd, cmd)
        except OSError:
            pass
        # Parent exited or closed pipe -> clean self-exit (no orphan subprocess)
        GLib.idle_add(lambda: (overlay.close(), Gtk.main_quit(), False)[-1])

    t = threading.Thread(target=_stdin_loop, name="avanovis-pill-ipc", daemon=True)
    t.start()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
