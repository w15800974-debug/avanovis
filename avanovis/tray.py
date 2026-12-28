"""Zero-dependency Gio.DBus StatusNotifierItem + com.canonical.dbusmenu System Tray."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from gi.repository import Gio, GLib

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

SNI_INTROSPECTION_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <method name="Activate">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="ContextMenu">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="Scroll">
      <arg type="i" name="delta" direction="in"/>
      <arg type="s" name="orientation" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg type="s" name="status"/>
    </signal>
  </interface>
</node>
"""

DBUSMENU_INTROSPECTION_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
  </interface>
</node>
"""

STATE_ICONS = {
    "idle": "avanovis-tray-idle",
    "connecting": "avanovis-tray-busy",
    "recording": "avanovis-tray-rec",
    "cleaning": "avanovis-tray-busy",
}

STATE_TOOLTIPS = {
    "idle": "آوانویس — آماده ضبط",
    "connecting": "آوانویس — در حال اتصال به Gemini...",
    "recording": "آوانویس — در حال ضبط صدا...",
    "cleaning": "آوانویس — در حال تمیزکاری متن...",
}


def find_icon_theme_dir() -> str:
    candidates = [
        Path("/usr/share/avanovis/icons"),
        Path(__file__).resolve().parent.parent / "packaging",
    ]
    for path in candidates:
        if (path / "avanovis-tray-idle.svg").exists():
            return str(path)
    return str(candidates[1])


class SystemTray:
    """Publishes a StatusNotifierItem tray icon compatible with GNOME AppIndicator, KDE, XFCE, and Waybar."""

    def __init__(
        self,
        *,
        on_toggle_record: Callable[[], None],
        on_cancel_record: Callable[[], None],
        on_toggle_pill: Callable[[], None] | None = None,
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

        self._bus: Gio.DBusConnection | None = None
        self._sni_reg_id = 0
        self._menu_reg_id = 0
        self._watcher_sub_id = 0
        self._state = "idle"
        self._shortcut_label = ""
        self._has_last = False
        self._revision = 1
        self._icon_dir = find_icon_theme_dir()
        self._sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_INTROSPECTION_XML)
        self._menu_info = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_INTROSPECTION_XML)

    def start(self) -> bool:
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._bus = bus
            self._sni_reg_id = bus.register_object(
                SNI_PATH,
                self._sni_info.interfaces[0],
                self._handle_sni_call,
                self._handle_sni_get_prop,
                None,
            )
            self._menu_reg_id = bus.register_object(
                MENU_PATH,
                self._menu_info.interfaces[0],
                self._handle_menu_call,
                self._handle_menu_get_prop,
                None,
            )
            self._watcher_sub_id = bus.signal_subscribe(
                "org.freedesktop.DBus",
                "org.freedesktop.DBus",
                "NameOwnerChanged",
                "/org/freedesktop/DBus",
                "org.kde.StatusNotifierWatcher",
                Gio.DBusSignalFlags.NONE,
                self._on_watcher_changed,
            )
            self._register_with_watcher()
            return True
        except Exception:
            return False

    def _on_watcher_changed(self, _conn, _sender, _path, _iface, _sig, params) -> None:
        try:
            _name, _old_owner, new_owner = params.unpack()
            if new_owner:
                self._register_with_watcher()
        except Exception:
            pass

    def _register_with_watcher(self) -> None:
        if not self._bus:
            return
        unique = self._bus.get_unique_name()
        if not unique:
            return
        try:
            self._bus.call(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (unique,)),
                None,
                Gio.DBusCallFlags.NONE,
                2000,
                None,
                None,
                None,
            )
        except Exception:
            pass

    def update_state(self, state: str, shortcut_label: str = "", has_last: bool | None = None) -> None:
        self._state = state if state in STATE_ICONS else "idle"
        if shortcut_label:
            self._shortcut_label = shortcut_label
        if has_last is not None:
            self._has_last = has_last
        self._revision += 1
        if not self._bus:
            return
        try:
            self._bus.emit_signal(None, SNI_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)
            self._bus.emit_signal(None, SNI_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
            self._bus.emit_signal(
                None,
                MENU_PATH,
                "com.canonical.dbusmenu",
                "LayoutUpdated",
                GLib.Variant("(ui)", (self._revision, 0)),
            )
        except Exception:
            pass

    def _menu_items(self) -> list[tuple[int, dict[str, GLib.Variant]]]:
        rec_active = self._state in ("recording", "connecting")
        hint = f"  ({self._shortcut_label})" if self._shortcut_label else ""
        rec_label = "توقف ضبط و درج متن" if rec_active else f"شروع ضبط سریع{hint}"
        items: list[tuple[int, dict[str, GLib.Variant]]] = [
            (1, {"label": GLib.Variant("s", rec_label), "enabled": GLib.Variant("b", self._state != "cleaning")}),
        ]
        if rec_active:
            items.append((2, {"label": GLib.Variant("s", "لغو ضبط جاری"), "enabled": GLib.Variant("b", True)}))
        items.extend(
            [
                (10, {"type": GLib.Variant("s", "separator")}),
                (8, {"label": GLib.Variant("s", "نمایش / مخفی نوار شناور"), "enabled": GLib.Variant("b", True)}),
                (3, {"label": GLib.Variant("s", "باز کردن آوانویس"), "enabled": GLib.Variant("b", True)}),
                (4, {"label": GLib.Variant("s", "تبدیل فایل صوتی"), "enabled": GLib.Variant("b", True)}),
                (5, {"label": GLib.Variant("s", "کپی آخرین متن"), "enabled": GLib.Variant("b", self._has_last)}),
                (11, {"type": GLib.Variant("s", "separator")}),
                (6, {"label": GLib.Variant("s", "تنظیمات"), "enabled": GLib.Variant("b", True)}),
                (7, {"label": GLib.Variant("s", "خروج"), "enabled": GLib.Variant("b", True)}),
            ]
        )
        return items

    def _build_layout_tuple(self) -> tuple[int, dict[str, GLib.Variant], list[GLib.Variant]]:
        children = [
            GLib.Variant("(ia{sv}av)", (item_id, props, []))
            for item_id, props in self._menu_items()
        ]
        return (0, {"children-display": GLib.Variant("s", "submenu")}, children)

    def _handle_sni_get_prop(self, _conn, _sender, _path, _iface, prop_name: str):
        icon = STATE_ICONS.get(self._state, "avanovis-tray-idle")
        tip = STATE_TOOLTIPS.get(self._state, "آوانویس")
        mapping = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "avanovis"),
            "Title": GLib.Variant("s", "آوانویس"),
            "Status": GLib.Variant("s", "Active"),
            "IconName": GLib.Variant("s", icon),
            "IconThemePath": GLib.Variant("s", self._icon_dir),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU_PATH),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", (icon, [], "آوانویس", tip)),
        }
        return mapping.get(prop_name)

    def _handle_sni_call(self, _conn, _sender, _path, _iface, method_name: str, _params, invocation):
        if method_name == "Activate":
            GLib.idle_add(self._on_show_window)
        elif method_name == "SecondaryActivate":
            GLib.idle_add(self._on_toggle_record)
        invocation.return_value(None)

    def _handle_menu_get_prop(self, _conn, _sender, _path, _iface, prop_name: str):
        if prop_name == "Version":
            return GLib.Variant("u", 3)
        if prop_name == "TextDirection":
            return GLib.Variant("s", "rtl")
        if prop_name == "Status":
            return GLib.Variant("s", "normal")
        return None

    def _handle_menu_call(self, _conn, _sender, _path, _iface, method_name: str, params, invocation):
        if method_name == "GetLayout":
            reply = GLib.Variant("(u(ia{sv}av))", (self._revision, self._build_layout_tuple()))
            invocation.return_value(reply)
            return
        if method_name == "GetGroupProperties":
            ids, _prop_names = params.unpack()
            lookup = dict(self._menu_items())
            out = []
            for item_id in ids or list(lookup.keys()):
                if item_id in lookup:
                    out.append((item_id, lookup[item_id]))
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (out,)))
            return
        if method_name == "GetProperty":
            item_id, name = params.unpack()
            lookup = dict(self._menu_items())
            val = lookup.get(item_id, {}).get(name) or GLib.Variant("s", "")
            invocation.return_value(GLib.Variant("(v)", (val,)))
            return
        if method_name == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
            return
        if method_name == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self._dispatch_menu_id(int(item_id))
            invocation.return_value(None)
            return
        invocation.return_value(None)

    def _dispatch_menu_id(self, item_id: int) -> None:
        if item_id == 1:
            GLib.idle_add(self._on_toggle_record)
        elif item_id == 2:
            GLib.idle_add(self._on_cancel_record)
        elif item_id == 8 and self._on_toggle_pill:
            GLib.idle_add(self._on_toggle_pill)
        elif item_id == 3:
            GLib.idle_add(self._on_show_window)
        elif item_id == 4:
            GLib.idle_add(self._on_open_tab, "file")
        elif item_id == 5:
            GLib.idle_add(self._on_copy_last)
        elif item_id == 6:
            GLib.idle_add(self._on_open_tab, "settings")
        elif item_id == 7:
            GLib.idle_add(self._on_quit)

    def stop(self) -> None:
        if not self._bus:
            return
        if self._watcher_sub_id:
            self._bus.signal_unsubscribe(self._watcher_sub_id)
            self._watcher_sub_id = 0
        if self._sni_reg_id:
            self._bus.unregister_object(self._sni_reg_id)
            self._sni_reg_id = 0
        if self._menu_reg_id:
            self._bus.unregister_object(self._menu_reg_id)
            self._menu_reg_id = 0
