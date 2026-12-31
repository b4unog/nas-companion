#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

PYINSTALLER="${PYINSTALLER:-}"
if [ -z "$PYINSTALLER" ]; then
    if [ -x "$PROJECT_DIR/.venv/bin/pyinstaller" ]; then
        PYINSTALLER="$PROJECT_DIR/.venv/bin/pyinstaller"
    elif command -v pyinstaller >/dev/null 2>&1; then
        PYINSTALLER="$(command -v pyinstaller)"
    else
        echo "Erro: PyInstaller não encontrado. Instale com: pip install pyinstaller" >&2
        exit 1
    fi
fi

echo "==> Gerando executável Linux (dist/NASCompanion)..."
"$PYINSTALLER" --clean --noconfirm "$PROJECT_DIR/NASCompanion.spec"

chmod +x "$PROJECT_DIR/dist/NASCompanion"
echo "==> Concluído! Executável gerado em: $PROJECT_DIR/dist/NASCompanion"
echo "    Para executar: $PROJECT_DIR/dist/NASCompanion"
echo "    Para criar atalho no menu/desktop: bash $PROJECT_DIR/scripts/install_desktop_linux.sh"
