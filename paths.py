"""
paths.py
========

Centralized path and version resolution for NAS Monitor.

Supports both source execution (``python main.py``) and frozen standalone
executables built with PyInstaller (Linux ELF binary and Windows ``.exe``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "NAS Monitor"
# Versioning convention: while in testing, bump only the `-beta.N` suffix
# (e.g. 4.1.0-beta.1 -> 4.1.0-beta.2) and drop `-beta.N` only for stable releases.
APP_VERSION = "4.1.0-beta.5"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen bundle."""
    return bool(getattr(sys, "frozen", False))


def get_resource_dir() -> Path:
    """Return the directory containing read-only bundled assets (ui/, assets/)."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


def get_data_dir() -> Path:
    """Return the writable directory for config.json, .secret.key, and logs/.

    Resolution priority:
    1. Explicit ``NASMONITOR_DATA_DIR`` environment variable (if set).
    2. From source: project root directory (preserves existing local workflows).
    3. From frozen executable:
       - Portable mode if ``config.json`` or ``.portable`` exists next to the
         executable AND the directory is writable.
       - Otherwise OS-native user config directory:
         * Windows: ``%APPDATA%\\NASMonitor``
         * macOS: ``~/Library/Application Support/NASMonitor``
         * Linux/BSD: ``$XDG_CONFIG_HOME/NASMonitor`` or ``~/.config/NASMonitor``
    """
    env_dir = os.environ.get("NASMONITOR_DATA_DIR", "").strip()
    if env_dir:
        data_dir = Path(env_dir).expanduser()
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir

    if not is_frozen():
        return Path(__file__).resolve().parent

    exe_dir = Path(sys.executable).resolve().parent
    if ((exe_dir / "config.json").exists() or (exe_dir / ".portable").exists()) and os.access(exe_dir, os.W_OK):
        return exe_dir

    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", str(Path.home())))
        data_dir = base / "NASMonitor"
    elif sys.platform == "darwin":
        data_dir = Path.home() / "Library" / "Application Support" / "NASMonitor"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else (Path.home() / ".config")
        data_dir = base / "NASMonitor"

    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_log_dir() -> Path:
    """Return the directory where application logs are stored."""
    log_dir = get_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def get_known_hosts_path() -> Path:
    """Return path to the app-managed SSH known_hosts file (TOFU host key verification)."""
    return get_data_dir() / "known_hosts"


def get_metrics_db_path() -> Path:
    """Return path to the local SQLite database for historical metrics & SMART trends."""
    return get_data_dir() / "metrics.db"
