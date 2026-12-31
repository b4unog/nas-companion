"""
core/app_info.py
================

Single source of truth for NAS Monitor metadata, dynamically discovered
capabilities, runtime environment details, and release highlights.

Just like :mod:`pdf_report` uses an extensible section registry so new
features show up automatically in exported PDFs, this module provides
:func:`register_capability` and :func:`build_about_snapshot` so the
**About** dialog stays permanently synchronized with the real application
version, themes, languages, presets, PDF sections, and features.
"""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import i18n
import paths
import resources

APP_LICENSE = "MIT License"
APP_DEFAULT_REPO = "b4unog/nas-companion"

APP_TAGLINES: Dict[str, str] = {
    "pt_BR": "Companheiro Desktop sem Agente (SSH) para Saúde Profunda e Controle da sua NAS",
    "en": "Agentless Desktop Companion (SSH) for Deep NAS Health & Control",
    "es": "Complemento de Escritorio sin Agente (SSH) para Salud Profunda y Control de tu NAS",
}

APP_DESCRIPTIONS: Dict[str, str] = {
    "pt_BR": (
        "O companheiro desktop sem agente (via SSH) que complementa o sistema da sua NAS "
        "(OpenMediaVault, TrueNAS, Proxmox VE, Synology DSM, Unraid ou servidores Linux/ARM) — "
        "indo mais fundo em saúde preventiva de discos (SMART e falhas silenciosas), energia e "
        "Wake-on-LAN, pastas SMB, Docker, serviços, histórico local em SQLite, relatórios PDF "
        "e alertas em tempo real."
    ),
    "en": (
        "The agentless desktop companion (over SSH) that complements your NAS operating system "
        "(OpenMediaVault, TrueNAS, Proxmox VE, Synology DSM, Unraid, or Linux/ARM servers) — "
        "going deeper into preventive disk health (SMART & silent failure detection), power & "
        "Wake-on-LAN, SMB shares, Docker, system services, local SQLite history, PDF reports, "
        "and real-time alerts."
    ),
    "es": (
        "El complemento de escritorio sin agente (vía SSH) que potencia el sistema de tu NAS "
        "(OpenMediaVault, TrueNAS, Proxmox VE, Synology DSM, Unraid o servidores Linux/ARM) — "
        "profundizando en salud preventiva de discos (SMART y fallos silenciosos), energía y "
        "Wake-on-LAN, carpetas SMB, Docker, servicios, historial SQLite, informes PDF y alertas."
    ),
}


@dataclass(frozen=True)
class CapabilitySpec:
    key: str
    icon: str
    title: str
    description: str


REGISTERED_CAPABILITIES: List[CapabilitySpec] = [
    CapabilitySpec(
        "smart_silent",
        "🩺",
        "Diagnóstico SMART Profundo & Vida Útil",
        "Detecta falhas silenciosas (Device Fault, erros ATA/CRC, dmesg I/O, montagens quebradas/ro) e estima a vida útil restante.",
    ),
    CapabilitySpec(
        "storage_pools",
        "💾",
        "RAID, ZFS, Btrfs & Manutenção de Discos",
        "Monitora arrays mdadm, pools ZFS/Btrfs, TRIM de SSD, fragmentação ext4, fsck no boot e tuning hdparm.",
    ),
    CapabilitySpec(
        "power_wol",
        "⚡",
        "Energia, Wake-on-LAN & Agendamento",
        "Menu global de energia (Ligar WoL, Reiniciar, Desligar), verificação ethtool, custo em kWh e agendamentos na NAS.",
    ),
    CapabilitySpec(
        "discovery_onboarding",
        "🔍",
        "Auto-Discovery na Rede & Diagnóstico SSH",
        "Encontra servidores NAS na rede local automaticamente e traduz falhas SSH (IP, DNS, porta, senha, TOFU) em avisos claros.",
    ),
    CapabilitySpec(
        "ops_tools",
        "🛠️",
        "Docker, Serviços, Logs, SMB & Snippets SSH",
        "Controle containers Docker e serviços systemd/OpenRC, veja logs ao vivo, abra pastas SMB e rode comandos rápidos.",
    ),
    CapabilitySpec(
        "history_pdf_alerts",
        "📊",
        "Histórico SQLite, Relatórios PDF & Alertas",
        "Gráficos persistentes com tendências SMART, exportação PDF dinâmica e avisos via Telegram, Discord ou ntfy/Webhook.",
    ),
]


def register_capability(key: str, icon: str, title: str, description: str) -> None:
    """Register or update a capability entry shown dynamically in the About dialog."""
    clean_key = (key or "").strip()
    if not clean_key:
        return
    spec = CapabilitySpec(clean_key, icon or "•", title, description)
    for idx, existing in enumerate(REGISTERED_CAPABILITIES):
        if existing.key == clean_key:
            REGISTERED_CAPABILITIES[idx] = spec
            return
    REGISTERED_CAPABILITIES.append(spec)


# Keep newest version at the top whenever APP_VERSION is updated.
RELEASE_NOTES: List[Tuple[str, List[str]]] = [
    (
        "4.1.0-beta.6",
        [
            "Nova identidade oficial: NAS Companion (Companheiro Desktop sem Agente para NAS) com migração automática e segura dos dados antigos.",
            "Pacotes e binários atualizados para nas-companion / NASCompanion no Linux, Windows e macOS.",
        ],
    ),
    (
        "4.1.0-beta.5",
        [
            "Nova janela dinâmica 'Sobre' (auto-atualizada com versão, módulos, novidades, diagnóstico e checador de updates).",
            "Posicionamento atualizado no README e GitHub como Companheiro Desktop sem Agente (Desktop Companion).",
        ],
    ),
    (
        "4.1.0-beta.4",
        [
            "Menu global de Energia no canto superior direito (ISO 9241-110 / Apple HIG) e card principal contextual.",
            "Publicação multiplataforma via GitHub Releases (Linux .deb/.zip, Windows .exe e macOS .app).",
        ],
    ),
    (
        "4.1.0-beta.3",
        [
            "Descoberta automática de NAS na rede local (Auto-Discovery LAN).",
            "Limiares de alerta configuráveis por NAS (CPU, disco, RAM e espaço), atalho de pastas SMB e indicador de privilégio SSH.",
            "Empacotamento instalável .deb para Debian/Ubuntu e verificador automático de atualizações.",
        ],
    ),
    (
        "4.1.0-beta.2",
        [
            "Assistente inicial interativo com detecção de dados faltantes e teste de conexão ao vivo.",
            "Diagnósticos claros para erros SSH (IP não encontrado, DNS, porta recusada, autenticação, chave e TOFU) com banner acionável.",
        ],
    ),
    (
        "4.1.0-beta.1",
        [
            "Remoção de atalhos duplicados na barra lateral e fechamento de janelas modais ao clicar fora (backdrop translúcido).",
            "Botões Salvar/Cancelar traduzidos e correção de tendência SMART pós-migração SQLite.",
        ],
    ),
    (
        "4.0.0",
        [
            "Arquitetura universal multi-NAS (OMV, TrueNAS, Proxmox, Synology, Unraid, Linux/ARM), Serviços Web dinâmicos e temas WCAG AA.",
        ],
    ),
]


def _detect_qt_version() -> str:
    try:
        from PySide6 import __version__ as pyside_ver
        from PySide6.QtCore import qVersion

        return f"PySide6 {pyside_ver} (Qt {qVersion()})"
    except Exception:
        return "PySide6"


def build_about_snapshot(config: Optional[Any] = None) -> Dict[str, Any]:
    """Assemble live, self-updating metadata for the About dialog and diagnostics copy."""
    lang = i18n.get_language()

    # Dynamic counts discovered from live registries (zero manual duplication)
    web_presets_count = 0
    try:
        import config as cfg_mod

        web_presets_count = len(getattr(cfg_mod, "WEB_SERVICE_PRESETS", ()))
    except Exception:
        pass

    pdf_sections_count = 0
    try:
        import pdf_report

        pdf_sections_count = len(getattr(pdf_report, "_SECTION_REGISTRY", ()))
    except Exception:
        pass

    repo = ""
    if config is not None:
        repo = str(getattr(config, "github_update_repo", "") or "").strip()
    if not repo:
        repo = APP_DEFAULT_REPO
    repo_url = f"https://github.com/{repo}" if "/" in repo and not repo.startswith("http") else repo

    return {
        "app_name": paths.APP_NAME,
        "version": paths.APP_VERSION,
        "tagline": APP_TAGLINES.get(lang, APP_TAGLINES["pt_BR"]),
        "description": APP_DESCRIPTIONS.get(lang, APP_DESCRIPTIONS["pt_BR"]),
        "license": APP_LICENSE,
        "repo": repo,
        "repo_url": repo_url,
        "capabilities": list(REGISTERED_CAPABILITIES),
        "release_notes": list(RELEASE_NOTES),
        "dynamic_stats": {
            "themes": len(resources.VALID_THEMES),
            "languages": len(i18n.LANGUAGES),
            "web_presets": web_presets_count,
            "pdf_sections": pdf_sections_count,
        },
        "runtime": {
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version(),
            "qt": _detect_qt_version(),
            "mode": "Executável compilado" if paths.is_frozen() else "Execução via código-fonte",
            "data_dir": str(paths.get_data_dir()),
        },
    }


def format_diagnostics_text(snapshot: Dict[str, Any]) -> str:
    """Format compact technical metadata suitable for bug reports or support."""
    rt = snapshot.get("runtime", {})
    stats = snapshot.get("dynamic_stats", {})
    return (
        f"{snapshot.get('app_name', paths.APP_NAME)} v{snapshot.get('version', paths.APP_VERSION)}\n"
        f"SO: {rt.get('os', '—')}\n"
        f"Python: {rt.get('python', '—')} | UI: {rt.get('qt', '—')}\n"
        f"Modo: {rt.get('mode', '—')}\n"
        f"Módulos: {stats.get('themes', 0)} temas · {stats.get('languages', 0)} idiomas · "
        f"{stats.get('web_presets', 0)} presets web · {stats.get('pdf_sections', 0)} seções PDF\n"
        f"Repositório: {snapshot.get('repo_url', '')}"
    )
