"""
config.py
=========

Configuration management for NAS Monitor.

Handles reading and writing ``config.json`` and transparently encrypts /
decrypts the SSH password using ``cryptography.fernet.Fernet``.

The encryption key is stored locally (next to the config file, in a hidden
key file) and is generated automatically on first run. This is not meant to
be bullet-proof security (the key lives on the same machine as the data),
but it avoids storing the NAS password as plain text inside ``config.json``.

Nota de arquitetura: ``host`` é apenas um endereço IP/hostname usado por
``ssh_client.SSHClient`` para conectar via SSH. Isso funciona tanto com um IP
da rede local quanto com um IP fornecido por uma VPN (WireGuard, Tailscale,
VPN doméstica, etc.).
"""

from __future__ import annotations

import copy
import ipaddress
import json
import logging
import os
import shutil
import tempfile
import urllib.parse
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken

import paths
from wol import is_valid_mac, normalize_mac

logger = logging.getLogger("nasmonitor.config")

MAC_AUTO_DETECT = True

PROFILE_FIELDS = (
    "host",
    "port",
    "username",
    "password",
    "ssh_key_path",
    "ssh_allow_agent",
    "mac_address",
    "wol_broadcast",
    "wol_port",
    "omv_url",
    "adguard_url",
    "jellyfin_url",
    "qbittorrent_url",
    "portainer_url",
    "web_services",
    "custom_services",
    "torrent_service",
    "show_torrent_card",
    "energy_cost_kwh",
    "energy_currency",
    "power_offset_watts",
    "ssh_strict_host_key",
    "alert_cpu_temp_c",
    "alert_disk_temp_c",
    "alert_disk_usage_warn_pct",
    "alert_disk_usage_crit_pct",
    "alert_ram_usage_pct",
)

# Universal presets for quick addition in Settings -> Web Services
WEB_SERVICE_PRESETS: List[Dict[str, str]] = [
    {"name": "OpenMediaVault", "url": "http://{host}", "service": "", "icon": "globe"},
    {"name": "TrueNAS", "url": "http://{host}", "service": "", "icon": "server"},
    {"name": "Proxmox VE", "url": "https://{host}:8006", "service": "Proxmox", "icon": "server"},
    {"name": "Synology DSM", "url": "http://{host}:5000", "service": "", "icon": "server"},
    {"name": "Unraid", "url": "http://{host}", "service": "", "icon": "server"},
    {"name": "Cockpit", "url": "https://{host}:9090", "service": "Cockpit", "icon": "sliders"},
    {"name": "Portainer", "url": "http://{host}:9000", "service": "Portainer", "icon": "docker"},
    {"name": "AdGuard Home", "url": "http://{host}:3000", "service": "AdGuard Home", "icon": "shield"},
    {"name": "Pi-hole", "url": "http://{host}/admin", "service": "Pi-hole", "icon": "shield"},
    {"name": "Jellyfin", "url": "http://{host}:8096", "service": "Jellyfin", "icon": "play"},
    {"name": "Plex", "url": "http://{host}:32400/web", "service": "Plex", "icon": "play"},
    {"name": "qBittorrent", "url": "http://{host}:8080", "service": "qBittorrent", "icon": "download"},
    {"name": "Transmission", "url": "http://{host}:9091", "service": "Transmission", "icon": "download"},
    {"name": "Nextcloud", "url": "http://{host}:8088", "service": "", "icon": "folder"},
    {"name": "Immich", "url": "http://{host}:2283", "service": "", "icon": "folder"},
    {"name": "Home Assistant", "url": "http://{host}:8123", "service": "", "icon": "home"},
]

DEFAULT_SNIPPETS: List[Dict[str, str]] = [
    {"name": "Disk usage (df -h)", "command": "df -h 2>/dev/null || df -k"},
    {"name": "Top 10 CPU processes", "command": "ps -eo pid,comm,%cpu,%mem --sort=-%cpu 2>/dev/null | head -n 11 || top -bn1 | head -n 15"},
    {"name": "Open listening sockets", "command": "ss -tulnp 2>/dev/null | head -n 25 || netstat -tulnp 2>/dev/null | head -n 25"},
    {"name": "Recent system logs", "command": "journalctl -n 30 --no-pager 2>/dev/null || tail -n 30 /var/log/syslog /var/log/messages 2>/dev/null"},
    {"name": "Firewall rules", "command": "nft list ruleset 2>/dev/null || ufw status 2>/dev/null || iptables -L -n 2>/dev/null || echo 'No active firewall'"},
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "profile_name": "NAS",
    "active_profile_id": "default",
    "profiles": [],
    "host": "192.168.1.100",
    "port": 22,
    "username": "root",
    "password": "",
    "ssh_key_path": "",
    "ssh_allow_agent": False,
    "ssh_strict_host_key": True,
    "refresh_interval": 5,
    "slow_refresh_interval": 60,
    "mac_address": "",
    "wol_broadcast": "",
    "wol_port": 9,
    "omv_url": "",
    "adguard_url": "",
    "jellyfin_url": "",
    "qbittorrent_url": "",
    "portainer_url": "",
    "web_services": [],
    "custom_services": "",
    "theme": "dark",
    "language": "pt_BR",
    "torrent_service": "auto",
    "show_torrent_card": "auto",
    "minimize_to_tray": True,
    "notifications_enabled": True,
    "energy_cost_kwh": 0.85,
    "energy_currency": "R$",
    "power_offset_watts": 0.0,
    "pdf_auto_include_new_sections": True,
    "alert_telegram_token": "",
    "alert_telegram_chat_id": "",
    "alert_discord_url": "",
    "alert_webhook_url": "",
    "alert_cooldown_minutes": 15,
    "alert_cpu_temp_c": 70.0,
    "alert_disk_temp_c": 50.0,
    "alert_disk_usage_warn_pct": 85.0,
    "alert_disk_usage_crit_pct": 95.0,
    "alert_ram_usage_pct": 90.0,
    "check_updates_on_start": True,
    "github_update_repo": "b4unog/nas-companion",
    "snippets": [],
}


@dataclass
class AppConfig:
    """Strongly typed representation of the application configuration (multi-NAS ready)."""

    profile_name: str = DEFAULT_CONFIG["profile_name"]
    active_profile_id: str = DEFAULT_CONFIG["active_profile_id"]
    profiles: List[Dict[str, Any]] = field(default_factory=list)
    host: str = DEFAULT_CONFIG["host"]
    port: int = DEFAULT_CONFIG["port"]
    username: str = DEFAULT_CONFIG["username"]
    password: str = DEFAULT_CONFIG["password"]
    ssh_key_path: str = DEFAULT_CONFIG["ssh_key_path"]
    ssh_allow_agent: bool = DEFAULT_CONFIG["ssh_allow_agent"]
    ssh_strict_host_key: bool = DEFAULT_CONFIG["ssh_strict_host_key"]
    refresh_interval: int = DEFAULT_CONFIG["refresh_interval"]
    slow_refresh_interval: int = DEFAULT_CONFIG["slow_refresh_interval"]
    mac_address: str = DEFAULT_CONFIG["mac_address"]
    wol_broadcast: str = DEFAULT_CONFIG["wol_broadcast"]
    wol_port: int = DEFAULT_CONFIG["wol_port"]
    omv_url: str = DEFAULT_CONFIG["omv_url"]
    adguard_url: str = DEFAULT_CONFIG["adguard_url"]
    jellyfin_url: str = DEFAULT_CONFIG["jellyfin_url"]
    qbittorrent_url: str = DEFAULT_CONFIG["qbittorrent_url"]
    portainer_url: str = DEFAULT_CONFIG["portainer_url"]
    web_services: List[Dict[str, str]] = field(default_factory=list)
    custom_services: str = DEFAULT_CONFIG["custom_services"]
    theme: str = DEFAULT_CONFIG["theme"]
    language: str = DEFAULT_CONFIG["language"]
    torrent_service: str = DEFAULT_CONFIG["torrent_service"]
    show_torrent_card: str = DEFAULT_CONFIG["show_torrent_card"]
    minimize_to_tray: bool = DEFAULT_CONFIG["minimize_to_tray"]
    notifications_enabled: bool = DEFAULT_CONFIG["notifications_enabled"]
    energy_cost_kwh: float = DEFAULT_CONFIG["energy_cost_kwh"]
    energy_currency: str = DEFAULT_CONFIG["energy_currency"]
    power_offset_watts: float = DEFAULT_CONFIG["power_offset_watts"]
    pdf_auto_include_new_sections: bool = DEFAULT_CONFIG["pdf_auto_include_new_sections"]
    alert_telegram_token: str = DEFAULT_CONFIG["alert_telegram_token"]
    alert_telegram_chat_id: str = DEFAULT_CONFIG["alert_telegram_chat_id"]
    alert_discord_url: str = DEFAULT_CONFIG["alert_discord_url"]
    alert_webhook_url: str = DEFAULT_CONFIG["alert_webhook_url"]
    alert_cooldown_minutes: int = DEFAULT_CONFIG["alert_cooldown_minutes"]
    alert_cpu_temp_c: float = DEFAULT_CONFIG["alert_cpu_temp_c"]
    alert_disk_temp_c: float = DEFAULT_CONFIG["alert_disk_temp_c"]
    alert_disk_usage_warn_pct: float = DEFAULT_CONFIG["alert_disk_usage_warn_pct"]
    alert_disk_usage_crit_pct: float = DEFAULT_CONFIG["alert_disk_usage_crit_pct"]
    alert_ram_usage_pct: float = DEFAULT_CONFIG["alert_ram_usage_pct"]
    check_updates_on_start: bool = DEFAULT_CONFIG["check_updates_on_start"]
    github_update_repo: str = DEFAULT_CONFIG["github_update_repo"]
    snippets: List[Dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Return a plain ``dict`` representation of the config."""
        return asdict(self)

    def parsed_custom_services(self) -> list[str]:
        """Return a list of extra service unit names configured by the user."""
        if not self.custom_services:
            return []
        return [item.strip() for item in self.custom_services.split(",") if item.strip()]

    def effective_web_services(self) -> List[Dict[str, str]]:
        """Return normalized universal web shortcuts for the active NAS profile.

        Supports ``{host}`` substitution and migrates legacy explicit ``*_url``
        fields transparently when ``web_services`` has not been customized yet.
        """
        host = (self.host or "").strip()
        items: List[Dict[str, str]] = []
        if isinstance(self.web_services, list) and self.web_services:
            for entry in self.web_services:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name", "")).strip()
                raw_url = str(entry.get("url", "")).strip()
                if not name or not raw_url:
                    continue
                url = raw_url.replace("{host}", host) if host else raw_url
                items.append({
                    "name": name,
                    "url": url,
                    "service": str(entry.get("service", "")).strip(),
                    "icon": str(entry.get("icon", "globe")).strip() or "globe",
                })
            return items

        # Legacy migration: only include explicitly configured legacy URLs
        legacy_specs = [
            ("OpenMediaVault", self.omv_url, "", "globe"),
            ("AdGuard Home", self.adguard_url, "AdGuard Home", "shield"),
            ("Jellyfin", self.jellyfin_url, "Jellyfin", "play"),
            ("qBittorrent", self.qbittorrent_url, "qBittorrent", "download"),
            ("Portainer", self.portainer_url, "Portainer", "docker"),
        ]
        for name, raw_url, svc, icon in legacy_specs:
            url = (raw_url or "").strip()
            if url:
                items.append({"name": name, "url": url, "service": svc, "icon": icon})
        return items

    def effective_snippets(self) -> List[Dict[str, str]]:
        """Return user-configured snippets or defaults when none saved."""
        valid = [
            {"name": str(s.get("name", "")).strip(), "command": str(s.get("command", "")).strip()}
            for s in (self.snippets or [])
            if isinstance(s, dict) and s.get("name") and s.get("command")
        ]
        return valid if valid else copy.deepcopy(DEFAULT_SNIPPETS)

    def ensure_profiles_synced(self) -> None:
        """Ensure ``self.profiles`` always contains the active profile synchronized with top-level fields."""
        if not self.active_profile_id:
            self.active_profile_id = "default"
        if not self.profile_name:
            self.profile_name = self.host or "NAS Principal"

        current_entry: Dict[str, Any] = {
            "id": self.active_profile_id,
            "name": self.profile_name,
        }
        for key in PROFILE_FIELDS:
            current_entry[key] = getattr(self, key)

        if not isinstance(self.profiles, list) or not self.profiles:
            self.profiles = [current_entry]
            return

        for idx, prof in enumerate(self.profiles):
            if isinstance(prof, dict) and prof.get("id") == self.active_profile_id:
                self.profiles[idx] = current_entry
                return
        self.profiles.append(current_entry)

    def switch_profile(self, profile_id: str) -> bool:
        """Switch active profile in-place, saving current fields into the old profile first."""
        self.ensure_profiles_synced()
        target = next(
            (p for p in self.profiles if isinstance(p, dict) and p.get("id") == profile_id),
            None,
        )
        if target is None:
            return False
        self.active_profile_id = str(target["id"])
        self.profile_name = str(target.get("name") or target.get("host") or "NAS")
        for key in PROFILE_FIELDS:
            if key in target:
                setattr(self, key, target[key])
            else:
                setattr(self, key, DEFAULT_CONFIG[key])
        return True

    def add_profile(self, name: str, host: str, **overrides: Any) -> str:
        """Create a new NAS profile and switch to it, returning its new ID."""
        self.ensure_profiles_synced()
        new_id = f"nas_{uuid.uuid4().hex[:8]}"
        entry: Dict[str, Any] = {"id": new_id, "name": (name or host or "Nova NAS").strip()}
        for key in PROFILE_FIELDS:
            entry[key] = overrides.get(key, DEFAULT_CONFIG[key])
        entry["host"] = host.strip()
        self.profiles.append(entry)
        self.switch_profile(new_id)
        return new_id

    def delete_profile(self, profile_id: str) -> bool:
        """Delete a profile (always keeping at least 1 profile)."""
        self.ensure_profiles_synced()
        if len(self.profiles) <= 1:
            return False
        remaining = [p for p in self.profiles if isinstance(p, dict) and p.get("id") != profile_id]
        if len(remaining) == len(self.profiles):
            return False
        self.profiles = remaining
        if self.active_profile_id == profile_id:
            self.active_profile_id = str(remaining[0]["id"])
            self.switch_profile(self.active_profile_id)
        return True


def has_mac(mac: str) -> bool:
    """Return True if MAC appears valid."""
    return is_valid_mac(mac)


def validate_config(config: AppConfig) -> Tuple[bool, str]:
    """Validate configuration fields and return (is_valid, error_message)."""
    if not config.host or not isinstance(config.host, str) or not config.host.strip():
        return False, "O endereço IP ou Hostname é obrigatório."

    if not isinstance(config.port, int) or not (1 <= config.port <= 65535):
        return False, "A porta SSH deve ser um número inteiro entre 1 e 65535."

    if not config.username or not isinstance(config.username, str) or not config.username.strip():
        return False, "O nome de usuário SSH é obrigatório."

    if not isinstance(config.refresh_interval, int) or config.refresh_interval < 1:
        return False, "O intervalo de atualização deve ser de pelo menos 1 segundo."

    if not isinstance(config.slow_refresh_interval, int) or config.slow_refresh_interval < 5:
        return False, "O intervalo de coleta SMART/Docker deve ser de pelo menos 5 segundos."

    if config.mac_address and not has_mac(config.mac_address):
        return False, "O endereço MAC informado é inválido. Use o formato XX:XX:XX:XX:XX:XX."

    if config.wol_broadcast:
        try:
            ipaddress.IPv4Address(config.wol_broadcast.strip())
        except ValueError:
            return False, "O endereço de Broadcast WoL informado é inválido (ex: 192.168.1.255)."

    for url_field_name, url_val in (
        ("Discord Webhook", config.alert_discord_url),
        ("Webhook / ntfy", config.alert_webhook_url),
    ):
        raw_u = (url_val or "").strip()
        if raw_u:
            parsed_u = urllib.parse.urlparse(raw_u)
            if parsed_u.scheme.lower() not in ("http", "https") or not parsed_u.netloc:
                return False, f"URL inválida para {url_field_name}: use http:// ou https://."

    if not isinstance(config.wol_port, int) or not (1 <= config.wol_port <= 65535):
        return False, "A porta Wake-on-LAN deve estar entre 1 e 65535."

    try:
        kwh_cost = float(config.energy_cost_kwh)
        if kwh_cost < 0 or kwh_cost > 1000:
            return False, "A tarifa de energia (kWh) deve estar entre 0 e 1000."
    except (ValueError, TypeError):
        return False, "Tarifa de energia (kWh) inválida."

    try:
        offset_w = float(config.power_offset_watts)
        if offset_w < -200 or offset_w > 2000:
            return False, "O ajuste de consumo (W) deve estar entre -200 e 2000."
    except (ValueError, TypeError):
        return False, "Ajuste de consumo (W) inválido."

    return True, ""


def missing_connection_fields(config: AppConfig) -> List[str]:
    """Return human-readable names of required SSH fields missing for setup or connection."""
    missing: List[str] = []
    host = (getattr(config, "host", "") or "").strip()
    username = (getattr(config, "username", "") or "").strip()
    password = getattr(config, "password", "") or ""
    key_path = (getattr(config, "ssh_key_path", "") or "").strip()
    allow_agent = bool(getattr(config, "ssh_allow_agent", False))

    has_auth = bool(password or key_path or allow_agent)
    # Treat untouched factory placeholder IP with no credentials as unconfigured host
    if not host or (host == DEFAULT_CONFIG["host"] and not has_auth):
        missing.append("IP / Hostname da NAS")
    if not username:
        missing.append("Usuário SSH")
    if not has_auth:
        missing.append("Senha ou Chave SSH")
    elif key_path and not Path(key_path).expanduser().exists():
        missing.append(f"Chave SSH válida ({key_path} não encontrada)")
    return missing


def is_connection_configured(config: AppConfig) -> bool:
    """Return True when all required SSH connection fields are present."""
    return len(missing_connection_fields(config)) == 0


class _CryptoBox:
    """Small helper around Fernet symmetric encryption."""

    def __init__(self, key_path: Optional[Path] = None) -> None:
        self._key_path = key_path or (paths.get_data_dir() / ".secret.key")
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        if self._key_path.exists():
            return self._key_path.read_bytes()

        self._key_path.parent.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        self._key_path.write_bytes(key)
        try:
            os.chmod(self._key_path, 0o600)
        except OSError:
            pass
        return key

    def encrypt(self, plain_text: str) -> str:
        """Encrypt ``plain_text`` and return a base64 token as ``str``."""
        if not plain_text:
            return ""
        return self._fernet.encrypt(plain_text.encode("utf-8")).decode("utf-8")

    def decrypt(self, token: str) -> str:
        """Decrypt ``token`` back into plain text."""
        if not token:
            return ""
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except (InvalidToken, ValueError):
            raise


class ConfigManager:
    """Loads and persists :class:`AppConfig`, encrypting the password."""

    def __init__(self, config_path: Optional[Path] = None) -> None:
        resolved_path = Path(config_path) if config_path is not None else (paths.get_data_dir() / "config.json")
        self._config_path = resolved_path
        self._backup_path = resolved_path.with_suffix(".json.bak")
        key_path = resolved_path.parent / ".secret.key"
        self._crypto = _CryptoBox(key_path)
        self._cached_config: Optional[AppConfig] = None

    def load(self) -> AppConfig:
        """Load configuration from disk, creating or reconstructing a default file if needed."""
        if not self._config_path.exists():
            logger.info("config.json não encontrado. Criando configurações padrão.")
            config = AppConfig()
            self.save(config)
            return config

        try:
            content = self._config_path.read_text(encoding="utf-8").strip()
            if not content:
                raise ValueError("Arquivo de configuração está vazio.")
            raw = json.loads(content)
            if not isinstance(raw, dict):
                raise ValueError("Formato JSON inválido para configuração.")
        except Exception as exc:
            logger.warning("Arquivo corrompido reconstruído: %s. Restaurando padrões...", exc)
            config = AppConfig()
            self.save(config)
            return config

        # Migration and compatibility: merge with DEFAULT_CONFIG
        merged = {**DEFAULT_CONFIG, **raw}

        def _safe_decrypt(val: Any) -> str:
            text = str(val or "")
            if not text:
                return ""
            try:
                return self._crypto.decrypt(text)
            except (InvalidToken, ValueError):
                # Never treat an undecryptable Fernet token as a plaintext password
                if text.startswith("gAAAAA") and len(text) >= 60:
                    logger.error(
                        "Falha ao descriptografar segredo salvo (.secret.key alterada ou ausente). "
                        "Reconfigure a senha/token nas Configurações."
                    )
                    return ""
                return text
            except Exception:
                return ""

        merged["password"] = _safe_decrypt(merged.get("password", ""))
        merged["alert_telegram_token"] = _safe_decrypt(merged.get("alert_telegram_token", ""))
        merged["alert_discord_url"] = _safe_decrypt(merged.get("alert_discord_url", ""))
        merged["alert_webhook_url"] = _safe_decrypt(merged.get("alert_webhook_url", ""))

        # Decrypt per-profile passwords
        raw_profiles = merged.get("profiles")
        if isinstance(raw_profiles, list):
            clean_profiles: List[Dict[str, Any]] = []
            for p in raw_profiles:
                if isinstance(p, dict) and p.get("id"):
                    p_copy = dict(p)
                    p_copy["password"] = _safe_decrypt(p_copy.get("password", ""))
                    if p_copy.get("mac_address"):
                        p_copy["mac_address"] = normalize_mac(str(p_copy["mac_address"]))
                    clean_profiles.append(p_copy)
            merged["profiles"] = clean_profiles
        else:
            merged["profiles"] = []

        if merged.get("mac_address"):
            merged["mac_address"] = normalize_mac(str(merged["mac_address"]))

        known_fields = AppConfig.__dataclass_fields__.keys()
        filtered = {k: v for k, v in merged.items() if k in known_fields}

        config = AppConfig(**filtered)
        config.ensure_profiles_synced()
        valid, err_msg = validate_config(config)
        if not valid:
            logger.warning("Configuração salva inválida (%s). Restaurando padrões...", err_msg)
            config = AppConfig()
            config.ensure_profiles_synced()
            self.save(config)
            return config

        self._cached_config = copy.deepcopy(config)
        logger.info("Configuração carregada.")
        return config

    def save(self, config: AppConfig) -> None:
        """Persist ``config`` to disk, creating backup and encrypting secrets."""
        config.ensure_profiles_synced()
        valid, err_msg = validate_config(config)
        if not valid:
            logger.error("Falha ao salvar configuração: %s", err_msg)
            raise ValueError(f"Configuração inválida: {err_msg}")

        # Avoid redundant disk writes if nothing changed
        if self._cached_config and self._cached_config.to_dict() == config.to_dict():
            if self._config_path.exists():
                return

        self._config_path.parent.mkdir(parents=True, exist_ok=True)

        # Create backup if existing config file exists
        if self._config_path.exists():
            try:
                shutil.copy2(self._config_path, self._backup_path)
                try:
                    os.chmod(self._backup_path, 0o600)
                except OSError:
                    pass
                logger.info("Backup criado.")
            except OSError as exc:
                logger.warning("Não foi possível criar o backup da configuração: %s", exc)

        data = config.to_dict()
        data["password"] = self._crypto.encrypt(config.password)
        data["alert_telegram_token"] = self._crypto.encrypt(config.alert_telegram_token)
        data["alert_discord_url"] = self._crypto.encrypt(config.alert_discord_url)
        data["alert_webhook_url"] = self._crypto.encrypt(config.alert_webhook_url)
        if isinstance(data.get("profiles"), list):
            for p in data["profiles"]:
                if isinstance(p, dict):
                    p["password"] = self._crypto.encrypt(str(p.get("password", "")))

        payload = json.dumps(data, indent=4, ensure_ascii=False)
        tmp_path: Optional[Path] = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=".config_", suffix=".tmp", dir=str(self._config_path.parent)
            )
            tmp_path = Path(tmp_name)
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._config_path)
            try:
                os.chmod(self._config_path, 0o600)
            except OSError:
                pass
            self._cached_config = copy.deepcopy(config)
            logger.info("Configuração salva.")
        except OSError as exc:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            logger.error("Falha ao escrever no arquivo de configuração: %s", exc)
            raise

    def has_mac(self, mac: str) -> bool:
        """Return True if MAC is valid."""
        return has_mac(mac)

    def should_auto_detect_mac(self) -> bool:
        """Return True when MAC should be discovered automatically."""
        current_config = replace(self._cached_config) if self._cached_config else self.load()
        return not has_mac(current_config.mac_address)

    def update_mac_if_missing(self, mac: str) -> bool:
        """Persist MAC only if current config has no valid MAC."""
        if not mac or not has_mac(mac):
            return False
        config = replace(self._cached_config) if self._cached_config else self.load()
        if not has_mac(config.mac_address):
            config.mac_address = normalize_mac(mac)
            self.save(config)
            logger.info("MAC detectado automaticamente.")
            return True
        return False

    def discover_mac(self, ssh_client=None) -> Optional[str]:
        """Discover MAC address from remote NAS via SSH if not present."""
        config = replace(self._cached_config) if self._cached_config else self.load()
        if has_mac(config.mac_address):
            return config.mac_address

        if ssh_client is None:
            return None

        try:
            cmd = (
                "cat /sys/class/net/$(ip route show default 2>/dev/null "
                "| awk '/default/ {print $5; exit}')/address 2>/dev/null "
                "|| cat /sys/class/net/eth0/address 2>/dev/null"
            )
            stdout, _, _ = ssh_client.run(cmd)
            mac_candidate = normalize_mac(stdout.strip())
            if has_mac(mac_candidate):
                self.update_mac_if_missing(mac_candidate)
                return mac_candidate
        except Exception as exc:
            logger.debug("Não foi possível obter o endereço MAC via SSH: %s", exc)
        return None

    def discover_torrent_service(self, ssh_client=None) -> str:
        """Automatically detect active torrent client (qBittorrent or Transmission)."""
        config = replace(self._cached_config) if self._cached_config else self.load()
        if config.torrent_service != "auto" and config.torrent_service:
            return config.torrent_service

        detected = "transmission-daemon"  # default fallback
        if ssh_client is not None:
            try:
                out, _, _ = ssh_client.run("pgrep -x qbittorrent-nox || systemctl is-active qbittorrent-nox")
                if out.strip() and "inactive" not in out:
                    detected = "qbittorrent-nox"
                else:
                    out, _, _ = ssh_client.run("pgrep -x transmission-da || systemctl is-active transmission-daemon")
                    if out.strip() and "inactive" not in out:
                        detected = "transmission-daemon"
            except Exception as exc:
                logger.debug("Erro ao detectar serviço de torrent via SSH: %s", exc)

        config.torrent_service = detected
        self.save(config)
        logger.info("Cliente Torrent detectado: %s", detected)
        return detected

    def test_connection(self, config: Optional[AppConfig] = None) -> Tuple[bool, str]:
        """Test SSH connection using ``SSHClient`` (respecting TOFU host-key verification)."""
        cfg = config or self._cached_config or self.load()
        valid, msg = validate_config(cfg)
        if not valid:
            return False, msg

        key_path = (cfg.ssh_key_path or "").strip()
        if key_path:
            expanded = str(Path(key_path).expanduser())
            if not Path(expanded).exists():
                return False, f"Arquivo de chave SSH não encontrado: '{expanded}'."

        if not cfg.password and not key_path and not bool(getattr(cfg, "ssh_allow_agent", False)):
            return False, f"Falta informar a senha ou chave SSH para conectar em {cfg.host}."

        from ssh_client import SSHClient, SSHConnectionError

        client = SSHClient(
            host=cfg.host,
            port=cfg.port,
            username=cfg.username,
            password=cfg.password,
            key_path=key_path,
            timeout=5.0,
            strict_host_key=bool(getattr(cfg, "ssh_strict_host_key", True)),
            allow_agent=bool(getattr(cfg, "ssh_allow_agent", False)),
        )
        try:
            if not client.connect():
                return False, client.last_error or f"Falha na conexão com {cfg.host}:{cfg.port}."
            remote_host, _, _ = client.run("hostname", timeout=4.0, retry=False)
            if remote_host:
                return True, f"Conectado com sucesso ({remote_host})"
            return True, "Conectado com sucesso"
        except SSHConnectionError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"Erro ao tentar conectar ao servidor ({exc})."
        finally:
            client.disconnect()

    def reset_defaults(self) -> AppConfig:
        """Reset configuration to factory defaults."""
        config = AppConfig()
        self.save(config)
        logger.info("Configuração restaurada.")
        return config

    def export_config(self, path: str | Path) -> bool:
        """Export configuration options excluding all sensitive credentials/webhooks."""
        config = self._cached_config or self.load()
        data = config.to_dict()
        for secret_key in ("password", "alert_telegram_token", "alert_discord_url", "alert_webhook_url"):
            data.pop(secret_key, None)
        if isinstance(data.get("profiles"), list):
            for p in data["profiles"]:
                if isinstance(p, dict):
                    p.pop("password", None)

        export_path = Path(path)
        try:
            export_path.write_text(
                json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8"
            )
            return True
        except OSError as exc:
            logger.error("Erro ao exportar configuração: %s", exc)
            return False

    def import_config(self, path: str | Path) -> Tuple[bool, str]:
        """Import configuration parameters from an external JSON file safely."""
        import_path = Path(path)
        if not import_path.exists():
            return False, "Arquivo de importação não encontrado."

        try:
            raw = json.loads(import_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return False, "Conteúdo do arquivo é inválido."
        except Exception:
            return False, "O arquivo fornecido não é um JSON válido."

        current = (self._cached_config or self.load()).to_dict()
        for secret_key in ("password", "alert_telegram_token", "alert_discord_url", "alert_webhook_url"):
            raw.pop(secret_key, None)
        if isinstance(raw.get("profiles"), list):
            for p in raw["profiles"]:
                if isinstance(p, dict):
                    p.pop("password", None)
        merged = {**current, **raw}

        known_fields = AppConfig.__dataclass_fields__.keys()
        filtered = {k: v for k, v in merged.items() if k in known_fields}

        new_config = AppConfig(**filtered)
        new_config.ensure_profiles_synced()
        valid, err_msg = validate_config(new_config)
        if not valid:
            return False, f"Configuração importada é inválida: {err_msg}"

        self.save(new_config)
        return True, "Configuração importada com sucesso."
