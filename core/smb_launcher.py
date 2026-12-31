"""
core/smb_launcher.py
====================

Cross-platform SMB share parser and native file-manager launcher (Linux,
Windows, macOS) using argument-vector subprocess invocation (zero shell
injection).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import urllib.parse
from typing import List, Tuple

_SAFE_HOST_RE = re.compile(r"^[a-zA-Z0-9._:\[\]-]{1,255}$")
_IGNORED_SHARES = {"global", "printers", "print$", "homes", "ipc$"}


def parse_smb_shares(raw: str) -> List[str]:
    """Extract user-facing Samba share names from ``smb.conf`` or ``testparm -s`` output."""
    shares: List[str] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        s = line.strip()
        if not s or s.startswith(("#", ";")):
            continue
        m = re.match(r"^\[([^\]]+)\]$", s)
        if not m:
            continue
        name = m.group(1).strip()
        if not name or name.lower() in _IGNORED_SHARES:
            continue
        if name not in seen:
            seen.add(name)
            shares.append(name)
    return shares


def build_smb_url(host: str, share: str = "", *, platform: str | None = None) -> str:
    """Build a safe native SMB target URL/UNC path for ``host`` and optional ``share``."""
    clean_host = (host or "").strip()
    if not clean_host or not _SAFE_HOST_RE.match(clean_host):
        return ""
    clean_share = (share or "").strip().strip("/\\")
    plat = (platform or sys.platform).lower()

    if plat.startswith("win"):
        if clean_share:
            safe_share = clean_share.replace("/", "\\")
            return f"\\\\{clean_host}\\{safe_share}"
        return f"\\\\{clean_host}"

    if clean_share:
        encoded = urllib.parse.quote(clean_share, safe="/-_. ")
        return f"smb://{clean_host}/{encoded}"
    return f"smb://{clean_host}/"


def open_smb_share(host: str, share: str = "") -> Tuple[bool, str]:
    """Open the NAS SMB root or specific share in the OS native file manager."""
    target = build_smb_url(host, share)
    if not target:
        return False, "Host inválido para abrir compartilhamento SMB."

    try:
        if sys.platform.startswith("win"):
            subprocess.Popen(["explorer.exe", target])
            return True, f"Abrindo {target} no Explorador de Arquivos..."

        if sys.platform == "darwin":
            subprocess.Popen(["open", target])
            return True, f"Abrindo {target} no Finder..."

        # Linux: prefer gio open (supports GVFS smb:// reliably), then xdg-open
        for opener in ("gio", "xdg-open", "kioclient5", "kioclient"):
            bin_path = shutil.which(opener)
            if not bin_path:
                continue
            cmd = [bin_path, "open", target] if opener == "gio" else (
                [bin_path, "exec", target] if opener.startswith("kioclient") else [bin_path, target]
            )
            subprocess.Popen(cmd, start_new_session=True)
            return True, f"Abrindo {target} no gerenciador de arquivos..."

        return False, f"Nenhum gerenciador de arquivos compatível encontrado. Acesse manualmente: {target}"
    except Exception as exc:
        return False, f"Não foi possível abrir {target}: {exc}"
