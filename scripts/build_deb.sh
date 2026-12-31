#!/usr/bin/env bash
# ==============================================================================
# build_deb.sh — Build an installable Debian/Ubuntu .deb package for NAS Monitor
#
# Usage:
#   ./scripts/build_deb.sh
#
# Expects dist/NASMonitor to already be built by PyInstaller (NASMonitor.spec).
# Output: dist/nas-monitor_<version>_<arch>.deb
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

BIN_PATH="$ROOT_DIR/dist/NASMonitor"
if [[ ! -x "$BIN_PATH" ]]; then
  echo "Erro: executável não encontrado em $BIN_PATH. Compile antes com PyInstaller." >&2
  exit 1
fi

if ! command -v dpkg-deb >/dev/null 2>&1; then
  echo "Erro: 'dpkg-deb' não encontrado neste sistema." >&2
  exit 1
fi

RAW_VERSION="$(python3 -c 'import re, pathlib; m=re.search(r"^APP_VERSION\s*=\s*[\x27\"]([^\x27\"]+)", pathlib.Path("paths.py").read_text(encoding="utf-8"), re.M); print(m.group(1) if m else "4.1.0-beta.3")')"
# Debian version syntax uses ~ for pre-releases so 4.1.0~beta.3 < 4.1.0
DEB_VERSION="${RAW_VERSION//-/\~}"
ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p \
  "$STAGE/DEBIAN" \
  "$STAGE/usr/bin" \
  "$STAGE/usr/share/applications" \
  "$STAGE/usr/share/icons/hicolor/scalable/apps"

install -m 0755 "$BIN_PATH" "$STAGE/usr/bin/nas-monitor"
install -m 0644 "$ROOT_DIR/assets/icons/app_icon.svg" \
  "$STAGE/usr/share/icons/hicolor/scalable/apps/nas-monitor.svg"

cat > "$STAGE/usr/share/applications/nas-monitor.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=NAS Monitor
GenericName=Universal NAS & Server Monitor
Comment=Agentless SSH monitor for NAS servers (SMART, RAID, ZFS/Btrfs, Docker, WoL, Alerts)
Exec=/usr/bin/nas-monitor
Icon=nas-monitor
Terminal=false
Categories=System;Monitor;Network;Utility;
StartupWMClass=NASMonitor
DESKTOP

INSTALLED_KB="$(du -sk "$STAGE/usr" | awk '{print $1}')"

cat > "$STAGE/DEBIAN/control" <<CONTROL
Package: nas-monitor
Version: ${DEB_VERSION}
Section: admin
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_KB}
Depends: libegl1, libgl1, libxkbcommon0, libdbus-1-3, fontconfig
Maintainer: NAS Monitor Contributors <noreply@localhost>
Description: Universal agentless desktop monitor for NAS & Linux servers
 Monitor CPU, RAM, network, power consumption, SMART disk health with silent
 failure prediction, RAID, ZFS/Btrfs pools, systemd services, Docker
 containers, Wake-on-LAN, SMB shares, SQLite history, and PDF reports over SSH.
CONTROL

OUT_DEB="$ROOT_DIR/dist/nas-monitor_${RAW_VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$STAGE" "$OUT_DEB"
echo "Pacote .deb gerado com sucesso: $OUT_DEB"
