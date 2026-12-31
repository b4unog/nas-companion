#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_PATH="$PROJECT_DIR/dist/NASMonitor"
ICON_PATH="$PROJECT_DIR/assets/icons/app_icon.svg"

if [ ! -x "$BIN_PATH" ]; then
    echo "Erro: executável não encontrado em $BIN_PATH" >&2
    echo "Execute primeiro: bash $PROJECT_DIR/scripts/build_linux.sh" >&2
    exit 1
fi

APP_DIR="$HOME/.local/share/applications"
mkdir -p "$APP_DIR"

DESKTOP_FILE="$APP_DIR/nas-monitor.desktop"
cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=NAS Monitor
Comment=Painel universal de monitoramento, diagnóstico SMART e Wake-on-LAN para servidores NAS via SSH
Exec="$BIN_PATH"
Icon=$ICON_PATH
Terminal=false
Categories=System;Network;Monitor;
StartupNotify=true
EOF

chmod +x "$DESKTOP_FILE"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
echo "==> Atalho instalado no menu de aplicativos: $DESKTOP_FILE"

DESKTOP_DIR=""
if command -v xdg-user-dir >/dev/null 2>&1; then
    DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [ -z "$DESKTOP_DIR" ] || [ ! -d "$DESKTOP_DIR" ]; then
    for cand in "$HOME/Desktop" "$HOME/Área de Trabalho" "$HOME/Área de trabalho"; do
        if [ -d "$cand" ]; then
            DESKTOP_DIR="$cand"
            break
        fi
    done
fi

if [ -n "$DESKTOP_DIR" ] && [ -d "$DESKTOP_DIR" ]; then
    cp "$DESKTOP_FILE" "$DESKTOP_DIR/NASMonitor.desktop"
    chmod +x "$DESKTOP_DIR/NASMonitor.desktop"
    echo "==> Atalho criado também na Área de Trabalho: $DESKTOP_DIR/NASMonitor.desktop"
fi
