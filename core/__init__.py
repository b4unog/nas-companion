"""Core domain modules for NAS Monitor."""

from core.app_info import (
    REGISTERED_CAPABILITIES,
    build_about_snapshot,
    format_diagnostics_text,
    register_capability,
)
from core.network_discovery import (
    DiscoveredDevice,
    detect_local_ipv4_networks,
    discover_lan_nas_devices,
    probe_host,
)
from core.smb_launcher import build_smb_url, open_smb_share, parse_smb_shares

__all__ = [
    "DiscoveredDevice",
    "REGISTERED_CAPABILITIES",
    "build_about_snapshot",
    "build_smb_url",
    "detect_local_ipv4_networks",
    "discover_lan_nas_devices",
    "format_diagnostics_text",
    "open_smb_share",
    "parse_smb_shares",
    "probe_host",
    "register_capability",
]
