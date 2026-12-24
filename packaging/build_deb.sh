#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-$(python3 -c "import sys; sys.path.insert(0, '$ROOT_DIR'); from avanovis import APP_VERSION; print(APP_VERSION)")}"
VERSION="${VERSION#v}"
PKG_NAME="avanovis"
OUT_DIR="${2:-$ROOT_DIR/dist}"
STAGE_DIR="$(mktemp -d)"

cleanup() {
  rm -rf "$STAGE_DIR"
}
trap cleanup EXIT

echo "Building ${PKG_NAME}_${VERSION}_all.deb ..."

mkdir -p \
  "$STAGE_DIR/DEBIAN" \
  "$STAGE_DIR/usr/bin" \
  "$STAGE_DIR/usr/lib/avanovis/avanovis" \
  "$STAGE_DIR/usr/share/avanovis/ui" \
  "$STAGE_DIR/usr/share/avanovis/icons" \
  "$STAGE_DIR/usr/share/applications" \
  "$STAGE_DIR/usr/share/icons/hicolor/scalable/apps" \
  "$STAGE_DIR/usr/share/doc/avanovis"

# Python backend
cp "$ROOT_DIR"/avanovis/*.py "$STAGE_DIR/usr/lib/avanovis/avanovis/"

# Bundled UI assets (HTML/CSS/JS + offline Vazirmatn TTF fonts + SVG emblem)
cp -r "$ROOT_DIR"/avanovis/ui_assets/* "$STAGE_DIR/usr/share/avanovis/ui/"

# Launcher binary
cp "$ROOT_DIR/bin/avanovis" "$STAGE_DIR/usr/bin/avanovis"
chmod 0755 "$STAGE_DIR/usr/bin/avanovis"

# Desktop entry & icons
cp "$ROOT_DIR/packaging/avanovis.desktop" "$STAGE_DIR/usr/share/applications/avanovis.desktop"
cp "$ROOT_DIR/packaging/avanovis.svg" "$STAGE_DIR/usr/share/icons/hicolor/scalable/apps/avanovis.svg"
cp "$ROOT_DIR/packaging/avanovis.svg" "$STAGE_DIR/usr/share/avanovis/icons/avanovis.svg"
cp "$ROOT_DIR/packaging/avanovis-tray-idle.svg" "$STAGE_DIR/usr/share/avanovis/icons/avanovis-tray-idle.svg"
cp "$ROOT_DIR/packaging/avanovis-tray-rec.svg" "$STAGE_DIR/usr/share/avanovis/icons/avanovis-tray-rec.svg"
cp "$ROOT_DIR/packaging/avanovis-tray-busy.svg" "$STAGE_DIR/usr/share/avanovis/icons/avanovis-tray-busy.svg"

# Documentation & License
cp "$ROOT_DIR/LICENSE" "$STAGE_DIR/usr/share/doc/avanovis/copyright"
cp "$ROOT_DIR/README.md" "$STAGE_DIR/usr/share/doc/avanovis/README.md"

INSTALLED_SIZE="$(du -sk "$STAGE_DIR/usr" | awk '{print $1}')"

cat > "$STAGE_DIR/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Installed-Size: ${INSTALLED_SIZE}
Maintainer: Ali Hajjian <https://github.com/w15800974-debug>
Homepage: https://github.com/w15800974-debug/avanovis
Depends: python3 (>= 3.10), python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, gir1.2-pango-1.0, wl-clipboard, pipewire-bin | alsa-utils
Recommends: gir1.2-notify-0.7, fonts-vazirmatn, xclip, xdotool, ydotool
Description: Avanovis - Fast Persian/English speech-to-text desktop app for Ubuntu Wayland
 Avanovis (آوانویس) is a lightweight, modern, 100% Persian RTL desktop
 speech-to-text application built for Ubuntu Wayland.
 .
 Features include real-time dictation with gemini-transcribe-live-1,
 audio file transcription with gemini-transcribe-1, mixed Persian/English
 code-switching, system-wide global shortcuts with floating overlay and
 StatusNotifier system tray, Wayland auto-paste, and an independent text
 cleanup engine supporting Gemini and any OpenAI-compatible API
 (9Router, OpenRouter, Ollama, LM Studio, OpenAI, etc.).
EOF

cat > "$STAGE_DIR/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 0755 "$STAGE_DIR/DEBIAN/postinst"

cat > "$STAGE_DIR/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 0755 "$STAGE_DIR/DEBIAN/postrm"

# Normalize file permissions (including root staging dir created 0700 by mktemp)
chmod 0755 "$STAGE_DIR"
find "$STAGE_DIR/usr" -type d -exec chmod 0755 {} +
find "$STAGE_DIR/usr/lib" "$STAGE_DIR/usr/share" -type f -exec chmod 0644 {} +

mkdir -p "$OUT_DIR"
OUT_FILE="$OUT_DIR/${PKG_NAME}_${VERSION}_all.deb"
dpkg-deb --root-owner-group --build "$STAGE_DIR" "$OUT_FILE"

echo "Built: $OUT_FILE"
ls -lh "$OUT_FILE"
dpkg-deb --info "$OUT_FILE"
