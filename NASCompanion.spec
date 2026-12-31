# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller specification for NAS Companion (cross-platform: Linux ELF, Windows .exe, macOS .app).

Build on Linux / Windows / macOS:
    pyinstaller --clean --noconfirm NASCompanion.spec
"""

import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

_paths_src = Path("paths.py").read_text(encoding="utf-8")
_ver_match = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', _paths_src, re.MULTILINE)
APP_VERSION = _ver_match.group(1) if _ver_match else "4.1.0-beta.1"

# Include only the font families actually used by NAS Monitor (FontAwesome 5 + Phosphor)
_all_qta_datas = collect_data_files("qtawesome")
qtawesome_datas = [
    (src, dst)
    for (src, dst) in _all_qta_datas
    if any(tok in src.lower() for tok in ("fontawesome5", "phosphor", "charmap"))
    or not src.lower().endswith((".ttf", ".otf", ".woff", ".woff2"))
]

datas = [
    ("ui", "ui"),
    ("assets", "assets"),
    *qtawesome_datas,
]

hiddenimports = [
    "PySide6.QtNetwork",
    "PySide6.QtSvg",
    "qtawesome",
    "paramiko",
    "cryptography",
    *collect_submodules("cryptography"),
]

# Exclude unused Qt/scientific modules to keep the executable lean and fast
excludes = [
    "PySide6.QtPrintSupport",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQml",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "tkinter",
    "matplotlib",
    "numpy",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="NASCompanion",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if sys.platform == "darwin":
    app = BUNDLE(
        exe,
        name="NASCompanion.app",
        bundle_identifier="com.nascompanion.app",
        info_plist={
            "CFBundleShortVersionString": APP_VERSION,
            "NSHighResolutionCapable": True,
        },
    )
