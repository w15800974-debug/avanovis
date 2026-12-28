# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [
    ("../avanovis/ui_assets", "avanovis/ui_assets"),
    ("../packaging/avanovis.ico", "packaging"),
    ("../LICENSE", "."),
]
binaries = []
hiddenimports = [
    "avanovis.app_win",
    "avanovis.platform_win",
    "avanovis.tray_win",
    "avanovis.overlay_win",
    "avanovis.bridge",
    "avanovis.audio",
    "avanovis.config",
    "avanovis.ws_client",
    "avanovis.gemini_live",
    "avanovis.gemini_transcribe",
    "avanovis.cleanup",
]

for pkg in ("webview", "pystray", "sounddevice"):
    p_datas, p_bins, p_hidden = collect_all(pkg)
    datas += p_datas
    binaries += p_bins
    hiddenimports += p_hidden

a = Analysis(
    ["avanovis_win.py"],
    pathex=[".."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["gi", "cairo", "dbus", "tkinter", "avanovis.app", "avanovis.tray", "avanovis.overlay", "avanovis.overlay_x11", "avanovis.wayland"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Avanovis",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon="avanovis.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Avanovis",
)
