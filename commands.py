"""
commands.py
===========

Remote shell commands sent to the NAS and parsing logic that turns raw text output
into structured Python data (dicts / lists of dicts).

Every public function receives an SSHClient instance and returns plain data structures
that the GUI/Dashboard layer can consume directly - keeping this module fully decoupled
from the user interface.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ssh_client import SSHClient
from wol import build_wol_systemd_service, parse_ethtool_wol

logger = logging.getLogger("nasmonitor.commands")

# Standard monitored services across Linux NAS platforms: Display Name -> Candidate unit names
MONITORED_SERVICES: Dict[str, List[str]] = {
    "SMB": ["smbd", "samba", "smb"],
    "NFS": ["nfs-kernel-server", "nfs-server", "nfsd"],
    "Docker": ["docker", "dockerd"],
    "Podman": ["podman", "podman.socket"],
    "SSH": ["ssh", "sshd"],
    "SMARTD": ["smartd", "smartmontools"],
    "ZFS": ["zfs-zed", "zfs-mount"],
    "Proxmox": ["pveproxy"],
    "Cockpit": ["cockpit.socket", "cockpit"],
    "UPS (NUT)": ["nut-server", "upsd"],
    "Syncthing": ["syncthing"],
    "AdGuard Home": ["AdGuardHome", "adguardhome"],
    "Pi-hole": ["pihole-FTL"],
    "Jellyfin": ["jellyfin"],
    "Plex": ["plexmediaserver"],
    "Ollama": ["ollama"],
    "Transmission": ["transmission-daemon"],
    "qBittorrent": ["qbittorrent-nox", "qbittorrent"],
    "Portainer": ["portainer"],
    "Tailscale": ["tailscaled", "tailscale"],
    "WireGuard": ["wg-quick@wg0", "wireguard"],
    "OpenVPN": ["openvpn"],
    "FTP": ["vsftpd", "proftpd"],
    "Rsync": ["rsync"],
    "Cron": ["cron", "crond"],
}

_UNIT_NAME_SAFE_RE = re.compile(r"^[a-zA-Z0-9_.@:-]+$")
_CONTAINER_ID_SAFE_RE = re.compile(r"^[a-zA-Z0-9_.-]+$")
_DEVICE_PATH_SAFE_RE = re.compile(r"^/dev/[a-zA-Z0-9_-]+$")
_MOUNT_PATH_SAFE_RE = re.compile(r"^/[a-zA-Z0-9_./@-]*$")

# Reallocated sectors below this threshold (with SMART PASSED) trigger an orange
# attention alert rather than a critical red failure.
REALLOCATED_CRITICAL_THRESHOLD = 10

# SMART ATA error log threshold: >= 10 logged ATA errors (or any Device Fault)
# triggers a critical red alert even when overall SMART health reports PASSED.
ATA_ERROR_CRITICAL_THRESHOLD = 10

# Silent SMART failure thresholds (Backblaze / smartmontools / libata predictors)
# Note: historical Command_Timeout (ID 188) alone is an attention signal unless huge or paired with I/O errors.
COMMAND_TIMEOUT_CRITICAL_THRESHOLD = 100
CALIBRATION_RETRY_CRITICAL_THRESHOLD = 10
MULTI_ZONE_CRITICAL_THRESHOLD = 10
REALLOCATED_EVENT_CRITICAL_THRESHOLD = 10
LOAD_CYCLE_WARNING_THRESHOLD = 300_000
UNSAFE_SHUTDOWN_WARNING_THRESHOLD = 100
NVME_WEAR_WARNING_THRESHOLD = 80
NVME_WEAR_CRITICAL_THRESHOLD = 90

# Typical continuous-operation lifespan baselines (hours) for statistical estimation
HDD_EXPECTED_LIFE_HOURS = 43_830  # exact 5 years (5 * 365.25 * 24)
SSD_DEFAULT_LIFE_HOURS = 43_830   # exact 5 years fallback when flash wear is still 0%
MAX_ESTIMATED_LIFE_HOURS = 87_660  # cap at 10 years for realistic display

# Module-level state for delta calculations with thread lock safety
_STATS_LOCK = threading.Lock()
_LAST_CPU_STATS: Dict[str, float] = {"total": 0.0, "idle": 0.0}
_LAST_NET_STATS: Dict[str, Any] = {"time": 0.0, "rx": 0.0, "tx": 0.0, "iface": ""}
_LAST_POWER_STATS: Dict[str, float] = {"time": 0.0, "rapl_uj": 0.0, "rapl_watts": 0.0}
_LAST_DISKS_POWER_SUMMARY: Dict[str, int] = {"active_hdds": 0, "standby_hdds": 0, "ssds": 0}


def format_bytes(num_bytes: Optional[float]) -> str:
    """Format a byte count as B, KB, MB, GB, or TB."""
    if num_bytes is None:
        return "0 B"
    try:
        val = max(0.0, float(num_bytes))
    except (ValueError, TypeError):
        return "0 B"
    if val < 1024.0:
        return f"{val:.0f} B"
    if val < 1024.0 ** 2:
        return f"{val / 1024.0:.1f} KB"
    if val < 1024.0 ** 3:
        return f"{val / (1024.0 ** 2):.1f} MB"
    if val < 1024.0 ** 4:
        return f"{val / (1024.0 ** 3):.2f} GB"
    return f"{val / (1024.0 ** 4):.2f} TB"


def format_speed_bps(bps: Optional[float]) -> str:
    """Format a transfer rate in bytes/sec as B/s, KB/s, MB/s, or GB/s."""
    if bps is None:
        return "0 B/s"
    try:
        val = max(0.0, float(bps))
    except (ValueError, TypeError):
        return "0 B/s"
    if val < 1024.0:
        return f"{val:.0f} B/s"
    if val < 1024.0 * 1024.0:
        return f"{val / 1024.0:.1f} KB/s"
    if val < 1024.0 * 1024.0 * 1024.0:
        return f"{val / (1024.0 * 1024.0):.2f} MB/s"
    return f"{val / (1024.0 * 1024.0 * 1024.0):.2f} GB/s"


def _format_uptime(seconds: float) -> str:
    """Format seconds into human readable uptime string (e.g., '3d 12h 45m')."""
    try:
        sec = int(seconds)
        days, sec = divmod(sec, 86400)
        hours, sec = divmod(sec, 3600)
        minutes, _ = divmod(sec, 60)
        parts = []
        if days:
            parts.append(f"{days}d")
        if hours or days:
            parts.append(f"{hours}h")
        parts.append(f"{minutes}m")
        return " ".join(parts) if parts else "0m"
    except Exception:
        return "—"


def _all_service_units(custom_services: Optional[List[str]] = None) -> List[str]:
    """Return deduplicated, sanitized list of systemd units to query."""
    units: List[str] = []
    for unit_list in MONITORED_SERVICES.values():
        for unit in unit_list:
            if unit not in units:
                units.append(unit)
    for extra in custom_services or []:
        cleaned = extra.strip()
        if cleaned and _UNIT_NAME_SAFE_RE.match(cleaned) and cleaned not in units:
            units.append(cleaned)
    return units


def reset_delta_caches() -> None:
    """Clear stateful delta counters (CPU, network, power) when switching NAS profiles."""
    with _STATS_LOCK:
        _LAST_CPU_STATS["total"] = 0.0
        _LAST_CPU_STATS["idle"] = 0.0
        _LAST_NET_STATS["time"] = 0.0
        _LAST_NET_STATS["rx"] = 0.0
        _LAST_NET_STATS["tx"] = 0.0
        _LAST_NET_STATS["iface"] = ""
        _LAST_POWER_STATS["time"] = 0.0
        _LAST_POWER_STATS["energy_uj"] = 0.0
        _LAST_POWER_STATS["max_range_uj"] = 0.0
        _LAST_DISKS_POWER_SUMMARY["hdd_active"] = 0
        _LAST_DISKS_POWER_SUMMARY["hdd_standby"] = 0
        _LAST_DISKS_POWER_SUMMARY["ssd"] = 0
        _LAST_DISKS_POWER_SUMMARY["known"] = 0


def _build_services_shell_cmd(custom_services: Optional[List[str]] = None) -> str:
    """Build a portable service-status check (systemd, OpenRC, Synology, or SysVinit)."""
    units = _all_service_units(custom_services)
    quoted_systemd = " ".join(shlex.quote(f"{u}.service" if "." not in u else u) for u in units)
    quoted_plain = " ".join(shlex.quote(u) for u in units)
    return (
        "if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then "
        f"  systemctl show --no-pager --property=Id,ActiveState {quoted_systemd} 2>/dev/null "
        "  | awk -F= '/^Id=/{id=$2; sub(/\\.service$/, \"\", id)} "
        "  /^ActiveState=/{if(id!=\"\") printf \"%s=%s\\n\", id, $2; id=\"\"}'; "
        "elif command -v rc-service >/dev/null 2>&1; then "
        f"  for u in {quoted_plain}; do "
        "    rc-service \"$u\" status >/dev/null 2>&1 && echo \"$u=active\" || echo \"$u=inactive\"; "
        "  done; "
        "else "
        f"  for u in {quoted_plain}; do "
        "    pgrep -x \"$u\" >/dev/null 2>&1 && echo \"$u=active\" || echo \"$u=inactive\"; "
        "  done; "
        "fi"
    )


# ---------------------------------------------------------------------- #
# Internal Parsers for Bundled Output Sections
# ---------------------------------------------------------------------- #

def _parse_system_section(text: str) -> Dict:
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    hostname = lines[0] if len(lines) > 0 else "unknown"
    kernel = lines[1] if len(lines) > 1 else "unknown"
    arch = lines[2] if len(lines) > 2 else "x86_64"

    uptime_sec = 0.0
    if len(lines) > 3:
        try:
            uptime_sec = float(lines[3].split()[0])
        except (ValueError, IndexError):
            pass

    date_time = "—"
    timezone = "—"
    if len(lines) > 4:
        parts = lines[4].split("|")
        date_time = parts[0].strip() if len(parts) > 0 else "—"
        timezone = parts[1].strip() if len(parts) > 1 else "—"

    os_name = "Linux / Unix"
    debian_codename = "—"
    for line in lines:
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip('"')
        elif line.startswith("VERSION_CODENAME="):
            debian_codename = line.split("=", 1)[1].strip('"')

    debian_ver = "—"
    for line in lines:
        if re.match(r"^\d+(\.\d+)?$", line):
            debian_ver = line
            break

    omv_ver = "—"
    omv_full = ""
    platform_name = ""
    for line in lines:
        if line.startswith("OMV_VER:"):
            val = line.split(":", 1)[1].strip()
            m = re.search(r"(\d+\.\d+\.\d+[-\w]*)", val)
            if m:
                omv_ver = m.group(1)
                omv_full = f"OpenMediaVault {omv_ver}"
                platform_name = omv_full
        elif line.startswith("PVE_VER:"):
            val = line.split(":", 1)[1].strip()
            if val and not platform_name:
                platform_name = f"Proxmox VE {val}"
        elif line.startswith("UNRAID_VER:"):
            val = line.split(":", 1)[1].strip().strip('"')
            if val and not platform_name:
                platform_name = f"Unraid {val}"
        elif line.startswith("SYNO_VER:"):
            val = line.split(":", 1)[1].strip().strip('"')
            if val and not platform_name:
                platform_name = f"Synology DSM {val}"
        elif "truenas" in line.lower() and not platform_name:
            platform_name = os_name
        elif "openmediavault" in line.lower() and not omv_full:
            m = re.search(r"(\d+\.\d+\.\d+[-\w]*)", line)
            if m:
                omv_ver = m.group(1)
                omv_full = f"OpenMediaVault {omv_ver}"
                platform_name = omv_full

    load_1, load_5, load_15 = "0.00", "0.00", "0.00"
    for line in lines:
        parts = line.split()
        if len(parts) >= 3 and all(re.match(r"^\d+\.\d+$", p) for p in parts[:3]):
            load_1, load_5, load_15 = parts[0], parts[1], parts[2]
            break

    manufacturer = "—"
    board_model = "—"
    board_vendor = "—"
    bios_vendor = "—"
    bios_version = "—"
    board_serial = "—"
    chassis_type = "—"
    privilege_mode = "unknown"
    smb_shares: List[str] = []

    for line in lines:
        if line.startswith("PRIV_MODE:"):
            privilege_mode = line.split(":", 1)[1].strip().lower() or "unknown"
        elif line.startswith("SMB_SHARE:"):
            share_name = line.split(":", 1)[1].strip()
            if share_name and share_name not in smb_shares:
                smb_shares.append(share_name)
        elif line.startswith("DMI_SYS_VENDOR:"):
            manufacturer = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DMI_BOARD_NAME:"):
            board_model = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DT_MODEL:"):
            dt_val = line.split(":", 1)[1].strip()
            if dt_val and board_model == "—":
                board_model = dt_val
        elif line.startswith("DMI_BOARD_VENDOR:"):
            board_vendor = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DMI_BIOS_VENDOR:"):
            bios_vendor = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DMI_BIOS_VERSION:"):
            bios_version = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DMI_BOARD_SERIAL:"):
            board_serial = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DMI_CHASSIS_TYPE:"):
            chassis_type = line.split(":", 1)[1].strip() or "—"

    load_avg = f"{load_1}, {load_5}, {load_15}"

    return {
        "hostname": hostname,
        "kernel": kernel,
        "architecture": arch,
        "uptime_seconds": uptime_sec,
        "uptime_human": _format_uptime(uptime_sec),
        "date_time": date_time,
        "timezone": timezone,
        "os_name": os_name,
        "platform_name": platform_name or os_name,
        "debian_version": debian_ver,
        "debian_codename": debian_codename,
        "omv_version": omv_ver,
        "omv_full_name": omv_full,
        "load_1": load_1,
        "load_5": load_5,
        "load_15": load_15,
        "load_average": load_avg,
        "manufacturer": manufacturer,
        "motherboard_model": board_model,
        "motherboard_vendor": board_vendor,
        "bios_vendor": bios_vendor,
        "bios_version": bios_version,
        "motherboard_serial": board_serial,
        "chassis_type": chassis_type,
        "privilege_mode": privilege_mode,
        "smb_shares": smb_shares,
    }


def _parse_cpu_section(text: str, sys_arch: str = "x86_64") -> Dict:
    global _LAST_CPU_STATS
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]

    model = "Unknown CPU"
    vendor = "Unknown"
    cores = 1
    sockets = 1
    threads = 1
    cur_freq = 0.0
    max_freq = 0.0
    min_freq = 0.0
    governor = "—"
    cache_l1 = "—"
    cache_l2 = "—"
    cache_l3 = "—"
    virtualization = "—"
    flag_avx = False
    flag_avx2 = False
    hyperthreading = False

    temperatures: List[float] = []
    core_freqs: List[float] = []
    stat_line = ""

    for line in lines:
        low = line.lower()
        if "model name" in low or low.startswith(("hardware:", "model:")):
            if ":" in line:
                cand = line.split(":", 1)[1].strip()
                if cand and (model == "Unknown CPU" or "model name" in low):
                    model = cand
        elif "vendor id" in low or "vendor_id" in low:
            if ":" in line:
                vendor = line.split(":", 1)[1].strip()
        elif low.startswith("cpu(s):"):
            try:
                threads = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif "core(s) per socket" in low:
            try:
                cores = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif low.startswith("socket(s):"):
            try:
                sockets = max(1, int(line.split(":", 1)[1].strip()))
            except ValueError:
                pass
        elif line.startswith("NPROC:"):
            try:
                np_val = int(line.split(":", 1)[1].strip())
                if np_val > 0 and threads == 1:
                    threads = np_val
                if np_val > 0 and cores == 1:
                    cores = np_val
            except ValueError:
                pass
        elif "l1d cache" in low or "l1i cache" in low:
            if ":" in line:
                cache_l1 = line.split(":", 1)[1].strip()
        elif "l2 cache" in low:
            if ":" in line:
                cache_l2 = line.split(":", 1)[1].strip()
        elif "l3 cache" in low:
            if ":" in line:
                cache_l3 = line.split(":", 1)[1].strip()
        elif "virtualization" in low:
            if ":" in line:
                virtualization = line.split(":", 1)[1].strip()
        elif low.startswith("flags"):
            flag_avx = bool(re.search(r"\bavx\b", low))
            flag_avx2 = bool(re.search(r"\bavx2\b", low))
            hyperthreading = bool(re.search(r"\bht\b", low))
        elif line.startswith("GOVERNOR:"):
            governor = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("FREQ_VAL:"):
            try:
                v = int(line.split(":", 1)[1].strip())
                if v > 1000:
                    core_freqs.append(round(v / 1000.0, 1))
            except ValueError:
                pass
        elif line.startswith("THERMAL_ZONE:"):
            try:
                tv = int(line.split(":", 1)[1].strip())
                if 1000 <= tv <= 150000:
                    temperatures.append(round(tv / 1000.0, 1))
            except ValueError:
                pass
        elif line.isdigit() and 1 <= int(line) < 512 and cores == 1:
            cores = int(line)
        elif line.startswith("cpu ") or line.startswith("cpu0 "):
            if not stat_line:
                stat_line = line

    for line in lines:
        if line.isdigit():
            val = int(line)
            if 20000 <= val <= 125000:
                temperatures.append(round(val / 1000.0, 1))
            elif val > 125000:
                mhz = round(val / 1000.0, 1)
                if max_freq == 0.0:
                    max_freq = mhz
                elif cur_freq == 0.0:
                    cur_freq = mhz
                elif min_freq == 0.0:
                    min_freq = mhz

    total_phys_cores = max(1, cores * sockets)
    if core_freqs and cur_freq == 0.0:
        cur_freq = round(sum(core_freqs) / len(core_freqs), 1)

    # Calculate CPU usage percentage with thread locking
    usage_pct = 0.0
    if stat_line:
        parts = stat_line.split()
        if len(parts) >= 5:
            try:
                vals = [float(x) for x in parts[1:]]
                idle = vals[3] + (vals[4] if len(vals) > 4 else 0.0)
                total = sum(vals)

                with _STATS_LOCK:
                    last_total = _LAST_CPU_STATS.get("total", 0.0)
                    last_idle = _LAST_CPU_STATS.get("idle", 0.0)

                    d_total = total - last_total
                    d_idle = idle - last_idle

                    if last_total > 0 and d_total > 0:
                        usage_pct = round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)
                    elif total > 0:
                        usage_pct = round(max(0.0, min(100.0, (1.0 - idle / total) * 100.0)), 1)

                    _LAST_CPU_STATS["total"] = total
                    _LAST_CPU_STATS["idle"] = idle
            except Exception:
                pass

    cpu_temp = max(temperatures) if temperatures else 0.0
    logical = max(threads, len(core_freqs) if core_freqs else total_phys_cores)

    return {
        "model": model,
        "vendor": vendor,
        "cores": total_phys_cores,
        "cores_physical": total_phys_cores,
        "threads": logical,
        "cores_logical": logical,
        "architecture": sys_arch,
        "frequency_mhz": cur_freq if cur_freq else max_freq,
        "cpu_current_freq_mhz": cur_freq,
        "cpu_max_freq_mhz": max_freq,
        "cpu_min_freq_mhz": min_freq,
        "freq": cur_freq if cur_freq else max_freq,
        "governor": governor,
        "cache_l1": cache_l1,
        "cache_l2": cache_l2,
        "cache_l3": cache_l3,
        "virtualization": virtualization,
        "flag_avx": flag_avx,
        "flag_avx2": flag_avx2,
        "hyperthreading": hyperthreading,
        "core_frequencies": core_freqs,
        "temperature_c": cpu_temp,
        "usage_percent": usage_pct,
        "load_average": "0.00, 0.00, 0.00",
    }


def _parse_ram_section(text: str) -> Dict:
    mem: Dict[str, int] = {}
    zram_info = "—"
    compression_enabled = False

    for line in text.strip().splitlines():
        if line.startswith("ZRAM_INFO:"):
            val = line.split(":", 1)[1].strip()
            if val:
                zram_info = val
                compression_enabled = True
            continue
        if ":" in line:
            parts = line.split(":", 1)
            k = parts[0].strip()
            v_tokens = parts[1].strip().split()
            if v_tokens and v_tokens[0].isdigit():
                mem[k] = int(v_tokens[0]) * 1024  # convert kB to bytes

    total = mem.get("MemTotal", 0)
    free = mem.get("MemFree", 0)
    avail = mem.get("MemAvailable", free)
    cached = mem.get("Cached", 0)
    buffers = mem.get("Buffers", 0)
    used = max(0, total - avail) if total else 0

    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)

    shared = mem.get("Shmem", 0)
    slab = mem.get("Slab", 0)
    dirty = mem.get("Dirty", 0)
    writeback = mem.get("Writeback", 0)

    huge_total = mem.get("HugePages_Total", 0)
    huge_free = mem.get("HugePages_Free", 0)
    huge_size = mem.get("Hugepagesize", 0)

    percent = round((used / total * 100.0), 1) if total > 0 else 0.0

    return {
        "total_bytes": total,
        "used_bytes": used,
        "free_bytes": free,
        "available_bytes": avail,
        "cached_bytes": cached,
        "buffers_bytes": buffers,
        "shared_bytes": shared,
        "slab_bytes": slab,
        "dirty_bytes": dirty,
        "writeback_bytes": writeback,
        "swap_total_bytes": swap_total,
        "swap_used_bytes": swap_used,
        "swap_free_bytes": swap_free,
        "hugepages_total": huge_total,
        "hugepages_free": huge_free,
        "hugepages_size_bytes": huge_size,
        "compression_enabled": compression_enabled,
        "zram_info": zram_info,
        "percent": percent,
    }


def _parse_net_section(text: str, sys_hostname: str = "unknown") -> Dict:
    global _LAST_NET_STATS
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]

    iface = "eth0"
    ip_addr = "—"
    ipv6_addr = "—"
    mac = "—"
    permanent_mac = "—"
    speed_mbps = 0
    mtu = 1500
    duplex = "—"
    operstate = "down"
    rx_bytes = 0
    tx_bytes = 0
    gateway = "—"
    gateway_v6 = "—"
    dns_servers: List[str] = []
    secondary_interfaces: List[Dict] = []

    for line in lines:
        if line.startswith("IFACE:"):
            iface = line.split(":", 1)[1].strip() or "eth0"
        elif line.startswith("IPV6:"):
            ipv6_addr = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("GW6:"):
            gateway_v6 = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("DNS:"):
            dns_val = line.split(":", 1)[1].strip()
            if dns_val:
                dns_servers.append(dns_val)
        elif line.startswith("PERM_MAC:"):
            val = line.split(":", 1)[1].strip().upper()
            if val:
                permanent_mac = val
        elif line.startswith("MTU:"):
            try:
                mtu = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("DUPLEX:"):
            duplex = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("STATE:"):
            operstate = line.split(":", 1)[1].strip() or "down"
        elif line.startswith("RX_BYTES:"):
            try:
                rx_bytes = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("TX_BYTES:"):
            try:
                tx_bytes = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("SPEED:"):
            try:
                val = int(line.split(":", 1)[1].strip())
                if val > 0:
                    speed_mbps = val
            except ValueError:
                pass
        elif line.startswith("IP4:"):
            val = line.split(":", 1)[1].strip()
            if val and ip_addr == "—":
                ip_addr = val
        elif line.startswith("GW4:"):
            val = line.split(":", 1)[1].strip()
            if val:
                gateway = val
        elif line.startswith("SEC_IFACE:"):
            parts = line.split(":", 1)[1].strip().split("|")
            if len(parts) >= 3:
                secondary_interfaces.append({
                    "interface": parts[0],
                    "status": parts[1],
                    "ip": parts[2].split("/")[0],
                })
        elif re.match(r"^\d+\.\d+\.\d+\.\d+$", line):
            if ip_addr == "—":
                ip_addr = line
            elif gateway == "—":
                gateway = line
        elif re.match(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$", line):
            mac = line.upper()
        elif line.isdigit():
            val = int(line)
            if val < 100000 and speed_mbps == 0:
                speed_mbps = val
            elif rx_bytes == 0:
                rx_bytes = val
            elif tx_bytes == 0:
                tx_bytes = val

    now = time.monotonic()
    down_bps = 0.0
    up_bps = 0.0

    with _STATS_LOCK:
        last_time = float(_LAST_NET_STATS.get("time", 0.0) or 0.0)
        last_rx = float(_LAST_NET_STATS.get("rx", 0.0) or 0.0)
        last_tx = float(_LAST_NET_STATS.get("tx", 0.0) or 0.0)
        last_iface = str(_LAST_NET_STATS.get("iface", "") or "")

        if last_time > 0 and now > last_time and (not last_iface or last_iface == iface):
            dt = now - last_time
            d_rx = rx_bytes - last_rx
            d_tx = tx_bytes - last_tx
            if d_rx >= 0 and dt > 0:
                down_bps = d_rx / dt
            if d_tx >= 0 and dt > 0:
                up_bps = d_tx / dt

        _LAST_NET_STATS["time"] = now
        _LAST_NET_STATS["rx"] = float(rx_bytes)
        _LAST_NET_STATS["tx"] = float(tx_bytes)
        _LAST_NET_STATS["iface"] = iface

    down_mbs = round(down_bps / (1024.0 * 1024.0), 3)
    up_mbs = round(up_bps / (1024.0 * 1024.0), 3)

    return {
        "interface": iface,
        "ip": ip_addr,
        "ipv6": ipv6_addr,
        "mac": mac,
        "mac_address": mac,
        "permanent_mac": permanent_mac if permanent_mac != "—" else mac,
        "hostname": sys_hostname,
        "gateway": gateway,
        "ipv6_gateway": gateway_v6,
        "dns_servers": dns_servers,
        "speed_mbps": speed_mbps,
        "mtu": mtu,
        "duplex": duplex,
        "link_status": operstate,
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "rx_human": format_bytes(rx_bytes),
        "tx_human": format_bytes(tx_bytes),
        "download_bps": round(down_bps, 1),
        "upload_bps": round(up_bps, 1),
        "download_human": format_speed_bps(down_bps),
        "upload_human": format_speed_bps(up_bps),
        "download_mbs": down_mbs,
        "upload_mbs": up_mbs,
        "download_mbps": down_mbs,
        "upload_mbps": up_mbs,
        "secondary_interfaces": secondary_interfaces,
        "active": operstate == "up",
    }


def _parse_fs_section(text: str, inodes_text: str = "", mounts_text: str = "") -> List[Dict]:
    inode_map: Dict[str, Dict] = {}
    for line in inodes_text.strip().splitlines():
        if line.startswith("Filesystem") or not line.strip():
            continue
        cols = line.split()
        if len(cols) >= 7:
            try:
                mp_ino = " ".join(cols[6:])
                inode_map[mp_ino] = {
                    "total": int(cols[2]),
                    "used": int(cols[3]),
                    "free": int(cols[4]),
                    "percent": float(cols[5].rstrip("%")) if cols[5].rstrip("%").replace(".", "", 1).isdigit() else 0.0,
                }
            except (ValueError, IndexError):
                pass
        elif len(cols) >= 6:
            try:
                mp_ino = " ".join(cols[5:])
                inode_map[mp_ino] = {
                    "total": int(cols[1]),
                    "used": int(cols[2]),
                    "free": int(cols[3]),
                    "percent": float(cols[4].rstrip("%")) if cols[4].rstrip("%").replace(".", "", 1).isdigit() else 0.0,
                }
            except (ValueError, IndexError):
                pass

    mount_opts_map: Dict[str, str] = {}
    for line in mounts_text.strip().splitlines():
        cols = line.split()
        if len(cols) >= 4:
            mount_opts_map[cols[1].replace("\\040", " ")] = cols[3]

    filesystems: List[Dict] = []
    lines = text.strip().splitlines()
    for line in lines:
        if line.startswith("Filesystem") or not line.strip():
            continue
        cols = line.split()
        if len(cols) >= 7 and cols[2].isdigit() and cols[3].isdigit() and cols[4].isdigit():
            try:
                fs_name = cols[0]
                fs_type = cols[1]
                size = int(cols[2])
                used = int(cols[3])
                free = int(cols[4])
                pct_str = cols[5].rstrip("%")
                pct = float(pct_str) if pct_str.replace(".", "", 1).isdigit() else 0.0
                mount_pt = " ".join(cols[6:])

                ino = inode_map.get(mount_pt, {"total": 0, "used": 0, "free": 0, "percent": 0.0})
                opts = mount_opts_map.get(mount_pt, "rw")

                filesystems.append({
                    "filesystem": fs_name,
                    "type": fs_type,
                    "size_bytes": size,
                    "used_bytes": used,
                    "free_bytes": free,
                    "percent": pct,
                    "mount": mount_pt,
                    "mount_options": opts,
                    "inodes_total": ino["total"],
                    "inodes_used": ino["used"],
                    "inodes_free": ino["free"],
                    "inodes_percent": ino["percent"],
                    "uuid": "—",
                    "label": "—",
                })
            except (ValueError, IndexError):
                pass
        elif len(cols) >= 6 and cols[1].isdigit() and cols[2].isdigit() and cols[3].isdigit():
            # Fallback for POSIX/BusyBox `df -kP` (values in 1024-byte blocks, no Type column)
            try:
                fs_name = cols[0]
                size = int(cols[1]) * 1024
                used = int(cols[2]) * 1024
                free = int(cols[3]) * 1024
                pct_str = cols[4].rstrip("%")
                pct = float(pct_str) if pct_str.replace(".", "", 1).isdigit() else 0.0
                mount_pt = " ".join(cols[5:])
                ino = inode_map.get(mount_pt, {"total": 0, "used": 0, "free": 0, "percent": 0.0})
                opts = mount_opts_map.get(mount_pt, "rw")
                filesystems.append({
                    "filesystem": fs_name,
                    "type": "—",
                    "size_bytes": size,
                    "used_bytes": used,
                    "free_bytes": free,
                    "percent": pct,
                    "mount": mount_pt,
                    "mount_options": opts,
                    "inodes_total": ino["total"],
                    "inodes_used": ino["used"],
                    "inodes_free": ino["free"],
                    "inodes_percent": ino["percent"],
                    "uuid": "—",
                    "label": "—",
                })
            except (ValueError, IndexError):
                pass
    return filesystems


def _parse_raid_section(text: str) -> Dict:
    lines = text.strip().splitlines()
    md_lines = [l for l in lines if re.match(r"^md\d+\s*:", l)]
    if not md_lines:
        return {
            "configured": False,
            "status": "Sem RAID",
            "level": "N/A",
            "type": "Sem RAID",
            "devices_count": 0,
            "disks": 0,
            "health": "N/A",
            "sync_percent": None,
            "devices": "Nenhum",
            "uuid": "—",
            "chunk_size": "—",
            "bitmap": "—",
            "events": 0,
            "metadata": "—",
            "disk_states": [],
            "rebuilding_disks": [],
            "failed_disks": [],
            "sync_time_remaining": "—",
            "arrays_count": 0,
        }

    levels: List[str] = []
    devs: List[str] = []
    failed_disks: List[str] = []
    rebuilding_disks: List[str] = []
    any_inactive = False
    degraded = False

    for md_l in md_lines:
        m_level = re.search(r"(raid\d+|linear|multipath)", md_l, re.I)
        lvl = m_level.group(1).upper() if m_level else "RAID"
        if lvl not in levels:
            levels.append(lvl)
        if "inactive" in md_l.lower() or "active" not in md_l.lower():
            any_inactive = True
        for dev_name, dev_flag in re.findall(r"([a-zA-Z0-9_-]+)\[\d+\](\([A-Z]\))?", md_l):
            if dev_name not in devs:
                devs.append(dev_name)
            if dev_flag == "(F)" and dev_name not in failed_disks:
                failed_disks.append(dev_name)
                degraded = True

    sync_pct = None
    time_rem = "—"
    for l in lines:
        m_state = re.search(r"\[(\d+)/(\d+)\]\s*\[([U_]+)\]", l)
        if m_state:
            expected_n = int(m_state.group(1))
            active_n = int(m_state.group(2))
            bitmap_u = m_state.group(3)
            if active_n < expected_n or "_" in bitmap_u:
                degraded = True
        m_sync = re.search(r"(?:recovery|resync|reshape)\s*=\s*(\d+(?:\.\d+)?)%", l, re.I)
        if not m_sync:
            m_sync = re.search(r"(\d+\.\d+)%", l)
        if m_sync:
            sync_pct = float(m_sync.group(1))
            m_time = re.search(r"finish=([\d\.]+min)", l)
            if m_time:
                time_rem = m_time.group(1)

    level = ", ".join(levels) if levels else "RAID"
    if any_inactive:
        status = "Inativo"
        health = "🔴 Inativo"
    elif degraded and sync_pct is not None:
        status = f"Degradado · Reconstruindo ({sync_pct:.1f}%)"
        health = "🔴 Degradado"
    elif degraded or failed_disks:
        status = "Degradado"
        health = "🔴 Degradado"
    elif sync_pct is not None:
        status = f"Sincronizando ({sync_pct:.1f}%)"
        health = "🟡 Reconstruindo"
    else:
        status = "Ativo"
        health = "🟢 Saudável"

    uuid = "—"
    chunk_size = "—"
    bitmap = "—"
    events = 0
    metadata = "—"

    for l in lines:
        if "UUID :" in l or "UUID=" in l:
            sep = "UUID :" if "UUID :" in l else "UUID="
            uuid = l.split(sep, 1)[1].strip().split()[0]
        elif "Chunk Size :" in l:
            chunk_size = l.split(":", 1)[1].strip()
        elif "Bitmap :" in l:
            bitmap = l.split(":", 1)[1].strip()
        elif "Events :" in l:
            try:
                events = int(l.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif "Version :" in l or "Metadata :" in l:
            metadata = l.split(":", 1)[1].strip()

    return {
        "configured": True,
        "status": status,
        "level": level,
        "type": level,
        "devices_count": len(devs),
        "disks": len(devs),
        "health": health,
        "sync_percent": sync_pct,
        "devices": ", ".join(devs) if devs else "Desconhecido",
        "uuid": uuid,
        "chunk_size": chunk_size,
        "bitmap": bitmap,
        "events": events,
        "metadata": metadata,
        "disk_states": devs,
        "rebuilding_disks": rebuilding_disks,
        "failed_disks": failed_disks,
        "sync_time_remaining": time_rem,
        "arrays_count": len(md_lines),
    }


def _parse_services_section(
    text: str,
    custom_services: Optional[List[str]] = None,
) -> Dict[str, bool]:
    """Parse ``<unit>=<state>`` lines into ``{display_name: is_active}``.

    Fixes the previous bug where any single ``active`` line marked every
    service as active.
    """
    unit_states: Dict[str, str] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or "=" not in line:
            continue
        unit, state = line.split("=", 1)
        unit_states[unit.strip()] = state.strip().lower()

    res: Dict[str, bool] = {}
    for display_name, units in MONITORED_SERVICES.items():
        res[display_name] = any(unit_states.get(u) == "active" for u in units)

    for extra in custom_services or []:
        cleaned = extra.strip()
        if cleaned and _UNIT_NAME_SAFE_RE.match(cleaned) and cleaned not in res:
            res[cleaned] = unit_states.get(cleaned) == "active"

    return res


def _parse_disks_and_smart(
    lsblk_text: str,
    smart_text: str,
    fs_list: List[Dict],
    storage_health: Optional[Dict[str, Any]] = None,
) -> List[Dict]:
    disks: List[Dict] = []
    disk_raw_map: Dict[str, Dict] = {}

    for line in lsblk_text.strip().splitlines():
        fields = dict(re.findall(r'(\w+)="([^"]*)"', line))
        if not fields:
            continue
        dev_type = fields.get("TYPE", "")
        dev_name = fields.get("NAME", "")
        if dev_type == "disk" and not dev_name.startswith(("loop", "ram", "zram", "sr")):
            disk_raw_map[f"/dev/{dev_name}"] = fields

    smart_map: Dict[str, Dict] = {}
    current_dev = ""
    current_smart_lines: List[str] = []

    for line in smart_text.strip().splitlines():
        if line.startswith("===DISK:"):
            if current_dev and current_smart_lines:
                smart_map[current_dev] = _parse_single_smart("\n".join(current_smart_lines))
            current_dev = line.split(":", 1)[1].strip("=").strip()
            current_smart_lines = []
        elif current_dev:
            current_smart_lines.append(line)

    if current_dev and current_smart_lines:
        smart_map[current_dev] = _parse_single_smart("\n".join(current_smart_lines))

    health_info = storage_health or {}
    kernel_err_by_dev: Dict[str, Dict[str, Any]] = {}
    for entry in health_info.get("kernel_io_errors", []) or []:
        edev = str(entry.get("device", "")).strip()
        if edev.startswith("/dev/"):
            kernel_err_by_dev[edev] = entry

    ro_by_dev: Dict[str, Dict[str, Any]] = {}
    for ro_entry in health_info.get("readonly_mounts", []) or []:
        rdev = str(ro_entry.get("device", "")).strip()
        if rdev.startswith("/dev/"):
            base_dev = _normalize_base_block_device(rdev)
            if base_dev:
                prev = ro_by_dev.get(base_dev)
                # Prioritize unexpected (non-intentional) read-only drops
                if prev is None or (prev.get("intentional", False) and not ro_entry.get("intentional", False)):
                    ro_by_dev[base_dev] = ro_entry

    for dev_path, fields in disk_raw_map.items():
        smart = dict(smart_map.get(dev_path, _default_smart()))

        size = 0
        try:
            size = int(fields.get("SIZE", "0"))
        except ValueError:
            pass

        model = fields.get("MODEL", "").strip()
        serial = fields.get("SERIAL", "").strip()
        vendor = fields.get("VENDOR", "").strip()
        tran = fields.get("TRAN", "").strip().upper()
        rota = fields.get("ROTA", "1")
        wwn = fields.get("WWN", "").strip()
        uuid = fields.get("UUID", "").strip()
        alignment = fields.get("ALIGNMENT", "0").strip()
        removable = fields.get("RM", "0").strip() == "1"

        if tran == "NVME" or rota == "0" or "SSD" in model.upper():
            disk_type = "SSD"
            rotation = "Solid State Device"
            rpm = "SSD"
        else:
            disk_type = "HDD"
            rotation = "Rotating Hard Disk"
            rpm = smart.get("rpm", "7200 RPM")

        used = 0
        free = 0
        mount = ""
        partition = ""
        fs_type = fields.get("FSTYPE", "")

        for fs in fs_list:
            if _normalize_base_block_device(fs["filesystem"]) == dev_path:
                used += fs["used_bytes"]
                free += fs["free_bytes"]
                if not mount:
                    mount = fs["mount"]
                    partition = fs["filesystem"]
                    fs_type = fs["type"]
                    fs["uuid"] = uuid or fs["uuid"]

        k_err = kernel_err_by_dev.get(dev_path)
        kernel_io_errors = int(k_err.get("count", 0)) if k_err else 0
        kernel_io_kinds = list(k_err.get("kinds", [])) if k_err else []
        kernel_io_summary = ", ".join(kernel_io_kinds) if kernel_io_kinds else ""

        ro_info = ro_by_dev.get(dev_path)
        mount_readonly = bool(ro_info)
        mount_readonly_unexpected = bool(ro_info and not ro_info.get("intentional", False))

        smart["kernel_io_errors"] = kernel_io_errors
        smart["kernel_io_summary"] = kernel_io_summary
        smart["mount_readonly"] = mount_readonly
        smart["mount_readonly_unexpected"] = mount_readonly_unexpected

        status_level, status_smart = _evaluate_disk_status(smart)
        status_reason = _build_disk_status_reason(smart)
        lifespan = estimate_disk_lifespan(smart, disk_type=disk_type)

        if mount:
            mount_status = "Somente-leitura" if mount_readonly else "Montado"
        else:
            mount_status = "Não montado"

        disks.append({
            "device": dev_path,
            "partition": partition or "—",
            "type": disk_type,
            "mount": mount or "—",
            "mount_status": mount_status,
            "mount_readonly": mount_readonly,
            "mount_readonly_unexpected": mount_readonly_unexpected,
            "filesystem": fs_type or "—",
            "model": smart["model"] if smart["model"] != "—" else (model or "—"),
            "serial": smart["serial"] if smart["serial"] != "—" else (serial or "—"),
            "vendor": vendor or "—",
            "firmware": smart.get("firmware", "—"),
            "transport": tran or "SATA",
            "wwn": wwn or "—",
            "uuid": uuid or "—",
            "rotation": rotation,
            "rpm": rpm,
            "alignment": alignment,
            "removable": removable,
            "size_bytes": size,
            "used_bytes": used,
            "free_bytes": free if size > 0 else 0,
            "temperature_c": smart["temperature_c"],
            "health": smart["health"],
            "power_on_hours": smart["power_on_hours"],
            "formatted_hours": _format_uptime(smart["power_on_hours"] * 3600),
            "age_human": lifespan["age_human"],
            "estimated_remaining_hours": lifespan["remaining_hours"],
            "estimated_life_short": lifespan["remaining_short"],
            "estimated_life_human": lifespan["remaining_human"],
            "estimated_life_level": lifespan["life_level"],
            "estimated_life_note": lifespan["confidence_note"],
            "power_cycle_count": smart["power_cycle_count"],
            "reallocated_sectors": smart["reallocated_sectors"],
            "pending_sectors": smart["pending_sectors"],
            "offline_uncorrectable": smart["offline_uncorrectable"],
            "ata_error_count": smart["ata_error_count"],
            "udma_crc_errors": smart["udma_crc_errors"],
            "nvme_media_errors": smart["nvme_media_errors"],
            "smart_device_fault": smart["smart_device_fault"],
            "reported_uncorrect": smart["reported_uncorrect"],
            "command_timeout": smart["command_timeout"],
            "spin_retry_count": smart["spin_retry_count"],
            "calibration_retry_count": smart["calibration_retry_count"],
            "end_to_end_error": smart["end_to_end_error"],
            "reallocated_event_count": smart["reallocated_event_count"],
            "multi_zone_errors": smart["multi_zone_errors"],
            "load_cycle_count": smart["load_cycle_count"],
            "unsafe_shutdown_count": smart["unsafe_shutdown_count"],
            "smart_failing_attrs": list(smart.get("smart_failing_attrs", [])),
            "nvme_critical_warning": smart["nvme_critical_warning"],
            "nvme_available_spare": smart["nvme_available_spare"],
            "nvme_spare_threshold": smart["nvme_spare_threshold"],
            "nvme_error_log_entries": smart["nvme_error_log_entries"],
            "kernel_io_errors": kernel_io_errors,
            "kernel_io_summary": kernel_io_summary,
            "ssd_wear_level": smart["ssd_wear_level"],
            "ssd_life_remaining": smart["ssd_life_remaining"],
            "total_host_reads_gb": smart["total_host_reads_gb"],
            "total_host_writes_gb": smart["total_host_writes_gb"],
            "tbw": smart["tbw"],
            "smart_tests_count": smart["smart_tests_count"],
            "smart_last_test": smart["smart_last_test"],
            "status_level": status_level,
            "status_smart": status_smart,
            "status_reason": status_reason,
        })

    disks.sort(key=lambda d: d["device"])
    return disks


def _normalize_base_block_device(dev: str) -> str:
    """Normalize partition paths like ``/dev/sdb1`` or ``/dev/nvme0n1p2`` to base disk."""
    raw = (dev or "").strip()
    if not raw:
        return ""
    if not raw.startswith("/dev/"):
        raw = f"/dev/{raw}"
    m_nvme = re.match(r"^(/dev/(?:nvme\d+n\d+|mmcblk\d+))(?:p\d+)?$", raw)
    if m_nvme:
        return m_nvme.group(1)
    m_sd = re.match(r"^(/dev/(?:sd[a-z]+|vd[a-z]+|hd[a-z]+|xvd[a-z]+))\d*$", raw)
    if m_sd:
        return m_sd.group(1)
    return raw


_VIRTUAL_FSTYPES = frozenset({
    "swap", "tmpfs", "devtmpfs", "proc", "sysfs", "devpts", "cgroup", "cgroup2",
    "pstore", "securityfs", "debugfs", "tracefs", "configfs", "fusectl",
    "hugetlbfs", "mqueue", "iso9660", "udf", "none", "ignore", "autofs",
    "efivarfs", "binfmt_misc", "squashfs", "overlay", "erofs", "cramfs",
})


def _parse_storage_health(disk_health_text: str, mounts_text: str = "") -> Dict[str, Any]:
    """Parse kernel I/O errors (dmesg), fstab missing mounts, unexpected read-only mounts,
    and failed systemd fsck/mount units without ever touching sleeping disks."""
    result: Dict[str, Any] = {
        "kernel_io_errors": [],
        "readonly_mounts": [],
        "missing_mounts": [],
        "failed_fsck_units": [],
    }
    if not disk_health_text and not mounts_text:
        return result

    dmesg_part = disk_health_text or ""
    fstab_part = ""
    failed_part = ""
    if "---FSTAB---" in dmesg_part:
        dmesg_part, rest = dmesg_part.split("---FSTAB---", 1)
        if "---FAILED_FSCK---" in rest:
            fstab_part, failed_part = rest.split("---FAILED_FSCK---", 1)
        else:
            fstab_part = rest
    elif "---FAILED_FSCK---" in dmesg_part:
        dmesg_part, failed_part = dmesg_part.split("---FAILED_FSCK---", 1)

    # 1. Kernel I/O & ATA errors from dmesg
    err_buckets: Dict[str, Dict[str, Any]] = {}
    for raw_line in dmesg_part.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()

        # Identify target device (/dev/sdX, /dev/nvmeXnY) or ATA port (ataX)
        dev_key = ""
        m_blk = re.search(
            r"(?:\bdev\s+|\bdevice\s+|\[)(sd[a-z]+\d*|nvme\d+n\d+(?:p\d+)?|vd[a-z]+\d*|mmcblk\d+(?:p\d+)?)",
            line,
        )
        if m_blk:
            dev_key = _normalize_base_block_device(m_blk.group(1))
        else:
            m_ata = re.search(r"\b(ata\d+)(?:\.\d+)?:", line)
            if m_ata:
                dev_key = m_ata.group(1)
            else:
                dev_key = "kernel"

        bucket = err_buckets.setdefault(
            dev_key,
            {"device": dev_key, "count": 0, "kinds": [], "sample": "", "critical": True},
        )

        # Classify error types
        detected_kinds: List[str] = []
        is_event_line = False
        if "device fault" in low or ("status:" in low and " df " in f" {low} "):
            detected_kinds.append("Device Fault")
            is_event_line = True
        if "internal target failure" in low:
            detected_kinds.append("Internal target failure")
            is_event_line = True
        if "unrecovered read error" in low or "medium error" in low or re.search(r"error:\s*\{[^}]*\bunc\b", low):
            detected_kinds.append("UNC (setor ilegível)")
            is_event_line = True
        if re.search(r"error:\s*\{[^}]*\bidnf\b", low):
            detected_kinds.append("IDNF (erro de escrita/setor)")
            is_event_line = True
        if re.search(r"error:\s*\{[^}]*\babrt\b", low):
            detected_kinds.append("ABRT")
        if "failed command:" in low:
            m_cmd = re.search(r"failed command:\s*([A-Z0-9 _-]+)", line)
            if m_cmd:
                detected_kinds.append(m_cmd.group(1).strip())
            is_event_line = True
        if "i/o error" in low or "buffer i/o error" in low:
            detected_kinds.append("I/O error")
            is_event_line = True
        if "ext4-fs error" in low or "btrfs error" in low or ("xfs" in low and "error" in low):
            detected_kinds.append("Erro de filesystem")
            is_event_line = True
        if "remounting filesystem read-only" in low:
            detected_kinds.append("Remount somente-leitura")
            is_event_line = True
        if any(p in low for p in ("hard resetting link", "softreset failed", "comreset failed", "link is slow to respond")):
            detected_kinds.append("Reset/instabilidade link SATA")
            is_event_line = True
        if "action 0x6 frozen" in low or ("ata" in low and "frozen" in low):
            detected_kinds.append("Link SATA congelado")
            is_event_line = True
        if "did_bad_target" in low or "offlining " in low:
            detected_kinds.append("Disco expulso do barramento")
            is_event_line = True

        for k in detected_kinds:
            if k not in bucket["kinds"]:
                bucket["kinds"].append(k)
        if is_event_line:
            bucket["count"] += 1
        if not bucket["sample"] or "failed command:" in low or "i/o error" in low:
            bucket["sample"] = line[:180]

    for bucket in err_buckets.values():
        if bucket["count"] == 0:
            bucket["count"] = 1
        result["kernel_io_errors"].append(bucket)
    result["kernel_io_errors"].sort(key=lambda e: e["device"])

    # 2. Parse /proc/mounts
    active_mounts: Dict[str, Dict[str, Any]] = {}
    for raw_line in (mounts_text or "").splitlines():
        cols = raw_line.split()
        if len(cols) >= 4:
            dev_col, mp_col, fstype_col, opts_col = cols[0], cols[1], cols[2], cols[3]
            # Decode \040 (spaces) in /proc/mounts mount points
            mp_decoded = mp_col.replace("\\040", " ")
            active_mounts[mp_decoded] = {
                "device": dev_col,
                "mount": mp_decoded,
                "fstype": fstype_col,
                "options": set(opts_col.split(",")),
            }

    # 3. Parse /etc/fstab
    fstab_mounts: Dict[str, Dict[str, Any]] = {}
    for raw_line in fstab_part.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        cols = line.split()
        if len(cols) < 4:
            continue
        fsname, mp, fstype, opts_str = cols[0], cols[1].replace("\\040", " "), cols[2], cols[3]
        opts_set = set(opts_str.split(","))
        fstab_mounts[mp] = {
            "fsname": fsname,
            "mount": mp,
            "fstype": fstype,
            "options": opts_set,
        }

        if not active_mounts:
            continue
        if fstype.lower() in _VIRTUAL_FSTYPES or not mp.startswith("/"):
            continue
        if "noauto" in opts_set or "x-systemd.automount" in opts_set:
            continue
        if mp not in active_mounts:
            result["missing_mounts"].append({
                "fsname": fsname,
                "mount": mp,
                "fstype": fstype,
            })

    # 4. Detect read-only block-device mounts (distinguishing intentional fstab ro vs crash drop)
    for mp, info in active_mounts.items():
        dev = info["device"]
        fstype = info["fstype"].lower()
        if not dev.startswith("/dev/") or fstype in _VIRTUAL_FSTYPES:
            continue
        if "ro" in info["options"]:
            fstab_opts = fstab_mounts.get(mp, {}).get("options", set())
            intentional = "ro" in fstab_opts
            result["readonly_mounts"].append({
                "device": dev,
                "mount": mp,
                "fstype": info["fstype"],
                "intentional": intentional,
            })
    result["readonly_mounts"].sort(key=lambda e: e["mount"])

    # 5. Failed systemd fsck / mount units
    for raw_line in failed_part.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        unit = line.split()[0]
        if unit and unit not in result["failed_fsck_units"]:
            result["failed_fsck_units"].append(unit)

    return result


def _default_smart() -> Dict:
    return {
        "model": "—",
        "serial": "—",
        "firmware": "—",
        "health": "Unknown",
        "temperature_c": 0,
        "power_on_hours": 0,
        "power_cycle_count": "—",
        "reallocated_sectors": 0,
        "pending_sectors": 0,
        "offline_uncorrectable": 0,
        "ata_error_count": 0,
        "udma_crc_errors": 0,
        "nvme_media_errors": 0,
        "smart_device_fault": False,
        "reported_uncorrect": 0,
        "command_timeout": 0,
        "spin_retry_count": 0,
        "calibration_retry_count": 0,
        "end_to_end_error": 0,
        "reallocated_event_count": 0,
        "multi_zone_errors": 0,
        "load_cycle_count": 0,
        "unsafe_shutdown_count": 0,
        "smart_failing_attrs": [],
        "nvme_critical_warning": 0,
        "nvme_available_spare": None,
        "nvme_spare_threshold": None,
        "nvme_error_log_entries": 0,
        "ssd_wear_level": "—",
        "ssd_life_remaining": "—",
        "total_host_reads_gb": 0.0,
        "total_host_writes_gb": 0.0,
        "tbw": "—",
        "smart_tests_count": 0,
        "smart_last_test": "—",
        "rpm": "—",
    }


def format_hours_long(hours: float) -> str:
    """Format a duration in hours into PT-BR years, months, days, and hours."""
    total_h = max(0, int(round(float(hours or 0))))
    if total_h == 0:
        return "0 horas"

    years, rem = divmod(total_h, 8766)       # 365.25 * 24
    months, rem = divmod(rem, 730)           # ~30.42 * 24
    days, hrs = divmod(rem, 24)

    parts: List[str] = []
    if years:
        parts.append(f"{years} {'ano' if years == 1 else 'anos'}")
    if months:
        parts.append(f"{months} {'mês' if months == 1 else 'meses'}")
    if days:
        parts.append(f"{days} {'dia' if days == 1 else 'dias'}")
    if not years and not months and (hrs or not parts):
        parts.append(f"{hrs} {'hora' if hrs == 1 else 'horas'}")

    return ", ".join(parts) if parts else "0 horas"


def format_hours_compact(hours: float) -> str:
    """Compact duration string (e.g. '4a 3m', '8m 12d', '18d 6h', '14h') for table columns."""
    total_h = max(0, int(round(float(hours or 0))))
    if total_h == 0:
        return "0h"

    years, rem = divmod(total_h, 8766)
    months, rem = divmod(rem, 730)
    days, hrs = divmod(rem, 24)

    if years:
        return f"{years}a {months}m" if months else f"{years}a"
    if months:
        return f"{months}m {days}d" if days else f"{months}m"
    if days:
        return f"{days}d {hrs}h" if hrs else f"{days}d"
    return f"{hrs}h"


def estimate_disk_lifespan(smart: Dict, disk_type: str = "HDD") -> Dict[str, Any]:
    """Estimate remaining disk lifespan in hours/days/months/years from SMART health & age.

    Returns a dictionary with ``age_human``, ``remaining_hours``, ``remaining_short``,
    ``remaining_human``, ``life_level`` (green/yellow/red/muted), and ``confidence_note``.
    """
    hours = int(smart.get("power_on_hours", 0) or 0)
    age_human = format_hours_long(hours) if hours > 0 else "—"
    health = str(smart.get("health", "Unknown")).upper()
    note = (
        "Estimativa estatística baseada em atributos SMART, erros do kernel e horas de uso "
        "(referência média de 5 anos / 43.800 h para HDD ou taxa de desgaste flash para SSD). "
        "Não substitui backup."
    )

    # Detect non-thermal critical failure conditions
    failing_now = [a for a in (smart.get("smart_failing_attrs") or []) if "FAILING_NOW" in a]
    nvme_spare = smart.get("nvme_available_spare")
    nvme_spare_thr = smart.get("nvme_spare_threshold")
    nvme_spare_low = (
        nvme_spare is not None and nvme_spare_thr is not None and nvme_spare <= nvme_spare_thr
    )
    has_critical_failure = bool(
        health in ("FAILED", "CRITICAL")
        or smart.get("smart_device_fault", False)
        or (smart.get("kernel_io_errors", 0) or 0) > 0
        or smart.get("mount_readonly_unexpected", False)
        or (smart.get("nvme_media_errors", 0) or 0) > 0
        or (smart.get("nvme_critical_warning", 0) or 0) != 0
        or nvme_spare_low
        or (smart.get("reported_uncorrect", 0) or 0) > 0
        or (smart.get("spin_retry_count", 0) or 0) > 0
        or (smart.get("end_to_end_error", 0) or 0) > 0
        or (smart.get("pending_sectors", 0) or 0) > 0
        or (smart.get("offline_uncorrectable", 0) or 0) > 0
        or (smart.get("reallocated_sectors", 0) or 0) >= REALLOCATED_CRITICAL_THRESHOLD
        or (smart.get("ata_error_count", 0) or 0) >= ATA_ERROR_CRITICAL_THRESHOLD
        or (smart.get("multi_zone_errors", 0) or 0) >= MULTI_ZONE_CRITICAL_THRESHOLD
        or (smart.get("reallocated_event_count", 0) or 0) >= REALLOCATED_EVENT_CRITICAL_THRESHOLD
        or bool(failing_now)
    )

    if has_critical_failure:
        return {
            "age_human": age_human,
            "remaining_hours": 0,
            "remaining_short": "⚠️ Crítico (< 30d)",
            "remaining_human": "Fim de vida / risco imediato (< 30 dias — faça backup e substitua)",
            "life_level": "red",
            "confidence_note": note,
        }

    if health == "STANDBY" and hours == 0:
        return {
            "age_human": "—",
            "remaining_hours": None,
            "remaining_short": "💤 Standby",
            "remaining_human": "Disco em standby — aguardando leitura SMART ativa",
            "life_level": "muted",
            "confidence_note": note,
        }

    # Count attention-level degradation signals
    warning_signals = 0
    if (smart.get("reallocated_sectors", 0) or 0) > 0:
        warning_signals += 1
    if (smart.get("reallocated_event_count", 0) or 0) > 0:
        warning_signals += 1
    if (smart.get("ata_error_count", 0) or 0) > 0:
        warning_signals += 1
    if (smart.get("command_timeout", 0) or 0) > 0:
        warning_signals += 1
    if (smart.get("calibration_retry_count", 0) or 0) > 0:
        warning_signals += 1
    if (smart.get("multi_zone_errors", 0) or 0) > 0:
        warning_signals += 1
    if (smart.get("load_cycle_count", 0) or 0) >= LOAD_CYCLE_WARNING_THRESHOLD:
        warning_signals += 1
    if smart.get("smart_failing_attrs"):
        warning_signals += 1
    if (smart.get("temperature_c", 0) or 0) >= 48:
        warning_signals += 1

    # SSD / NVMe flash wear calculation when percentage remaining is available
    ssd_life_str = str(smart.get("ssd_life_remaining", "—") or "—").strip()
    m_ssd = re.match(r"^(\d+)%$", ssd_life_str)
    if m_ssd:
        pct_rem = max(0, min(100, int(m_ssd.group(1))))
        used_pct = 100 - pct_rem
        if pct_rem == 0:
            return {
                "age_human": age_human,
                "remaining_hours": 0,
                "remaining_short": "⚠️ Desgaste 100%",
                "remaining_human": "Vida útil da memória flash esgotada (0% restante — substitua o SSD)",
                "life_level": "red",
                "confidence_note": note,
            }
        if used_pct > 0 and hours >= 240:
            est_h = int(hours * (pct_rem / used_pct))
        else:
            est_h = int(SSD_DEFAULT_LIFE_HOURS * (pct_rem / 100.0))
        est_h = max(24, min(MAX_ESTIMATED_LIFE_HOURS, est_h))
        if warning_signals > 0:
            est_h = max(240, int(est_h * max(0.35, 1.0 - 0.2 * warning_signals)))
        lvl = "red" if pct_rem <= 10 or est_h < 720 else ("yellow" if pct_rem <= 20 or est_h < 4380 or warning_signals > 0 else "green")
        est_h_str = f"{est_h:,}".replace(",", ".")
        return {
            "age_human": age_human,
            "remaining_hours": est_h,
            "remaining_short": f"~{format_hours_compact(est_h)}",
            "remaining_human": f"~{format_hours_long(est_h)} (~{est_h_str} h) · {pct_rem}% vida flash restante",
            "life_level": lvl,
            "confidence_note": note,
        }

    # HDD (or SSD without wear indicator)
    if hours <= 0 and health not in ("PASSED", "OK"):
        return {
            "age_human": "—",
            "remaining_hours": None,
            "remaining_short": "—",
            "remaining_human": "Dados SMART insuficientes para estimar vida útil",
            "life_level": "muted",
            "confidence_note": note,
        }

    base_rem = max(0, HDD_EXPECTED_LIFE_HOURS - hours)
    if warning_signals > 0:
        if base_rem > 0:
            penalty = max(0.25, 1.0 - 0.25 * warning_signals)
            est_h = max(720, int(base_rem * penalty))
        else:
            est_h = 2160  # ~3 months caution window when > 5 years old AND degraded
        est_h_str = f"{est_h:,}".replace(",", ".")
        return {
            "age_human": age_human,
            "remaining_hours": est_h,
            "remaining_short": f"🟠 ~{format_hours_compact(est_h)}",
            "remaining_human": (
                f"~{format_hours_long(est_h)} (~{est_h_str} h) · Reduzida por alertas SMART — planeje backup/troca"
            ),
            "life_level": "yellow",
            "confidence_note": note,
        }

    if hours < HDD_EXPECTED_LIFE_HOURS:
        est_h = base_rem
        lvl = "yellow" if est_h < 4380 else "green"
        est_h_str = f"{est_h:,}".replace(",", ".")
        return {
            "age_human": age_human,
            "remaining_hours": est_h,
            "remaining_short": f"~{format_hours_compact(est_h)}",
            "remaining_human": (
                f"~{format_hours_long(est_h)} (~{est_h_str} h) · Base de 5 anos (43.830 h)"
            ),
            "life_level": lvl,
            "confidence_note": note,
        }

    # Healthy drive operating beyond typical 5-year benchmark
    return {
        "age_human": age_human,
        "remaining_hours": None,
        "remaining_short": "🟠 5a+ (Hora extra)",
        "remaining_human": f"Acima da vida típica de 5 anos (uso atual: {age_human}) — saudável, mantenha backup",
        "life_level": "yellow",
        "confidence_note": note,
    }


def _parse_single_smart(raw: str) -> Dict:
    smart = _default_smart()
    if not raw:
        return smart

    if "STANDBY" in raw.upper() and "SMART overall-health" not in raw:
        smart["health"] = "STANDBY"
        return smart

    m_model = re.search(r"(?:Device Model|Model Number):\s*(.+)", raw)
    if m_model:
        smart["model"] = m_model.group(1).strip()

    m_serial = re.search(r"Serial Number:\s*(.+)", raw)
    if m_serial:
        smart["serial"] = m_serial.group(1).strip()

    m_firmware = re.search(r"Firmware Version:\s*(.+)", raw)
    if m_firmware:
        smart["firmware"] = m_firmware.group(1).strip()

    m_health = (
        re.search(r"SMART overall-health self-assessment test result:\s*(\w+)", raw)
        or re.search(r"SMART Health Status:\s*(\w+)", raw)
    )
    if m_health:
        smart["health"] = m_health.group(1).strip()

    m_rpm = re.search(r"Rotation Rate:\s*(.+)", raw)
    if m_rpm:
        smart["rpm"] = m_rpm.group(1).strip()

    # Parse SATA SMART attribute table rows accurately using column 9 (RAW_VALUE).
    # Require hex FLAG in col 2 (0x....) and stop at SMART Error/Self-test logs so
    # ATA register dumps (e.g. "04 61 02 ... Device Fault;") are never misparsed as attributes.
    in_error_or_selftest = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith(("SMART Error Log", "SMART Extended Comprehensive Error Log", "SMART Self-test log")):
            in_error_or_selftest = True
            continue
        if in_error_or_selftest:
            continue
        cols = stripped.split()
        if len(cols) >= 10 and cols[0].isdigit() and cols[2].startswith("0x"):
            attr_id = int(cols[0])
            attr_name = cols[1].lower()
            when_failed = cols[8].strip()
            if when_failed and when_failed != "-":
                entry = f"{cols[1]} ({when_failed})"
                if entry not in smart["smart_failing_attrs"]:
                    smart["smart_failing_attrs"].append(entry)
            raw_token = cols[9].replace(",", "")
            m_num = re.match(r"^(\d+)", raw_token)
            if not m_num:
                continue
            raw_val = int(m_num.group(1))
            if (attr_id == 194 or (attr_id == 190 and "temp" in attr_name)) and 0 < raw_val <= 125:
                if smart["temperature_c"] == 0 or attr_id == 194:
                    smart["temperature_c"] = raw_val
            elif attr_id == 9:
                smart["power_on_hours"] = raw_val
            elif attr_id == 10:
                smart["spin_retry_count"] = raw_val
            elif attr_id == 11:
                smart["calibration_retry_count"] = raw_val
            elif attr_id == 12:
                smart["power_cycle_count"] = raw_val
            elif attr_id == 5:
                smart["reallocated_sectors"] = raw_val
            elif attr_id == 174 and smart["unsafe_shutdown_count"] == 0:
                smart["unsafe_shutdown_count"] = raw_val
            elif attr_id == 184:
                smart["end_to_end_error"] = raw_val
            elif attr_id == 187:
                smart["reported_uncorrect"] = raw_val
            elif attr_id == 188:
                # Seagate packs 3x 16-bit counters into 48-bit RAW_VALUE; lowest 16 bits is total count
                smart["command_timeout"] = (raw_val & 0xFFFF) if raw_val > 0xFFFF else raw_val
            elif attr_id == 192:
                smart["unsafe_shutdown_count"] = raw_val
            elif attr_id == 193:
                smart["load_cycle_count"] = raw_val
            elif attr_id == 196:
                smart["reallocated_event_count"] = raw_val
            elif attr_id == 197:
                smart["pending_sectors"] = raw_val
            elif attr_id == 198:
                smart["offline_uncorrectable"] = raw_val
            elif attr_id == 199:
                smart["udma_crc_errors"] = raw_val
            elif attr_id == 200:
                smart["multi_zone_errors"] = raw_val
            elif attr_id == 231 and ("life" in attr_name or "wear" in attr_name) and 0 <= raw_val <= 100:
                smart["ssd_life_remaining"] = f"{raw_val}%"
                smart["ssd_wear_level"] = f"{100 - raw_val}%"
            elif attr_id == 241 and smart["tbw"] == "—":
                smart["tbw"] = str(raw_val)

    # NVMe / non-tabular fallbacks
    if smart["temperature_c"] == 0:
        m_temp = re.search(r"Temperature:\s*(\d+)\s*Celsius", raw) or re.search(r"Temperature:\s*(\d+)", raw)
        if m_temp:
            try:
                smart["temperature_c"] = int(m_temp.group(1))
            except ValueError:
                pass

    if smart["power_on_hours"] == 0:
        m_hours = re.search(r"Power On Hours:\s*([\d,]+)", raw)
        if m_hours:
            try:
                smart["power_on_hours"] = int(m_hours.group(1).replace(",", ""))
            except ValueError:
                pass

    if smart["power_cycle_count"] == "—":
        m_cycles = re.search(r"Power Cycles:\s*([\d,]+)", raw)
        if m_cycles:
            try:
                smart["power_cycle_count"] = int(m_cycles.group(1).replace(",", ""))
            except ValueError:
                pass

    m_writes = re.search(r"Data Units Written:.*\[(.*?)\]", raw)
    if m_writes:
        smart["tbw"] = m_writes.group(1).strip()

    m_wear = re.search(r"Percentage Used:\s*(\d+)%", raw)
    if m_wear:
        try:
            used_pct = int(m_wear.group(1))
            smart["ssd_wear_level"] = f"{used_pct}%"
            smart["ssd_life_remaining"] = f"{max(0, 100 - used_pct)}%"
        except ValueError:
            pass

    # SMART ATA Error Log count (catches silent failures like WD Device Fault / IDNF when SMART still says PASSED)
    m_ata_err = re.search(r"ATA Error Count:\s*([\d,]+)", raw, re.IGNORECASE)
    if m_ata_err:
        try:
            smart["ata_error_count"] = int(m_ata_err.group(1).replace(",", ""))
        except ValueError:
            pass

    # NVMe Media and Data Integrity Errors & Critical Warnings
    m_nvme_media = re.search(r"Media and Data Integrity Errors:\s*([\d,]+)", raw, re.IGNORECASE)
    if m_nvme_media:
        try:
            smart["nvme_media_errors"] = int(m_nvme_media.group(1).replace(",", ""))
        except ValueError:
            pass

    m_nvme_cw = re.search(r"Critical Warning:\s*0x([0-9a-fA-F]+)", raw, re.IGNORECASE)
    if m_nvme_cw:
        try:
            smart["nvme_critical_warning"] = int(m_nvme_cw.group(1), 16)
        except ValueError:
            pass

    m_nvme_spare = re.search(r"Available Spare:\s*(\d+)%", raw, re.IGNORECASE)
    if m_nvme_spare:
        try:
            smart["nvme_available_spare"] = int(m_nvme_spare.group(1))
        except ValueError:
            pass

    m_nvme_spare_thr = re.search(r"Available Spare Threshold:\s*(\d+)%", raw, re.IGNORECASE)
    if m_nvme_spare_thr:
        try:
            smart["nvme_spare_threshold"] = int(m_nvme_spare_thr.group(1))
        except ValueError:
            pass

    m_nvme_errlog = re.search(r"Error Information Log Entries:\s*([\d,]+)", raw, re.IGNORECASE)
    if m_nvme_errlog:
        try:
            smart["nvme_error_log_entries"] = int(m_nvme_errlog.group(1).replace(",", ""))
        except ValueError:
            pass

    if smart["unsafe_shutdown_count"] == 0:
        m_nvme_unsafe = re.search(r"Unsafe Shutdowns:\s*([\d,]+)", raw, re.IGNORECASE)
        if m_nvme_unsafe:
            try:
                smart["unsafe_shutdown_count"] = int(m_nvme_unsafe.group(1).replace(",", ""))
            except ValueError:
                pass

    # Detect severe Device Fault / hardware error entries inside SMART error log
    if re.search(
        r"Device Fault|ATA_READ_LOG_EXT.*(?:hardware error|medium or hardware error)",
        raw,
        re.IGNORECASE,
    ):
        smart["smart_device_fault"] = True

    return smart


def _evaluate_disk_status(smart: Dict) -> Tuple[str, str]:
    health = str(smart.get("health", "Unknown")).upper()
    if health in ("FAILED", "CRITICAL"):
        return "red", "🔴 Falha SMART"

    pending = smart.get("pending_sectors", 0) or 0
    offline_unc = smart.get("offline_uncorrectable", 0) or 0
    reallocated = smart.get("reallocated_sectors", 0) or 0
    ata_errors = smart.get("ata_error_count", 0) or 0
    udma_crc = smart.get("udma_crc_errors", 0) or 0
    nvme_media = smart.get("nvme_media_errors", 0) or 0
    nvme_cw = smart.get("nvme_critical_warning", 0) or 0
    nvme_spare = smart.get("nvme_available_spare")
    nvme_spare_thr = smart.get("nvme_spare_threshold")
    nvme_spare_low = (
        nvme_spare is not None and nvme_spare_thr is not None and nvme_spare <= nvme_spare_thr
    )
    reported_unc = smart.get("reported_uncorrect", 0) or 0
    cmd_timeout = smart.get("command_timeout", 0) or 0
    spin_retry = smart.get("spin_retry_count", 0) or 0
    cal_retry = smart.get("calibration_retry_count", 0) or 0
    end_to_end = smart.get("end_to_end_error", 0) or 0
    realloc_events = smart.get("reallocated_event_count", 0) or 0
    multi_zone = smart.get("multi_zone_errors", 0) or 0
    load_cycles = smart.get("load_cycle_count", 0) or 0
    failing_attrs = list(smart.get("smart_failing_attrs") or [])
    failing_now = [a for a in failing_attrs if "FAILING_NOW" in a]
    device_fault = bool(smart.get("smart_device_fault", False))
    kernel_io = smart.get("kernel_io_errors", 0) or 0
    ro_unexpected = bool(smart.get("mount_readonly_unexpected", False))
    temp = smart.get("temperature_c", 0) or 0

    ssd_wear_pct = 0
    m_wear = re.match(r"^(\d+)%$", str(smart.get("ssd_wear_level", "—") or "—").strip())
    if m_wear:
        ssd_wear_pct = int(m_wear.group(1))

    # Critical (Red): immediate risk to disk integrity or stored data
    if device_fault:
        return "red", "🔴 Device Fault"
    if kernel_io > 0:
        return "red", f"🔴 Erro I/O ({kernel_io})"
    if ro_unexpected:
        return "red", "🔴 Somente-Leitura"
    if nvme_cw != 0:
        return "red", f"🔴 NVMe Crit. (0x{nvme_cw:02x})"
    if nvme_spare_low:
        return "red", f"🔴 NVMe Spare ({nvme_spare}%)"
    if nvme_media > 0:
        return "red", f"🔴 Erros Mídia ({nvme_media})"
    if failing_now:
        return "red", "🔴 Limite SMART"
    if reported_unc > 0:
        return "red", f"🔴 Incorr. SMART ({reported_unc})"
    if spin_retry > 0:
        return "red", f"🔴 Falha Motor ({spin_retry})"
    if end_to_end > 0:
        return "red", f"🔴 Erro Cache/IO ({end_to_end})"
    if pending > 0:
        return "red", f"🔴 Setores Pend. ({pending})"
    if offline_unc > 0:
        return "red", f"🔴 Setores Incorr. ({offline_unc})"
    if reallocated >= REALLOCATED_CRITICAL_THRESHOLD:
        return "red", f"🔴 Setores Realoc. ({reallocated})"
    if ata_errors >= ATA_ERROR_CRITICAL_THRESHOLD:
        return "red", f"🔴 Erros ATA ({ata_errors})"
    if cmd_timeout >= COMMAND_TIMEOUT_CRITICAL_THRESHOLD:
        return "red", f"🔴 Timeouts ({cmd_timeout})"
    if cal_retry >= CALIBRATION_RETRY_CRITICAL_THRESHOLD:
        return "red", f"🔴 Calibração ({cal_retry})"
    if multi_zone >= MULTI_ZONE_CRITICAL_THRESHOLD:
        return "red", f"🔴 Multi-Zone ({multi_zone})"
    if realloc_events >= REALLOCATED_EVENT_CRITICAL_THRESHOLD:
        return "red", f"🔴 Evt. Realoc. ({realloc_events})"
    if ssd_wear_pct >= NVME_WEAR_CRITICAL_THRESHOLD:
        return "red", f"🔴 Desgaste SSD ({ssd_wear_pct}%)"
    if temp and temp >= 50:
        return "red", f"🔴 Temp. Crítica ({temp}°C)"

    # Attention (Orange / yellow level): monitor without alarming as imminent failure
    if failing_attrs:
        return "yellow", "🟠 Hist. SMART"
    if reallocated > 0:
        return "yellow", f"🟠 Setores Realoc. ({reallocated})"
    if realloc_events > 0:
        return "yellow", f"🟠 Evt. Realoc. ({realloc_events})"
    if ata_errors > 0:
        return "yellow", f"🟠 Erros ATA ({ata_errors})"
    if cmd_timeout > 0:
        return "yellow", f"🟠 Timeouts ({cmd_timeout})"
    if cal_retry > 0:
        return "yellow", f"🟠 Calibração ({cal_retry})"
    if multi_zone > 0:
        return "yellow", f"🟠 Multi-Zone ({multi_zone})"
    if udma_crc > 0:
        return "yellow", f"🟠 Cabo SATA/CRC ({udma_crc})"
    if ssd_wear_pct >= NVME_WEAR_WARNING_THRESHOLD:
        return "yellow", f"🟠 Desgaste SSD ({ssd_wear_pct}%)"
    if load_cycles >= LOAD_CYCLE_WARNING_THRESHOLD:
        return "yellow", f"🟠 Ciclos Cabeç. ({load_cycles // 1000}k)"
    if temp and temp >= 45:
        return "yellow", f"🟠 Temp. Elevada ({temp}°C)"

    if health == "STANDBY":
        return "green", "💤 Standby"

    if health not in ("PASSED", "OK"):
        return "yellow", "🟡 SMART Indisp."

    return "green", "🟢 Saudável"


def _build_disk_status_reason(smart: Dict) -> str:
    """Return a clear, user-friendly explanation of the disk's health status."""
    reasons: List[str] = []
    health = str(smart.get("health", "Unknown")).upper()
    pending = smart.get("pending_sectors", 0) or 0
    reallocated = smart.get("reallocated_sectors", 0) or 0
    offline_unc = smart.get("offline_uncorrectable", 0) or 0
    ata_errors = smart.get("ata_error_count", 0) or 0
    udma_crc = smart.get("udma_crc_errors", 0) or 0
    nvme_media = smart.get("nvme_media_errors", 0) or 0
    nvme_cw = smart.get("nvme_critical_warning", 0) or 0
    nvme_spare = smart.get("nvme_available_spare")
    nvme_spare_thr = smart.get("nvme_spare_threshold")
    reported_unc = smart.get("reported_uncorrect", 0) or 0
    cmd_timeout = smart.get("command_timeout", 0) or 0
    spin_retry = smart.get("spin_retry_count", 0) or 0
    cal_retry = smart.get("calibration_retry_count", 0) or 0
    end_to_end = smart.get("end_to_end_error", 0) or 0
    realloc_events = smart.get("reallocated_event_count", 0) or 0
    multi_zone = smart.get("multi_zone_errors", 0) or 0
    load_cycles = smart.get("load_cycle_count", 0) or 0
    unsafe_shut = smart.get("unsafe_shutdown_count", 0) or 0
    failing_attrs = list(smart.get("smart_failing_attrs") or [])
    device_fault = bool(smart.get("smart_device_fault", False))
    kernel_io = smart.get("kernel_io_errors", 0) or 0
    kernel_summary = str(smart.get("kernel_io_summary", "") or "").strip()
    ro_unexpected = bool(smart.get("mount_readonly_unexpected", False))
    temp = smart.get("temperature_c", 0) or 0

    ssd_wear_pct = 0
    m_wear = re.match(r"^(\d+)%$", str(smart.get("ssd_wear_level", "—") or "—").strip())
    if m_wear:
        ssd_wear_pct = int(m_wear.group(1))

    if health in ("FAILED", "CRITICAL"):
        reasons.append("O teste geral SMART retornou FALHA — faça backup imediatamente.")
    if device_fault:
        reasons.append(
            "O log SMART registrou Device Fault (falha interna de hardware/controladora do disco) — "
            "risco iminente de perda de dados mesmo que o resumo SMART ainda indique PASSED."
        )
    if kernel_io > 0:
        detail = f" ({kernel_summary})" if kernel_summary else ""
        reasons.append(
            f"O kernel (dmesg) registrou {kernel_io} erro(s) de I/O/ATA neste disco{detail} — "
            "faça backup e verifique o disco/cabos imediatamente."
        )
    if ro_unexpected:
        reasons.append(
            "Partição deste disco caiu inesperadamente para modo somente-leitura (ro) — "
            "indício forte de erro de I/O ou corrupção no sistema de arquivos."
        )
    if nvme_cw != 0:
        reasons.append(
            f"NVMe Critical Warning ativo (0x{nvme_cw:02x}) — alerta crítico de hardware/mídia/temperatura no SSD."
        )
    if nvme_spare is not None and nvme_spare_thr is not None and nvme_spare <= nvme_spare_thr:
        reasons.append(
            f"Blocos reserva NVMe esgotados (Available Spare = {nvme_spare}% <= limite {nvme_spare_thr}%) — substitua o SSD."
        )
    if nvme_media > 0:
        reasons.append(
            f"{nvme_media} erro(s) de mídia/integridade NVMe (Media and Data Integrity Errors) — "
            "faça backup imediatamente."
        )
    if failing_attrs:
        reasons.append(
            f"Atributo(s) SMART cruzaram o limite do fabricante: {', '.join(failing_attrs)}."
        )
    if reported_unc > 0:
        reasons.append(
            f"{reported_unc} erro(s) incorrigível(is) reportado(s) (ID 187 Reported_Uncorrect) — "
            "um dos sinais mais fortes de falha física iminente de HD."
        )
    if spin_retry > 0:
        reasons.append(
            f"{spin_retry} tentativa(s) extra(s) de partida do motor (ID 10 Spin_Retry_Count) — "
            "indica desgaste mecânico no motor ou falta de energia na fonte."
        )
    if end_to_end > 0:
        reasons.append(
            f"{end_to_end} erro(s) de paridade interna/cache (ID 184 End-to-End_Error) — "
            "falha eletrônica na placa lógica ou cache do disco."
        )
    if pending > 0:
        reasons.append(
            f"{pending} setor(es) pendente(s) de realocação (Current_Pending_Sector = {pending}) — "
            "risco real de erro de leitura/dados."
        )
    if offline_unc > 0:
        reasons.append(
            f"{offline_unc} setor(es) incorrigível(is) (Offline_Uncorrectable = {offline_unc}) — "
            "risco elevado para os dados; faça backup."
        )
    if reallocated >= REALLOCATED_CRITICAL_THRESHOLD:
        reasons.append(
            f"{reallocated} setores realocados (Reallocated_Sector_Ct = {reallocated}, limite crítico >= "
            f"{REALLOCATED_CRITICAL_THRESHOLD}) — desgaste acentuado; mantenha backup atualizado."
        )
    elif reallocated > 0:
        reasons.append(
            f"{reallocated} setor(es) realocado(s) (Reallocated_Sector_Ct = {reallocated}). "
            "Alerta de atenção (laranja): o próprio disco já remapeou esse setor para a área reserva. "
            "Com SMART PASSED e contagem estável, não compromete o uso normal — apenas vale acompanhar."
        )
    if realloc_events > 0 and reallocated == 0:
        reasons.append(
            f"{realloc_events} evento(s) de tentativa de realocação (ID 196 Reallocated_Event_Count) — "
            "o disco tentou remapear setores mesmo sem incrementar o contador principal."
        )
    if ata_errors >= ATA_ERROR_CRITICAL_THRESHOLD:
        reasons.append(
            f"{ata_errors} erros ATA registrados no log interno SMART (limite crítico >= "
            f"{ATA_ERROR_CRITICAL_THRESHOLD}) — falha silenciosa provável no disco ou na porta SATA; faça backup."
        )
    elif ata_errors > 0:
        reasons.append(
            f"{ata_errors} erro(s) ATA registrado(s) no log interno SMART — monitore se o contador continua subindo."
        )
    if cmd_timeout > 0:
        reasons.append(
            f"{cmd_timeout} comando(s) abortado(s) por timeout (ID 188 Command_Timeout) — "
            "indica lentidão severa na mídia, cabo SATA ou problema de energia."
        )
    if cal_retry > 0:
        reasons.append(
            f"{cal_retry} tentativa(s) de recalibração mecânica (ID 11 Calibration_Retry_Count) — "
            "possível desgaste do braço/atuador do HD."
        )
    if multi_zone > 0:
        reasons.append(
            f"{multi_zone} erro(s) de escrita multi-zona (ID 200 Multi_Zone_Error_Rate) — "
            "indício precoce de degradação na superfície/cabeçote de escrita."
        )
    if udma_crc > 0:
        reasons.append(
            f"{udma_crc} erro(s) UDMA_CRC_Error_Count — geralmente indica cabo SATA frouxo/defeituoso ou porta instável."
        )
    if ssd_wear_pct >= NVME_WEAR_CRITICAL_THRESHOLD:
        reasons.append(f"Desgaste crítico de SSD ({ssd_wear_pct}% usado) — planeje a substituição.")
    elif ssd_wear_pct >= NVME_WEAR_WARNING_THRESHOLD:
        reasons.append(f"Desgaste elevado de SSD ({ssd_wear_pct}% usado) — acompanhe o restante de vida útil.")
    if load_cycles >= LOAD_CYCLE_WARNING_THRESHOLD:
        reasons.append(
            f"Alto número de estacionamentos de cabeçote (ID 193 Load_Cycle_Count = {load_cycles:,}) — "
            "desgaste mecânico acelerado.".replace(",", ".")
        )
    if unsafe_shut >= UNSAFE_SHUTDOWN_WARNING_THRESHOLD and reasons:
        reasons.append(
            f"Histórico de {unsafe_shut} desligamentos abruptos de energia (Power-Off Retract / Unsafe Shutdowns)."
        )
    if temp >= 50:
        reasons.append(f"Temperatura crítica detectada ({temp} °C — limite crítico: 50 °C).")
    elif temp >= 45:
        reasons.append(f"Temperatura elevada detectada ({temp} °C — atenção acima de 45 °C).")

    if reasons:
        return " ".join(reasons)
    if health == "STANDBY":
        return "Disco em modo standby (em repouso para economizar energia)."
    if health not in ("PASSED", "OK"):
        return "Não foi possível confirmar o status SMART completo deste disco."
    return "Disco saudável — nenhum erro SMART, setor danificado, erro ATA/I/O ou alerta térmico detectado."


def _parse_torrent_section(text: str) -> Dict:
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if not lines:
        return {
            "service": "Torrent",
            "status": "Inativo",
            "active_downloads": 0,
            "active_uploads": 0,
            "paused_torrents": 0,
            "download_speed_human": "0 B/s",
            "upload_speed_human": "0 B/s",
            "session_download_bytes": 0,
            "session_upload_bytes": 0,
            "session_download_human": "0 B",
            "session_upload_human": "0 B",
            "total_rate_human": "0 B/s",
            "eta_human": "—",
            "download_speed": 0.0,
            "upload_speed": 0.0,
            "torrents_count": 0,
        }

    if "QBIT_ACTIVE" in text:
        dl_speed_bps = 0.0
        up_speed_bps = 0.0
        dl_human = "—"
        up_human = "—"
        dl_data = 0
        up_data = 0
        dl_data_human = "—"
        up_data_human = "—"
        active_down = 0
        active_up = 0
        paused = 0
        total = 0

        for line in lines:
            if line.startswith("QBIT_TRANSFER:"):
                payload = line.split(":", 1)[1].strip()
                if payload.startswith("{"):
                    try:
                        info = json.loads(payload)
                        if isinstance(info, dict) and ("dl_info_speed" in info or "up_info_speed" in info):
                            dl_speed_bps = float(info.get("dl_info_speed", 0) or 0)
                            up_speed_bps = float(info.get("up_info_speed", 0) or 0)
                            dl_human = format_speed_bps(dl_speed_bps)
                            up_human = format_speed_bps(up_speed_bps)
                            if "dl_info_data" in info or "up_info_data" in info:
                                dl_data = int(info.get("dl_info_data", 0) or 0)
                                up_data = int(info.get("up_info_data", 0) or 0)
                                dl_data_human = format_bytes(dl_data)
                                up_data_human = format_bytes(up_data)
                    except (ValueError, TypeError):
                        pass
            elif line.startswith("QBIT_STATES:"):
                states_raw = line.split(":", 1)[1].strip()
                for m in re.finditer(r"(\d+)\s+\"state\":\"([^\"]+)\"", states_raw):
                    cnt = int(m.group(1))
                    st = m.group(2)
                    total += cnt
                    if st in ("downloading", "forcedDL", "metaDL", "allocating", "checkingDL"):
                        active_down += cnt
                    elif st in ("uploading", "forcedUP"):
                        active_up += cnt
                    elif st in ("pausedDL", "pausedUP", "stoppedDL", "stoppedUP"):
                        paused += cnt

        return {
            "service": "qBittorrent",
            "status": "Ativo",
            "active_downloads": active_down,
            "active_uploads": active_up,
            "paused_torrents": paused,
            "download_speed_human": dl_human,
            "upload_speed_human": up_human,
            "session_download_bytes": dl_data,
            "session_upload_bytes": up_data,
            "session_download_human": dl_data_human,
            "session_upload_human": up_data_human,
            "total_rate_human": dl_human,
            "eta_human": "—",
            "download_speed": dl_speed_bps,
            "upload_speed": up_speed_bps,
            "torrents_count": total,
        }

    if "QBIT_PRESENT" in text:
        return {
            "service": "qBittorrent",
            "status": "Inativo",
            "active_downloads": 0,
            "active_uploads": 0,
            "paused_torrents": 0,
            "download_speed_human": "0 B/s",
            "upload_speed_human": "0 B/s",
            "session_download_bytes": 0,
            "session_upload_bytes": 0,
            "session_download_human": "0 B",
            "session_upload_human": "0 B",
            "total_rate_human": "0 B/s",
            "eta_human": "—",
            "download_speed": 0.0,
            "upload_speed": 0.0,
            "torrents_count": 0,
        }

    active_down = 0
    active_up = 0
    paused = 0
    total = 0
    down_speed = "0 B/s"
    up_speed = "0 B/s"
    sess_down_human = "—"
    sess_up_human = "—"
    in_cur_session = False

    # Reject transmission-remote error output (e.g. 401 Unauthorized / Couldn't connect)
    if not any(l.startswith(("ID", "Sum:", "TR_STATS:")) for l in lines) and any(
        err_tok in text.lower()
        for err_tok in ("unauthorized", "couldn't connect", "connection refused", "unexpected response", "error:")
    ):
        return {
            "service": "Transmission",
            "status": "Inativo",
            "active_downloads": 0,
            "active_uploads": 0,
            "paused_torrents": 0,
            "download_speed_human": "0 B/s",
            "upload_speed_human": "0 B/s",
            "session_download_bytes": 0,
            "session_upload_bytes": 0,
            "session_download_human": "—",
            "session_upload_human": "—",
            "total_rate_human": "0 B/s",
            "eta_human": "—",
            "download_speed": 0.0,
            "upload_speed": 0.0,
            "torrents_count": 0,
        }

    for line in lines:
        if line.startswith("TR_STATS:"):
            st_line = line.split(":", 1)[1].strip()
            if st_line.upper().startswith("CURRENT SESSION"):
                in_cur_session = True
            elif st_line.upper().startswith("TOTAL"):
                in_cur_session = False
            elif in_cur_session:
                m_dl = re.match(r"Downloaded:\s*(.+)", st_line, re.I)
                m_ul = re.match(r"Uploaded:\s*(.+)", st_line, re.I)
                if m_dl:
                    sess_down_human = m_dl.group(1).strip()
                elif m_ul:
                    sess_up_human = m_ul.group(1).strip()
            continue
        if line.startswith("Sum:"):
            speeds = re.findall(r"(\d+(?:\.\d+)?\s*(?:kB|KB|MB|GB|B)/s)", line)
            if len(speeds) >= 2:
                up_speed = speeds[0]
                down_speed = speeds[1]
            elif len(speeds) == 1:
                down_speed = speeds[0]
            else:
                # Newer transmission-remote prints raw kB/s numbers on Sum: line without '/s'
                nums = re.findall(r"\b(\d+(?:\.\d+)?)\b", line)
                if len(nums) >= 2:
                    up_kb = float(nums[-2])
                    dn_kb = float(nums[-1])
                    up_speed = format_speed_bps(up_kb * 1024.0)
                    down_speed = format_speed_bps(dn_kb * 1024.0)
            m_count = re.search(r"(\d+)\s*torrents", line)
            if m_count:
                total = int(m_count.group(1))
        elif "Downloading" in line or "Up & Down" in line:
            active_down += 1
        elif "Seeding" in line or "Uploading" in line:
            active_up += 1
        elif "Stopped" in line or "Idle" in line or "Paused" in line:
            paused += 1

    return {
        "service": "Transmission",
        "status": "Ativo",
        "active_downloads": active_down,
        "active_uploads": active_up,
        "paused_torrents": paused,
        "download_speed_human": down_speed,
        "upload_speed_human": up_speed,
        "session_download_bytes": 0,
        "session_upload_bytes": 0,
        "session_download_human": sess_down_human,
        "session_upload_human": sess_up_human,
        "total_rate_human": down_speed,
        "eta_human": "—",
        "download_speed": 0.0,
        "upload_speed": 0.0,
        "torrents_count": max(total, active_down + active_up + paused),
    }


def _parse_docker_section(text: str, stats_text: str = "") -> Dict:
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if not lines:
        return {
            "installed": False,
            "running_containers": 0,
            "stopped_containers": 0,
            "total_containers": 0,
            "cpu_percent": 0.0,
            "ram_percent": 0.0,
            "containers": [],
        }

    if lines == ["DOCKER_INSTALLED_EMPTY"]:
        return {
            "installed": True,
            "running_containers": 0,
            "stopped_containers": 0,
            "total_containers": 0,
            "cpu_percent": 0.0,
            "ram_percent": 0.0,
            "containers": [],
        }

    stats_map: Dict[str, Tuple[str, str]] = {}
    for sl in stats_text.strip().splitlines():
        parts = sl.split("|")
        if len(parts) >= 3:
            stats_map[parts[0]] = (parts[1], parts[2])

    containers = []
    running = 0
    stopped = 0

    for l in lines:
        parts = l.split("|")
        if len(parts) >= 5:
            cid = parts[0]
            cname = parts[1]
            cstatus = parts[2]
            cimage = parts[3]
            cports = parts[4]

            is_running = cstatus.startswith("Up")
            if is_running:
                running += 1
            else:
                stopped += 1

            c_stats = stats_map.get(cid, ("—", "—"))

            containers.append({
                "id": cid,
                "name": cname,
                "status": cstatus,
                "running": is_running,
                "image": cimage,
                "ports": cports,
                "cpu": c_stats[0],
                "ram": c_stats[1],
                "uptime": cstatus if is_running else "Stopped",
                "restarts": 0,
            })

    return {
        "installed": True,
        "running_containers": running,
        "stopped_containers": stopped,
        "total_containers": len(containers),
        "cpu_percent": 0.0,
        "ram_percent": 0.0,
        "containers": containers,
    }


def _estimate_cpu_tdp(model: str, cores: int = 2) -> float:
    """Estimate typical CPU TDP (Watts) from model string for systems without power sensors."""
    m = (model or "").lower()
    if any(k in m for k in ("n100", "n95", "n97")):
        return 6.0
    if any(k in m for k in ("atom", "j1900", "j3455", "j4125", "n5095", "n5105", "n6005")):
        if "d525" in m or "d510" in m or "d425" in m:
            return 13.0
        return 10.0
    if any(k in m for k in ("raspberry", "cortex", "bcm27", "arm", "aarch64")):
        return 5.0
    if "celeron" in m or "pentium" in m:
        if re.search(r"\bg\d{4}", m):
            return 35.0
        return 15.0
    if "xeon" in m or "epyc" in m:
        return 85.0
    if re.search(r"i[79]-|ryzen\s*[79]", m):
        if re.search(r"\d{4,5}u\b", m):
            return 20.0
        if re.search(r"\d{4,5}t\b", m):
            return 35.0
        return 65.0
    if re.search(r"i5-|ryzen\s*5", m):
        if re.search(r"\d{4,5}u\b", m):
            return 15.0
        if re.search(r"\d{4,5}t\b", m):
            return 35.0
        return 55.0
    if re.search(r"i3-|ryzen\s*3", m):
        if re.search(r"\d{4,5}u\b", m):
            return 15.0
        if re.search(r"\d{4,5}t\b", m):
            return 25.0
        return 35.0
    safe_cores = max(1, int(cores or 2))
    return float(min(95, max(12, safe_cores * 10)))


def _summarize_disks_for_power(disks: Optional[List[Dict]]) -> Dict[str, int]:
    """Count active HDDs, standby HDDs, and SSDs (falling back to cached counts on fast ticks)."""
    if disks is not None:
        active_hdds = 0
        standby_hdds = 0
        ssds = 0
        for d in disks:
            dtype = str(d.get("type", "HDD")).upper()
            health = str(d.get("health", "")).upper()
            if dtype == "SSD":
                ssds += 1
            elif health == "STANDBY":
                standby_hdds += 1
            else:
                active_hdds += 1
        summary = {"active_hdds": active_hdds, "standby_hdds": standby_hdds, "ssds": ssds}
        with _STATS_LOCK:
            _LAST_DISKS_POWER_SUMMARY.update(summary)
        return summary

    with _STATS_LOCK:
        return dict(_LAST_DISKS_POWER_SUMMARY)


def _parse_power_section(
    power_text: str,
    cpu_data: Dict[str, Any],
    disks: Optional[List[Dict]] = None,
) -> Dict[str, Any]:
    """Compute real (hardware sensor), hybrid (CPU RAPL + estimate), or estimated NAS power in Watts."""
    now = time.monotonic()

    ups_watts: Optional[float] = None
    ups_name = ""
    board_hwmon_watts: Optional[float] = None
    board_hwmon_name = ""
    cpu_hwmon_watts: Optional[float] = None
    cpu_hwmon_name = ""
    rapl_watts: Optional[float] = None

    system_drivers = (
        "power_meter", "acpi_power_meter", "corsairpsu", "pmbus",
        "ina2xx", "ina219", "ina226", "ina3221", "dell_smm", "psu",
    )
    cpu_drivers = ("zenpower", "k10temp", "fam15h_power", "amd_energy", "coretemp")

    for raw_line in (power_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("UPS_W:"):
            parts = line.split(":", 1)[1].split("|", 1)
            if len(parts) == 2:
                try:
                    val = float(parts[1].strip())
                    if 1.0 <= val <= 5000.0:
                        ups_watts = val
                        ups_name = f"UPS ({parts[0].strip()})"
                except ValueError:
                    pass
        elif line.startswith("HWMON_UW:"):
            parts = line.split(":", 1)[1].split("|")
            if len(parts) >= 3:
                drv = parts[0].strip().lower()
                lbl = parts[1].strip().lower()
                try:
                    uw = float(parts[2].strip())
                except ValueError:
                    continue
                watts = uw / 1_000_000.0
                if not (0.5 <= watts <= 2000.0):
                    continue
                if any(k in drv for k in cpu_drivers) or re.search(
                    r"\b(package|ppt|cpu|soc|core)\b", lbl
                ):
                    if cpu_hwmon_watts is None or watts > cpu_hwmon_watts:
                        cpu_hwmon_watts = watts
                        cpu_hwmon_name = parts[0].strip() or "cpu-hwmon"
                elif any(k in drv for k in system_drivers) or re.search(
                    r"\b(system|total|wall|input|psu|board|ac)\b", lbl
                ):
                    if board_hwmon_watts is None or watts > board_hwmon_watts:
                        board_hwmon_watts = watts
                        board_hwmon_name = parts[0].strip() or "hwmon"
        elif line.startswith("RAPL_UJ:"):
            parts = line.split(":", 1)[1].split("|")
            try:
                cur_uj = float(parts[0].strip())
                max_uj = float(parts[1].strip()) if len(parts) > 1 and parts[1].strip() else 0.0
            except ValueError:
                continue
            with _STATS_LOCK:
                last_t = _LAST_POWER_STATS.get("time", 0.0)
                last_uj = _LAST_POWER_STATS.get("rapl_uj", 0.0)
                prev_w = _LAST_POWER_STATS.get("rapl_watts", 0.0)
                if last_t > 0 and now > last_t:
                    dt = now - last_t
                    delta_uj = cur_uj - last_uj
                    if delta_uj < 0 and max_uj > 0:
                        delta_uj += max_uj
                    if delta_uj >= 0 and dt >= 0.2:
                        w = delta_uj / (dt * 1_000_000.0)
                        if 0.2 <= w <= 500.0:
                            rapl_watts = w
                            _LAST_POWER_STATS["rapl_watts"] = w
                elif prev_w > 0:
                    rapl_watts = prev_w
                _LAST_POWER_STATS["time"] = now
                _LAST_POWER_STATS["rapl_uj"] = cur_uj

    # Disks & platform base estimation (used in hybrid and estimated modes)
    disk_summary = _summarize_disks_for_power(disks)
    active_hdds = disk_summary["active_hdds"]
    standby_hdds = disk_summary["standby_hdds"]
    ssds = disk_summary["ssds"]
    disks_watts = round(active_hdds * 6.0 + standby_hdds * 0.8 + ssds * 2.0, 1)

    cpu_model = str(cpu_data.get("model", "") or "")
    cpu_cores = int(cpu_data.get("cores", 2) or 2)
    cpu_usage = max(0.0, min(100.0, float(cpu_data.get("usage_percent", 0.0) or 0.0)))
    tdp = _estimate_cpu_tdp(cpu_model, cpu_cores)

    if tdp <= 15.0:
        base_watts = 11.0
    elif tdp <= 45.0:
        base_watts = 16.0
    else:
        base_watts = 22.0

    # Priority 1: Full system / motherboard / UPS hardware power meter
    if ups_watts is not None:
        total_w = round(ups_watts, 1)
        mode = "measured"
        source_label = f"Medido ({ups_name})"
        sensor_name = ups_name
        cpu_w = round(rapl_watts or cpu_hwmon_watts or 0.0, 1)
    elif board_hwmon_watts is not None:
        total_w = round(board_hwmon_watts, 1)
        mode = "measured"
        source_label = f"Medido (Sensor {board_hwmon_name})"
        sensor_name = board_hwmon_name
        cpu_w = round(rapl_watts or cpu_hwmon_watts or 0.0, 1)
    # Priority 2: CPU hardware power sensor (RAPL / hwmon) + estimated disks & base
    elif rapl_watts is not None or cpu_hwmon_watts is not None:
        cpu_w = round(rapl_watts if rapl_watts is not None else float(cpu_hwmon_watts or 0.0), 1)
        total_w = round(cpu_w + disks_watts + base_watts, 1)
        mode = "hybrid"
        sensor_name = "intel-rapl" if rapl_watts is not None else cpu_hwmon_name
        source_label = f"Sensor CPU ({sensor_name}) + Est."
    # Priority 3: Dynamic estimation (no hardware power meter available)
    else:
        cpu_idle = min(22.0, max(2.5, tdp * 0.38))
        cpu_w = round(cpu_idle + (tdp - cpu_idle) * (cpu_usage / 100.0), 1)
        total_w = round(cpu_w + disks_watts + base_watts, 1)
        mode = "estimated"
        sensor_name = "—"
        source_label = "Consumo aproximado"

    daily_kwh = round((total_w * 24.0) / 1000.0, 3)
    monthly_kwh = round((total_w * 24.0 * 30.0) / 1000.0, 2)

    return {
        "mode": mode,
        "source_label": source_label,
        "sensor_name": sensor_name,
        "total_watts": total_w,
        "cpu_watts": cpu_w,
        "disks_watts": disks_watts,
        "base_watts": base_watts,
        "cpu_tdp_watts": tdp,
        "active_hdds": active_hdds,
        "standby_hdds": standby_hdds,
        "ssds": ssds,
        "daily_kwh": daily_kwh,
        "monthly_kwh": monthly_kwh,
    }


def _parse_sensors_section(text: str) -> Dict[str, Any]:
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if not lines:
        return {"available": False, "readings": {}}

    readings: Dict[str, Any] = {}
    current_chip = "General"

    for line in lines:
        if "Adapter:" in line:
            continue
        if ":" not in line and not line.startswith("Core"):
            current_chip = line
            readings[current_chip] = {}
        elif ":" in line:
            parts = line.split(":", 1)
            k = parts[0].strip()
            v = parts[1].strip()
            if isinstance(readings.get(current_chip), dict):
                readings[current_chip][k] = v

    return {"available": True, "readings": readings}


# ---------------------------------------------------------------------- #
# Standalone Public Collectors & Remote Actions
# ---------------------------------------------------------------------- #

def get_system_info(ssh: SSHClient) -> Dict:
    """Return hostname, kernel version, uptime and system info."""
    cmd = (
        "hostname; uname -r; uname -m; cat /proc/uptime; "
        "date '+%Y-%m-%d %H:%M:%S|%Z'; cat /etc/os-release 2>/dev/null; "
        "cat /etc/debian_version 2>/dev/null; "
        "echo \"OMV_VER:$(dpkg-query -W -f='${Version}' openmediavault 2>/dev/null || true)\"; "
        "cat /proc/loadavg; "
        "echo \"DMI_SYS_VENDOR:$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)\"; "
        "echo \"DMI_BOARD_NAME:$(cat /sys/class/dmi/id/board_name 2>/dev/null)\"; "
        "echo \"DMI_BOARD_VENDOR:$(cat /sys/class/dmi/id/board_vendor 2>/dev/null)\"; "
        "echo \"DMI_BIOS_VENDOR:$(cat /sys/class/dmi/id/bios_vendor 2>/dev/null)\"; "
        "echo \"DMI_BIOS_VERSION:$(cat /sys/class/dmi/id/bios_version 2>/dev/null)\"; "
        "echo \"DMI_BOARD_SERIAL:$(cat /sys/class/dmi/id/board_serial 2>/dev/null)\"; "
        "echo \"DMI_CHASSIS_TYPE:$(cat /sys/class/dmi/id/chassis_type 2>/dev/null)\""
    )
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar system_info: %s", e)
        raw = ""
    return _parse_system_section(raw or "")


def get_cpu_info(ssh: SSHClient) -> Dict:
    """Return CPU temperature, usage %, model, cores and load average."""
    cmd = (
        "grep -m1 'model name' /proc/cpuinfo; "
        "grep -m1 'vendor_id' /proc/cpuinfo; "
        "lscpu 2>/dev/null; "
        "echo \"GOVERNOR:$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)\"; "
        "for f in /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq; do echo \"FREQ_VAL:$(cat $f 2>/dev/null)\"; done; "
        "cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null; "
        "cat /proc/stat"
    )
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar cpu_info: %s", e)
        raw = ""
    return _parse_cpu_section(raw or "")


def get_ram_info(ssh: SSHClient) -> Dict:
    """Return total / used / free RAM (bytes) and usage percentage."""
    cmd = "cat /proc/meminfo; echo \"ZRAM_INFO:$(zramctl 2>/dev/null | tail -n +2)\""
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar ram_info: %s", e)
        raw = ""
    return _parse_ram_section(raw or "")


def get_filesystem_info(ssh: SSHClient) -> List[Dict]:
    """Return list of mounted filesystems with space metrics."""
    cmd = "df -B1 -T -x tmpfs -x devtmpfs -x squashfs -x overlay -x shiftfs 2>/dev/null"
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar filesystem_info: %s", e)
        raw = ""
    return _parse_fs_section(raw or "")


def get_raid_info(ssh: SSHClient) -> Dict:
    """Return RAID status or 'Sem RAID'."""
    cmd = "if [ -f /proc/mdstat ]; then cat /proc/mdstat; fi; mdadm --detail --scan 2>/dev/null || true"
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar raid_info: %s", e)
        raw = ""
    return _parse_raid_section(raw or "")


def get_disks_info(ssh: SSHClient) -> List[Dict]:
    """Return complete information for all physical disk drives."""
    cmd = (
        "lsblk -b -P -o NAME,SIZE,MODEL,SERIAL,TYPE,TRAN,HOTPLUG,FSTYPE,MOUNTPOINT,ROTA,WWN,UUID,VENDOR,REV,ALIGNMENT,RM 2>/dev/null; "
        "echo '===SMART_DELIM==='; "
        "SMARTCTL=$(command -v smartctl 2>/dev/null || ([ -x /usr/sbin/smartctl ] && echo /usr/sbin/smartctl) || ([ -x /sbin/smartctl ] && echo /sbin/smartctl)); "
        "if [ -n \"$SMARTCTL\" ]; then "
        "  for d in $(lsblk -d -n -o NAME 2>/dev/null | grep -v -E '^loop|^ram|^zram|^sr'); do "
        "    echo \"===DISK:/dev/$d===\"; "
        "    \"$SMARTCTL\" -n standby -a /dev/$d 2>/dev/null || sudo -n \"$SMARTCTL\" -n standby -a /dev/$d 2>/dev/null || true; "
        "  done; "
        "fi; "
        "echo '===DF_DELIM==='; "
        "df -B1 -T -x tmpfs -x devtmpfs -x squashfs -x overlay 2>/dev/null"
    )
    try:
        raw, _, _ = ssh.run(cmd, timeout=18.0)
    except Exception as e:
        logger.error("Falha ao coletar disks_info: %s", e)
        raw = ""

    parts = (raw or "").split("===SMART_DELIM===")
    lsblk_text = parts[0] if len(parts) > 0 else ""
    rest = parts[1] if len(parts) > 1 else ""

    subparts = rest.split("===DF_DELIM===")
    smart_text = subparts[0] if len(subparts) > 0 else ""
    df_text = subparts[1] if len(subparts) > 1 else ""

    fs_list = _parse_fs_section(df_text)
    return _parse_disks_and_smart(lsblk_text, smart_text, fs_list)


def get_network_info(ssh: SSHClient) -> Dict:
    """Return network interface IP, speed, throughput and MAC."""
    cmd = (
        "iface=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=\"eth0\"; "
        "echo \"IFACE:$iface\"; "
        "echo \"IPV6:$(ip -6 addr show $iface 2>/dev/null | grep inet6 | awk '{print $2}' | cut -d/ -f1 | head -n1)\"; "
        "echo \"GW6:$(ip -6 route show default 2>/dev/null | awk '{print $3; exit}')\"; "
        "echo \"MTU:$(cat /sys/class/net/$iface/mtu 2>/dev/null)\"; "
        "echo \"DUPLEX:$(cat /sys/class/net/$iface/duplex 2>/dev/null)\"; "
        "echo \"STATE:$(cat /sys/class/net/$iface/operstate 2>/dev/null)\"; "
        "echo \"SPEED:$(cat /sys/class/net/$iface/speed 2>/dev/null)\"; "
        "echo \"RX_BYTES:$(cat /sys/class/net/$iface/statistics/rx_bytes 2>/dev/null)\"; "
        "echo \"TX_BYTES:$(cat /sys/class/net/$iface/statistics/tx_bytes 2>/dev/null)\"; "
        "ip -4 addr show $iface 2>/dev/null | grep inet | awk '{print $2}' | cut -d/ -f1; "
        "cat /sys/class/net/$iface/address 2>/dev/null; "
        "ip route get 1.1.1.1 2>/dev/null | grep via | awk '{print $3}'; "
        "cat /etc/resolv.conf 2>/dev/null | grep nameserver | awk '{print \"DNS:\"$2}'"
    )
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar network_info: %s", e)
        raw = ""
    return _parse_net_section(raw or "")


def get_services_info(
    ssh: SSHClient,
    torrent_service: str = "transmission-daemon",
    custom_services: Optional[List[str]] = None,
) -> Dict[str, bool]:
    """Return accurate status dictionary for monitored services."""
    cmd = _build_services_shell_cmd(custom_services)
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar services_info: %s", e)
        raw = ""
    return _parse_services_section(raw or "", custom_services=custom_services)


def get_torrent_info(ssh: SSHClient) -> Dict:
    """Return torrent client status and speeds."""
    cmd = (
        "if command -v transmission-remote >/dev/null 2>&1; then "
        "  transmission-remote -l 2>/dev/null; "
        "elif systemctl is-active --quiet qbittorrent-nox 2>/dev/null || pgrep -x qbittorrent-nox >/dev/null 2>&1; then "
        "  echo 'QBIT_ACTIVE'; "
        "elif command -v qbittorrent-nox >/dev/null 2>&1; then "
        "  echo 'QBIT_PRESENT'; "
        "fi"
    )
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar torrent_info: %s", e)
        raw = ""
    return _parse_torrent_section(raw or "")


def get_docker_info(ssh: SSHClient) -> Dict:
    """Return docker container status counts and container list."""
    cmd = (
        "if command -v docker >/dev/null 2>&1; then "
        "  out=$(docker ps -a --format '{{.ID}}|{{.Names}}|{{.Status}}|{{.Image}}|{{.Ports}}' 2>/dev/null); "
        "  if [ -n \"$out\" ]; then printf '%s\\n' \"$out\"; else echo 'DOCKER_INSTALLED_EMPTY'; fi; "
        "fi"
    )
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar docker_info: %s", e)
        raw = ""
    return _parse_docker_section(raw or "")


def get_sensors_info(ssh: SSHClient) -> Dict:
    """Return hardware thermal and voltage sensors if lm-sensors is present."""
    cmd = "if command -v sensors >/dev/null 2>&1; then sensors 2>/dev/null; fi"
    try:
        raw, _, _ = ssh.run(cmd)
    except Exception as e:
        logger.error("Falha ao coletar sensors_info: %s", e)
        raw = ""
    return _parse_sensors_section(raw or "")


def _validate_device_path(device: str) -> str:
    dev = (device or "").strip()
    if not _DEVICE_PATH_SAFE_RE.match(dev):
        raise ValueError(f"Dispositivo inválido: {device!r}")
    return dev


def _validate_mount_path(mount_point: str) -> str:
    mp = (mount_point or "").strip()
    if not mp or mp == "—" or not _MOUNT_PATH_SAFE_RE.match(mp) or ".." in mp.split("/"):
        raise ValueError(f"Ponto de montagem inválido: {mount_point!r}")
    return mp


def _find_sbin_tool_shell(tool: str) -> str:
    return (
        f"TOOL=$(command -v {tool} 2>/dev/null "
        f"|| ([ -x /usr/sbin/{tool} ] && echo /usr/sbin/{tool}) "
        f"|| ([ -x /sbin/{tool} ] && echo /sbin/{tool}))"
    )


def get_disk_full_smart(ssh: SSHClient, device: str) -> str:
    """Return full ``smartctl -a`` report for a validated block device path."""
    dev = _validate_device_path(device)
    qdev = shlex.quote(dev)
    cmd = (
        f"{_find_sbin_tool_shell('smartctl')}; "
        "if [ -z \"$TOOL\" ]; then echo 'smartctl não está instalado na NAS.'; exit 0; fi; "
        f"(\"$TOOL\" -a {qdev} 2>&1 || sudo -n \"$TOOL\" -a {qdev} 2>&1 || true)"
    )
    out, err, _ = ssh.run(cmd, timeout=18.0)
    return out or err or "Sem saída retornada pelo smartctl."


def run_disk_smart_short_test(ssh: SSHClient, device: str) -> str:
    """Trigger a non-destructive SMART short self-test on ``device``."""
    dev = _validate_device_path(device)
    qdev = shlex.quote(dev)
    cmd = (
        f"{_find_sbin_tool_shell('smartctl')}; "
        "if [ -z \"$TOOL\" ]; then echo 'smartctl não está instalado na NAS.'; exit 1; fi; "
        f"(\"$TOOL\" -t short {qdev} 2>&1 || sudo -n \"$TOOL\" -t short {qdev} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=15.0)
    if code != 0 and not out:
        raise RuntimeError(err or f"Falha ao iniciar teste SMART em {dev}.")
    return out or f"Teste SMART rápido iniciado em {dev}."


def run_disk_smart_long_test(ssh: SSHClient, device: str) -> str:
    """Trigger a non-destructive SMART extended/long self-test on ``device``."""
    dev = _validate_device_path(device)
    qdev = shlex.quote(dev)
    cmd = (
        f"{_find_sbin_tool_shell('smartctl')}; "
        "if [ -z \"$TOOL\" ]; then echo 'smartctl não está instalado na NAS.'; exit 1; fi; "
        f"(\"$TOOL\" -t long {qdev} 2>&1 || sudo -n \"$TOOL\" -t long {qdev} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=15.0)
    if code != 0 and not out:
        raise RuntimeError(err or f"Falha ao iniciar teste SMART completo em {dev}.")
    return out or f"Teste SMART completo (long) iniciado em {dev}."


def get_disk_fs_health(ssh: SSHClient, partition: str) -> str:
    """Inspect ext2/3/4 filesystem health metadata via ``tune2fs -l`` (read-only)."""
    part = _validate_device_path(partition)
    qpart = shlex.quote(part)
    cmd = (
        f"{_find_sbin_tool_shell('tune2fs')}; "
        "if [ -z \"$TOOL\" ]; then echo 'tune2fs não está disponível nesta NAS.'; exit 0; fi; "
        f"(\"$TOOL\" -l {qpart} 2>&1 || sudo -n \"$TOOL\" -l {qpart} 2>&1 || true)"
    )
    out, err, _ = ssh.run(cmd, timeout=15.0)
    return out or err or "Sem saída retornada pelo tune2fs."


def check_disk_fragmentation(ssh: SSHClient, mount_point: str) -> str:
    """Run read-only ext4 fragmentation analysis via ``e4defrag -c``."""
    mp = _validate_mount_path(mount_point)
    qmp = shlex.quote(mp)
    cmd = (
        f"{_find_sbin_tool_shell('e4defrag')}; "
        "if [ -z \"$TOOL\" ]; then echo 'e4defrag não está instalado na NAS (pacote e2fsprogs).'; exit 0; fi; "
        f"(\"$TOOL\" -c {qmp} 2>&1 || sudo -n \"$TOOL\" -c {qmp} 2>&1 || true)"
    )
    out, err, _ = ssh.run(cmd, timeout=180.0)
    return out or err or "Sem saída retornada pelo e4defrag -c."


def defragment_disk(ssh: SSHClient, mount_point: str) -> str:
    """Run online ext4 defragmentation via ``e4defrag`` on a mounted HDD filesystem."""
    mp = _validate_mount_path(mount_point)
    qmp = shlex.quote(mp)
    cmd = (
        f"{_find_sbin_tool_shell('e4defrag')}; "
        "if [ -z \"$TOOL\" ]; then echo 'e4defrag não está instalado na NAS (pacote e2fsprogs).'; exit 1; fi; "
        f"(\"$TOOL\" {qmp} 2>&1 || sudo -n \"$TOOL\" {qmp} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=600.0)
    if code != 0 and not out:
        raise RuntimeError(err or f"Falha ao desfragmentar {mp}.")
    return out or f"Desfragmentação concluída em {mp}."


def trim_ssd(ssh: SSHClient, mount_point: str) -> str:
    """Run ``fstrim -v`` on a mounted SSD filesystem."""
    mp = _validate_mount_path(mount_point)
    qmp = shlex.quote(mp)
    cmd = (
        f"{_find_sbin_tool_shell('fstrim')}; "
        "if [ -z \"$TOOL\" ]; then echo 'fstrim não está disponível na NAS (pacote util-linux).'; exit 1; fi; "
        f"(\"$TOOL\" -v {qmp} 2>&1 || sudo -n \"$TOOL\" -v {qmp} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=120.0)
    if code != 0 and not out:
        raise RuntimeError(err or f"Falha ao executar TRIM em {mp}.")
    return out or f"TRIM executado com sucesso em {mp}."


def schedule_fsck_on_boot(ssh: SSHClient, partition: str) -> str:
    """Safely schedule an ext2/3/4 ``fsck`` check on the next boot via ``tune2fs``.

    Never runs a repairing ``fsck`` on a mounted read-write filesystem.
    """
    part = _validate_device_path(partition)
    qpart = shlex.quote(part)
    cmd = (
        f"{_find_sbin_tool_shell('tune2fs')}; "
        "if [ -z \"$TOOL\" ]; then echo 'tune2fs não está disponível nesta NAS.'; exit 1; fi; "
        f"(\"$TOOL\" -c 30 -C 30 {qpart} 2>&1 || sudo -n \"$TOOL\" -c 30 -C 30 {qpart} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=15.0)
    if code != 0:
        raise RuntimeError(out or err or f"Falha ao agendar fsck para {part}.")
    return (
        f"Verificação/correção de erros (fsck) agendada com segurança para {part} no próximo boot.\n"
        "O sistema verificará a partição automaticamente antes de montá-la ao reiniciar "
        "e depois zerará o contador de montagens.\n\n"
        f"{out or ''}"
    ).strip()


def get_hdparm_info(ssh: SSHClient, device: str) -> str:
    """Read current drive power state, write cache, APM level, and saved config via ``hdparm``."""
    dev = _validate_device_path(device)
    qdev = shlex.quote(dev)
    cmd = (
        f"{_find_sbin_tool_shell('hdparm')}; "
        "if [ -z \"$TOOL\" ]; then "
        "  echo 'hdparm não está instalado nesta NAS. Instale com: apt install hdparm'; "
        "  exit 0; "
        "fi; "
        f"(\"$TOOL\" -C -W -B {qdev} 2>&1 || sudo -n \"$TOOL\" -C -W -B {qdev} 2>&1 || true); "
        "if [ -f /etc/hdparm.conf ]; then "
        f"  blk=$(awk -v s=\"# NASMonitor-start:{dev}\" -v e=\"# NASMonitor-end:{dev}\" "
        "    '$0==s{f=1} f{print} $0==e{f=0}' /etc/hdparm.conf 2>/dev/null); "
        "  if [ -n \"$blk\" ]; then "
        "    echo ''; echo '--- Configuração salva (/etc/hdparm.conf) ---'; printf '%s\\n' \"$blk\"; "
        "  fi; "
        "fi"
    )
    out, err, _ = ssh.run(cmd, timeout=15.0)
    return out or err or "Sem saída retornada pelo hdparm."


def apply_hdparm_settings(
    ssh: SSHClient,
    device: str,
    spindown: Optional[int] = None,
    apm: Optional[int] = None,
    write_cache: Optional[bool] = None,
    persist: bool = True,
) -> str:
    """Apply ``hdparm`` power/cache settings to ``device`` and optionally persist to ``/etc/hdparm.conf``."""
    dev = _validate_device_path(device)
    if spindown is None and apm is None and write_cache is None:
        raise ValueError("Selecione pelo menos uma configuração para aplicar.")

    if spindown is not None and (not isinstance(spindown, int) or isinstance(spindown, bool) or not (0 <= spindown <= 255)):
        raise ValueError(f"Valor de standby (-S) inválido: {spindown!r}")
    if apm is not None and (not isinstance(apm, int) or isinstance(apm, bool) or not (1 <= apm <= 255)):
        raise ValueError(f"Valor de APM (-B) inválido: {apm!r}")
    if write_cache is not None and not isinstance(write_cache, bool):
        raise ValueError(f"Valor de write cache (-W) inválido: {write_cache!r}")

    qdev = shlex.quote(dev)
    step_cmds: List[str] = []
    conf_lines: List[str] = [f"# NASMonitor-start:{dev}", f"{dev} {{"]

    if spindown is not None:
        step_cmds.append(
            f"echo '>> Aplicando standby (-S {spindown})...'; "
            f"(\"$TOOL\" -S {spindown} {qdev} 2>&1 || sudo -n \"$TOOL\" -S {spindown} {qdev} 2>&1 || true)"
        )
        conf_lines.append(f"    spindown_time = {spindown}")

    if apm is not None:
        step_cmds.append(
            f"echo '>> Aplicando APM (-B {apm})...'; "
            f"(\"$TOOL\" -B {apm} {qdev} 2>&1 || sudo -n \"$TOOL\" -B {apm} {qdev} 2>&1 || true)"
        )
        conf_lines.append(f"    apm = {apm}")

    if write_cache is not None:
        w_int = 1 if write_cache else 0
        w_str = "on" if write_cache else "off"
        step_cmds.append(
            f"echo '>> Aplicando Write Cache (-W {w_int})...'; "
            f"(\"$TOOL\" -W {w_int} {qdev} 2>&1 || sudo -n \"$TOOL\" -W {w_int} {qdev} 2>&1 || true)"
        )
        conf_lines.append(f"    write_cache = {w_str}")

    conf_lines.append("}")
    conf_lines.append(f"# NASMonitor-end:{dev}")
    conf_block = "\n".join(conf_lines)

    persist_cmd = ""
    if persist:
        persist_cmd = (
            "; echo '>> Salvando persistência em /etc/hdparm.conf...'; "
            "TMPCONF=$(mktemp); "
            "if [ -f /etc/hdparm.conf ]; then "
            f"  awk -v s=\"# NASMonitor-start:{dev}\" -v e=\"# NASMonitor-end:{dev}\" "
            "    '$0==s{skip=1;next} $0==e{skip=0;next} !skip{print}' /etc/hdparm.conf > \"$TMPCONF\"; "
            "fi; "
            f"cat <<'NASMON_HDPARM_EOF' >> \"$TMPCONF\"\n{conf_block}\nNASMON_HDPARM_EOF\n"
            "(cp \"$TMPCONF\" /etc/hdparm.conf 2>/dev/null || sudo -n cp \"$TMPCONF\" /etc/hdparm.conf); "
            "rm -f \"$TMPCONF\"; "
            "echo 'Configuração salva em /etc/hdparm.conf.'"
        )

    cmd = (
        f"{_find_sbin_tool_shell('hdparm')}; "
        "if [ -z \"$TOOL\" ]; then "
        "  echo 'hdparm não está instalado nesta NAS. Instale com: apt install hdparm'; "
        "  exit 1; "
        "fi; "
        + "; ".join(step_cmds)
        + persist_cmd
    )
    out, err, code = ssh.run(cmd, timeout=20.0)
    if code != 0 and not out:
        raise RuntimeError(err or f"Falha ao aplicar configurações hdparm em {dev}.")
    return out or "Configurações hdparm aplicadas."


def put_disk_standby(ssh: SSHClient, device: str) -> str:
    """Immediately spin down a mechanical HDD into standby mode via ``hdparm -y``."""
    dev = _validate_device_path(device)
    qdev = shlex.quote(dev)
    cmd = (
        f"{_find_sbin_tool_shell('hdparm')}; "
        "if [ -z \"$TOOL\" ]; then "
        "  echo 'hdparm não está instalado nesta NAS. Instale com: apt install hdparm'; "
        "  exit 1; "
        "fi; "
        f"(\"$TOOL\" -y {qdev} 2>&1 || sudo -n \"$TOOL\" -y {qdev} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=15.0)
    if code != 0 and not out:
        raise RuntimeError(err or f"Falha ao colocar {dev} em standby.")
    return out or f"Comando de standby enviado para {dev}."


def safe_power_command(ssh: SSHClient, action: str) -> str:
    """Schedule a detached poweroff or reboot on the NAS so SSH exits cleanly."""
    if action not in ("poweroff", "reboot"):
        raise ValueError(f"Ação de energia inválida: {action}")
    cmd = (
        f"nohup sh -c 'sleep 1 && ({action} || sudo -n {action} || systemctl {action} || sudo -n systemctl {action})' "
        ">/dev/null 2>&1 &"
    )
    _, err, code = ssh.run(cmd, timeout=5.0)
    if code != 0 and err:
        raise RuntimeError(f"Erro ao executar {action}: {err}")
    return (
        "Comando de desligamento enviado à NAS."
        if action == "poweroff"
        else "Comando de reinicialização enviado à NAS."
    )


def docker_container_action(ssh: SSHClient, container_id: str, action: str) -> str:
    """Start, stop or restart a Docker container on the NAS."""
    if action not in ("start", "stop", "restart"):
        raise ValueError(f"Ação Docker inválida: {action}")
    cid = (container_id or "").strip()
    if not cid or not _CONTAINER_ID_SAFE_RE.match(cid):
        raise ValueError("ID/nome do container inválido.")

    out, err, code = ssh.run(f"docker {action} {shlex.quote(cid)}", timeout=20.0)
    if code != 0:
        raise RuntimeError(err or f"Falha ao executar 'docker {action} {cid}'.")
    return f"Container '{out or cid}': ação '{action}' executada com sucesso."


def check_wol_status(ssh: SSHClient) -> Dict[str, Any]:
    """Inspect primary NIC, MAC, ethtool availability and Wake-on-LAN state on NAS."""
    cmd = (
        "iface=$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=$(ls /sys/class/net 2>/dev/null | grep -v lo | head -n1); "
        "echo \"IFACE:$iface\"; "
        "echo \"MAC:$(cat /sys/class/net/$iface/address 2>/dev/null)\"; "
        "echo \"DRIVER:$(basename $(readlink /sys/class/net/$iface/device/driver 2>/dev/null) 2>/dev/null)\"; "
        "if command -v ethtool >/dev/null 2>&1; then "
        "  echo 'ETHTOOL_INSTALLED:yes'; "
        "  (ethtool \"$iface\" 2>/dev/null || sudo -n ethtool \"$iface\" 2>/dev/null || true); "
        "else "
        "  echo 'ETHTOOL_INSTALLED:no'; "
        "fi; "
        "echo \"WOL_SERVICE:$(systemctl is-enabled wol.service 2>/dev/null || echo disabled)\""
    )
    raw, _, _ = ssh.run(cmd, timeout=8.0)

    iface = "eth0"
    mac = "—"
    driver = "—"
    ethtool_installed = False
    wol_service = "disabled"
    for line in (raw or "").splitlines():
        if line.startswith("IFACE:"):
            iface = line.split(":", 1)[1].strip() or "eth0"
        elif line.startswith("MAC:"):
            mac = line.split(":", 1)[1].strip().upper() or "—"
        elif line.startswith("DRIVER:"):
            driver = line.split(":", 1)[1].strip() or "—"
        elif line.startswith("ETHTOOL_INSTALLED:"):
            ethtool_installed = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("WOL_SERVICE:"):
            wol_service = line.split(":", 1)[1].strip() or "disabled"

    parsed = parse_ethtool_wol(raw or "")
    return {
        "interface": iface,
        "mac": mac,
        "driver": driver,
        "ethtool_installed": ethtool_installed,
        "wol_service": wol_service,
        **parsed,
    }


def enable_wol_on_nas(ssh: SSHClient, iface: str, persist: bool = True) -> Tuple[bool, str]:
    """Enable Wake-on-LAN (Magic Packet ``g``) on ``iface`` and optionally persist via systemd."""
    safe_iface = re.sub(r"[^a-zA-Z0-9_.:@-]", "", (iface or "").strip())
    if not safe_iface:
        return False, "Interface de rede inválida."

    cmd_enable = (
        f"(ethtool -s {shlex.quote(safe_iface)} wol g 2>/dev/null "
        f"|| sudo -n ethtool -s {shlex.quote(safe_iface)} wol g)"
    )
    _, err, code = ssh.run(cmd_enable, timeout=8.0)
    if code != 0:
        return False, f"Não foi possível ativar WoL em {safe_iface}: {err or 'verifique permissões/ethtool'}."

    if not persist:
        return True, f"Wake-on-LAN (g) ativado temporariamente em {safe_iface}."

    unit_content = build_wol_systemd_service(safe_iface)
    persist_cmd = (
        f"cat <<'EOF' | (tee /etc/systemd/system/wol.service >/dev/null 2>&1 "
        f"|| sudo -n tee /etc/systemd/system/wol.service >/dev/null)\n"
        f"{unit_content}"
        "EOF\n"
        "(systemctl daemon-reload && systemctl enable wol.service) 2>/dev/null "
        "|| (sudo -n systemctl daemon-reload && sudo -n systemctl enable wol.service)"
    )
    _, p_err, p_code = ssh.run(persist_cmd, timeout=10.0)
    if p_code != 0:
        return True, (
            f"WoL ativado em {safe_iface}, mas não foi possível criar o serviço persistente "
            f"(/etc/systemd/system/wol.service): {p_err}"
        )

    return True, (
        f"Wake-on-LAN ativado em {safe_iface} e salvo como serviço persistente "
        f"(wol.service) no Debian/OMV."
    )


# ---------------------------------------------------------------------- #
# IPv6 Management & Scheduled Shutdown (Global Linux / OMV)
# ---------------------------------------------------------------------- #

_POWER_CRON_FILE = "/etc/cron.d/nasmonitor-power"
_WEEKDAY_LABELS = {0: "Dom", 1: "Seg", 2: "Ter", 3: "Qua", 4: "Qui", 5: "Sex", 6: "Sáb"}


def _format_days_pt(days: List[int]) -> str:
    unique = sorted({int(d) for d in days if 0 <= int(d) <= 6})
    if len(unique) == 7:
        return "Todos os dias"
    if unique == [1, 2, 3, 4, 5]:
        return "Seg a Sex"
    if unique == [0, 6]:
        return "Fins de semana"
    return ", ".join(_WEEKDAY_LABELS[d] for d in unique) if unique else "Nenhum dia"


def _parse_ipv6_status(raw: str) -> Dict[str, Any]:
    iface = "eth0"
    global_v6 = "—"
    link_local_v6 = "—"
    omv_installed = False
    omv_method6 = "—"
    disable_v6 = 0
    accept_ra = 0
    nft_installed = False
    fw_active = False
    torrent_port = 0

    for raw_line in (raw or "").splitlines():
        line = raw_line.strip()
        if line.startswith("IFACE:"):
            iface = line.split(":", 1)[1].strip() or "eth0"
        elif line.startswith("GLOBAL6:"):
            val = line.split(":", 1)[1].strip().split("/")[0]
            if val and global_v6 == "—":
                global_v6 = val
        elif line.startswith("LINK6:"):
            val = line.split(":", 1)[1].strip().split("/")[0]
            if val and link_local_v6 == "—":
                link_local_v6 = val
        elif line.startswith("OMV:"):
            omv_installed = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("OMV_METHOD6:"):
            val = line.split(":", 1)[1].strip()
            if val:
                omv_method6 = val
        elif line.startswith("DISABLE6:"):
            try:
                disable_v6 = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("ACCEPT_RA:"):
            try:
                accept_ra = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("NFT:"):
            nft_installed = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("FW_GUARD:"):
            fw_active = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("QBIT_PORT:"):
            try:
                p = int(line.split(":", 1)[1].strip())
                if 1 <= p <= 65535:
                    torrent_port = p
            except ValueError:
                pass

    enabled = global_v6 != "—" and disable_v6 == 0
    if enabled:
        fw_txt = "Firewall IPv6 ativo (protegido)" if fw_active else "Sem blindagem nftables na NAS"
        summary = f"IPv6 ATIVO em {iface}: {global_v6} ({fw_txt})"
    else:
        summary = f"IPv6 DESATIVADO em {iface} (sem endereço IPv6 público global)."

    return {
        "interface": iface,
        "enabled": enabled,
        "global_ipv6": global_v6,
        "link_local_ipv6": link_local_v6,
        "omv_installed": omv_installed,
        "omv_method6": omv_method6,
        "disable_ipv6": disable_v6,
        "accept_ra": accept_ra,
        "nft_installed": nft_installed,
        "firewall_active": fw_active,
        "torrent_port": torrent_port,
        "summary": summary,
    }


def check_ipv6_status(ssh: SSHClient, qbit_port: int = 8080) -> Dict[str, Any]:
    """Inspect current IPv6 address, OMV method6, nftables guard, and qBittorrent listen port."""
    safe_qbit = qbit_port if (isinstance(qbit_port, int) and 1 <= qbit_port <= 65535) else 8080
    cmd = (
        "iface=$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=$(ls /sys/class/net 2>/dev/null | grep -v lo | head -n1); "
        "echo \"IFACE:$iface\"; "
        "ip -6 -o addr show dev \"$iface\" scope global 2>/dev/null | awk '{print \"GLOBAL6:\"$4}' | head -n1; "
        "ip -6 -o addr show dev \"$iface\" scope link 2>/dev/null | awk '{print \"LINK6:\"$4}' | head -n1; "
        "echo \"DISABLE6:$(cat /proc/sys/net/ipv6/conf/$iface/disable_ipv6 2>/dev/null || echo 0)\"; "
        "echo \"ACCEPT_RA:$(cat /proc/sys/net/ipv6/conf/$iface/accept_ra 2>/dev/null || echo 0)\"; "
        "if command -v omv-confdbadm >/dev/null 2>&1; then "
        "  echo 'OMV:yes'; "
        "  m6=$(omv-confdbadm read conf.system.network.interface 2>/dev/null | python3 -c "
        "    \"import sys,json; data=json.load(sys.stdin); "
        "    print(next((x.get('method6','') for x in data if x.get('devicename')=='$iface'), ''))\" 2>/dev/null || true); "
        "  echo \"OMV_METHOD6:$m6\"; "
        "else echo 'OMV:no'; fi; "
        f"{_find_sbin_tool_shell('nft')}; "
        "if [ -n \"$TOOL\" ]; then "
        "  echo 'NFT:yes'; "
        "  if (\"$TOOL\" list table ip6 nas_ipv6_guard >/dev/null 2>&1 || sudo -n \"$TOOL\" list table ip6 nas_ipv6_guard >/dev/null 2>&1); then "
        "    echo 'FW_GUARD:yes'; else echo 'FW_GUARD:no'; fi; "
        "else echo 'NFT:no'; echo 'FW_GUARD:no'; fi; "
        f"qp=$(curl -s --max-time 2 http://127.0.0.1:{safe_qbit}/api/v2/app/preferences 2>/dev/null | grep -o '\"listen_port\":[0-9]*' | head -n1 | cut -d: -f2); "
        "[ -n \"$qp\" ] && echo \"QBIT_PORT:$qp\" || true"
    )
    raw, _, _ = ssh.run(cmd, timeout=12.0)
    return _parse_ipv6_status(raw or "")


def set_ipv6_on_nas(
    ssh: SSHClient,
    enable: bool = True,
    protect_firewall: bool = True,
    torrent_port: Optional[int] = None,
) -> Tuple[bool, str]:
    """Enable or disable IPv6 SLAAC on the primary NAS interface (OMV or generic Linux).

    When ``enable`` and ``protect_firewall`` are True, deploys an ``nftables``
    ``ip6 nas_ipv6_guard`` input filter (default DROP) BEFORE enabling IPv6 so
    administrative ports (SSH/OMV/WebUI/SMB) are never exposed over public IPv6.
    """
    if torrent_port is not None:
        if not isinstance(torrent_port, int) or isinstance(torrent_port, bool) or not (0 <= torrent_port <= 65535):
            raise ValueError(f"Porta torrent inválida: {torrent_port!r}")
        if torrent_port == 0:
            torrent_port = None

    port_rules = ""
    if torrent_port:
        port_rules = (
            f"        tcp dport {torrent_port} counter accept\n"
            f"        udp dport {torrent_port} counter accept\n"
        )

    nft_block = ""
    if enable and protect_firewall:
        nft_block = (
            f"{_find_sbin_tool_shell('nft')}; "
            "if [ -z \"$TOOL\" ]; then "
            "  echo 'nftables (nft) não encontrado. Abortando para não expor IPv6 sem firewall.'; exit 1; "
            "fi; "
            "PRIV=''; [ \"$(id -u)\" -eq 0 ] || PRIV='sudo -n'; "
            "$PRIV mkdir -p /etc/nftables.d; "
            "cat <<'NASMON_NFT_EOF' | $PRIV tee /etc/nftables.d/nasmonitor-ipv6.nft >/dev/null\n"
            "table ip6 nas_ipv6_guard {\n"
            "    chain input {\n"
            "        type filter hook input priority 0; policy drop;\n"
            "        iifname \"lo\" accept\n"
            "        ct state established,related accept\n"
            "        ct state invalid drop\n"
            "        ip6 nexthdr icmpv6 accept\n"
            "        udp dport 546 accept\n"
            "        ip6 saddr { fe80::/10, fc00::/7 } accept\n"
            f"{port_rules}"
            "    }\n"
            "}\n"
            "NASMON_NFT_EOF\n"
            "$PRIV chmod 644 /etc/nftables.d/nasmonitor-ipv6.nft; "
            "if [ -f /etc/nftables.conf ]; then "
            "  grep -q 'nasmonitor-ipv6.nft' /etc/nftables.conf || "
            "    printf '\\ninclude \"/etc/nftables.d/nasmonitor-ipv6.nft\"\\n' | $PRIV tee -a /etc/nftables.conf >/dev/null; "
            "else "
            "  printf '#!/usr/sbin/nft -f\\ninclude \"/etc/nftables.d/nasmonitor-ipv6.nft\"\\n' | $PRIV tee /etc/nftables.conf >/dev/null; "
            "  $PRIV chmod 755 /etc/nftables.conf; "
            "fi; "
            "$PRIV \"$TOOL\" delete table ip6 nas_ipv6_guard 2>/dev/null || true; "
            "$PRIV \"$TOOL\" -f /etc/nftables.d/nasmonitor-ipv6.nft; "
            "$PRIV systemctl enable nftables >/dev/null 2>&1 || true; "
        )

    target_method6 = "auto" if enable else "manual"
    disable_val = "0" if enable else "1"
    accept_ra_val = "1" if enable else "0"

    cmd = (
        "set -e; "
        "PRIV=''; [ \"$(id -u)\" -eq 0 ] || PRIV='sudo -n'; "
        "iface=$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=$(ls /sys/class/net 2>/dev/null | grep -v lo | head -n1); "
        "if [ -z \"$iface\" ] || ! echo \"$iface\" | grep -qE '^[a-zA-Z0-9_.:@-]+$'; then "
        "  echo 'Interface de rede não encontrada ou inválida.'; exit 1; "
        "fi; "
        + nft_block
        + "if command -v omv-confdbadm >/dev/null 2>&1; then "
        "  $PRIV python3 - \"$iface\" "
        + shlex.quote(target_method6)
        + " <<'NASMON_OMV_PY'\n"
        "import json, subprocess, sys\n"
        "iface_name, m6 = sys.argv[1], sys.argv[2]\n"
        "raw = subprocess.check_output(['omv-confdbadm', 'read', 'conf.system.network.interface']).decode()\n"
        "for item in json.loads(raw):\n"
        "    if item.get('devicename') == iface_name:\n"
        "        item['method6'] = m6\n"
        "        if m6 == 'manual':\n"
        "            item['address6'] = ''\n"
        "        p = subprocess.Popen(['omv-confdbadm', 'update', 'conf.system.network.interface', '-'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)\n"
        "        _, err = p.communicate(json.dumps(item).encode())\n"
        "        if p.returncode != 0:\n"
        "            raise RuntimeError(err.decode())\n"
        "NASMON_OMV_PY\n"
        "  $PRIV omv-salt deploy run systemd-networkd >/dev/null 2>&1; "
        "else "
        "  printf 'net.ipv6.conf.all.disable_ipv6 = %s\\nnet.ipv6.conf.%s.disable_ipv6 = %s\\nnet.ipv6.conf.%s.accept_ra = %s\\n' "
        f"'{disable_val}' \"$iface\" '{disable_val}' \"$iface\" '{accept_ra_val}' "
        "| $PRIV tee /etc/sysctl.d/98-nasmonitor-ipv6.conf >/dev/null; "
        "  $PRIV sysctl -p /etc/sysctl.d/98-nasmonitor-ipv6.conf >/dev/null 2>&1 || true; "
        "  ($PRIV networkctl reconfigure \"$iface\" >/dev/null 2>&1 || true); "
        "fi; "
        "sleep 3; "
        "g6=$(ip -6 -o addr show dev \"$iface\" scope global 2>/dev/null | awk '{print $4}' | head -n1); "
        "echo \"RESULT_IFACE:$iface\"; "
        "echo \"RESULT_GLOBAL6:${g6:-NONE}\""
    )

    out, err, code = ssh.run(cmd, timeout=90.0, retry=False)
    if code != 0:
        return False, f"Falha ao configurar IPv6 na NAS: {err or out or 'erro desconhecido'}"

    iface_out = ""
    g6_out = "NONE"
    for line in (out or "").splitlines():
        if line.startswith("RESULT_IFACE:"):
            iface_out = line.split(":", 1)[1].strip()
        elif line.startswith("RESULT_GLOBAL6:"):
            g6_out = line.split(":", 1)[1].strip()

    if enable:
        fw_note = " com blindagem nftables" if protect_firewall else ""
        if torrent_port and protect_firewall:
            fw_note += f" (porta {torrent_port} liberada)"
        if g6_out and g6_out != "NONE":
            return True, f"IPv6 ativado em {iface_out}{fw_note}!\nEndereço obtido: {g6_out}"
        return True, (
            f"IPv6 habilitado em {iface_out}{fw_note}, mas nenhum prefixo IPv6 global foi recebido ainda "
            "(verifique se o IPv6 está ativo no roteador)."
        )
    return True, f"IPv6 desativado em {iface_out}."


def _parse_power_schedule(raw: str) -> Dict[str, Any]:
    enabled = False
    action = "poweroff"
    hour = 2
    minute = 0
    days: List[int] = [0, 1, 2, 3, 4, 5, 6]
    cron_line = ""
    oneshot_pending = False
    oneshot_summary = "Nenhum timer único pendente."

    oneshot_usec = 0
    oneshot_mode = ""

    for raw_line in (raw or "").splitlines():
        line = raw_line.strip()
        if line.startswith("CRON_LINE:"):
            cl = line.split(":", 1)[1].strip()
            if cl and not cl.startswith("#"):
                parts = cl.split()
                if len(parts) >= 6 and parts[0].isdigit() and parts[1].isdigit():
                    minute = int(parts[0])
                    hour = int(parts[1])
                    dow_field = parts[4]
                    if dow_field == "*":
                        days = [0, 1, 2, 3, 4, 5, 6]
                    else:
                        parsed_days: List[int] = []
                        for tok in dow_field.split(","):
                            tok = tok.strip()
                            if "-" in tok:
                                lo_s, hi_s = tok.split("-", 1)
                                if lo_s.strip().isdigit() and hi_s.strip().isdigit():
                                    lo_d, hi_d = int(lo_s.strip()), int(hi_s.strip())
                                    if 0 <= lo_d <= hi_d <= 7:
                                        for raw_d in range(lo_d, hi_d + 1):
                                            d = raw_d % 7
                                            if d not in parsed_days:
                                                parsed_days.append(d)
                            elif tok.isdigit():
                                d = int(tok) % 7
                                if d not in parsed_days:
                                    parsed_days.append(d)
                        days = sorted(parsed_days) if parsed_days else [0, 1, 2, 3, 4, 5, 6]
                    cmd_str = " ".join(parts[5:]).lower()
                    action = "reboot" if "reboot" in cmd_str else "poweroff"
                    enabled = True
                    cron_line = cl
        elif line.startswith("ONESHOT_USEC:"):
            try:
                oneshot_usec = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("ONESHOT_MODE:"):
            oneshot_mode = line.split(":", 1)[1].strip().lower()

    if oneshot_usec > 0:
        oneshot_pending = True
        try:
            dt_str = time.strftime("%d/%m/%Y às %H:%M", time.localtime(oneshot_usec / 1_000_000.0))
            act_lbl = "Reinício" if "reboot" in oneshot_mode else "Desligamento"
            oneshot_summary = f"{act_lbl} único agendado para {dt_str}"
        except Exception:
            oneshot_summary = "Desligamento/reinício único agendado na NAS."

    if enabled:
        act_lbl = "Reiniciar" if action == "reboot" else "Desligar"
        summary = f"{act_lbl} às {hour:02d}:{minute:02d} ({_format_days_pt(days)})"
    else:
        summary = "Nenhum agendamento recorrente ativo."

    return {
        "enabled": enabled,
        "action": action,
        "hour": hour,
        "minute": minute,
        "days": days,
        "cron_line": cron_line,
        "oneshot_pending": oneshot_pending,
        "oneshot_summary": oneshot_summary,
        "summary": summary,
    }


def get_power_schedule(ssh: SSHClient) -> Dict[str, Any]:
    """Read current recurring cron shutdown schedule and any pending one-shot shutdown on NAS."""
    cmd = (
        f"if [ -f {_POWER_CRON_FILE} ]; then "
        f"  grep -v -E '^\\s*(#|$|SHELL=|PATH=)' {_POWER_CRON_FILE} | head -n1 | sed 's/^/CRON_LINE:/'; "
        "fi; "
        "if [ -f /run/systemd/shutdown/scheduled ]; then "
        "  awk -F= '/^USEC=/{print \"ONESHOT_USEC:\"$2} /^MODE=/{print \"ONESHOT_MODE:\"$2}' /run/systemd/shutdown/scheduled 2>/dev/null; "
        "fi"
    )
    raw, _, _ = ssh.run(cmd, timeout=8.0)
    return _parse_power_schedule(raw or "")


def set_power_schedule(
    ssh: SSHClient,
    enabled: bool,
    hour: int = 2,
    minute: int = 0,
    days: Optional[List[int]] = None,
    action: str = "poweroff",
) -> Tuple[bool, str]:
    """Create, update, or remove a persistent scheduled poweroff/reboot cron job on the NAS."""
    if action not in ("poweroff", "reboot"):
        raise ValueError(f"Ação inválida: {action!r}")

    if not enabled:
        cmd = f"(rm -f {_POWER_CRON_FILE} 2>/dev/null || sudo -n rm -f {_POWER_CRON_FILE})"
        _, err, code = ssh.run(cmd, timeout=8.0)
        if code != 0:
            return False, f"Não foi possível remover o agendamento: {err}"
        return True, "Agendamento recorrente removido da NAS."

    if not isinstance(hour, int) or isinstance(hour, bool) or not (0 <= hour <= 23):
        raise ValueError(f"Hora inválida: {hour!r}")
    if not isinstance(minute, int) or isinstance(minute, bool) or not (0 <= minute <= 59):
        raise ValueError(f"Minuto inválido: {minute!r}")

    clean_days = sorted({int(d) for d in (days if days is not None else [0, 1, 2, 3, 4, 5, 6]) if 0 <= int(d) <= 6})
    if not clean_days:
        raise ValueError("Selecione pelo menos um dia da semana.")

    dow_str = "*" if len(clean_days) == 7 else ",".join(str(d) for d in clean_days)
    action_cmd = (
        "/usr/sbin/reboot || /sbin/reboot || /bin/systemctl reboot"
        if action == "reboot"
        else "/usr/sbin/poweroff || /sbin/poweroff || /bin/systemctl poweroff"
    )
    cron_content = (
        "# Managed by NAS Monitor\n"
        "SHELL=/bin/sh\n"
        "PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin\n"
        f"{minute} {hour} * * {dow_str} root {action_cmd}\n"
    )

    cmd = (
        f"cat <<'NASMON_CRON_EOF' | (tee {_POWER_CRON_FILE} >/dev/null 2>&1 "
        f"|| sudo -n tee {_POWER_CRON_FILE} >/dev/null)\n"
        f"{cron_content}"
        "NASMON_CRON_EOF\n"
        f"(chmod 644 {_POWER_CRON_FILE} && chown root:root {_POWER_CRON_FILE}) 2>/dev/null "
        f"|| sudo -n chmod 644 {_POWER_CRON_FILE} 2>/dev/null || true"
    )
    _, err, code = ssh.run(cmd, timeout=10.0)
    if code != 0:
        return False, f"Falha ao salvar agendamento na NAS: {err}"

    act_lbl = "Reinício" if action == "reboot" else "Desligamento"
    return True, (
        f"{act_lbl} programado salvo na NAS para {hour:02d}:{minute:02d} ({_format_days_pt(clean_days)}).\n"
        "Funciona de forma independente na própria NAS, mesmo com o seu PC desligado."
    )


def schedule_oneshot_power(
    ssh: SSHClient,
    minutes: int,
    action: str = "poweroff",
) -> Tuple[bool, str]:
    """Schedule a one-time poweroff or reboot on the NAS in ``minutes`` minutes."""
    if action not in ("poweroff", "reboot"):
        raise ValueError(f"Ação inválida: {action!r}")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not (1 <= minutes <= 1440):
        raise ValueError("O tempo deve estar entre 1 e 1440 minutos.")

    flag = "-r" if action == "reboot" else "-h"
    cmd = (
        f"{_find_sbin_tool_shell('shutdown')}; "
        "if [ -z \"$TOOL\" ]; then echo 'shutdown não encontrado na NAS.'; exit 1; fi; "
        f"(\"$TOOL\" {flag} +{minutes} 2>&1 || sudo -n \"$TOOL\" {flag} +{minutes} 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=10.0)
    if code != 0:
        return False, f"Falha ao agendar timer na NAS: {out or err}"
    act_lbl = "Reinício" if action == "reboot" else "Desligamento"
    return True, f"{act_lbl} único agendado para daqui a {minutes} minuto(s).\n{out or ''}".strip()


def cancel_oneshot_power(ssh: SSHClient) -> Tuple[bool, str]:
    """Cancel any pending one-shot shutdown/reboot scheduled on the NAS."""
    cmd = (
        f"{_find_sbin_tool_shell('shutdown')}; "
        "if [ -z \"$TOOL\" ]; then echo 'shutdown não encontrado na NAS.'; exit 1; fi; "
        "(\"$TOOL\" -c 2>&1 || sudo -n \"$TOOL\" -c 2>&1)"
    )
    out, err, code = ssh.run(cmd, timeout=10.0)
    if code != 0:
        return False, f"Não foi possível cancelar o timer: {out or err}"
    return True, "Timer de desligamento/reinício cancelado na NAS."


# ---------------------------------------------------------------------- #
# High-Performance Aggregated Collector (Two-Tier: Fast + Slow)
# ---------------------------------------------------------------------- #

def collect_all(
    ssh: SSHClient,
    torrent_service: str = "transmission-daemon",
    include_slow: bool = True,
    custom_services: Optional[List[str]] = None,
    qbit_port: int = 8080,
) -> Dict:
    """Collect metrics in a single bundled SSH call.

    Parameters
    ----------
    include_slow:
        When ``True``, also collects heavier / slowly changing sections
        (DMI hardware, ``smartctl -n standby``, ``lsblk``, ``docker stats``,
        and ``lm-sensors``). When ``False``, runs only lightweight real-time
        metrics so 5s polling stays fast and never wakes sleeping HDDs.
    """
    services_cmd = _build_services_shell_cmd(custom_services)
    safe_qbit_port = qbit_port if (isinstance(qbit_port, int) and 1 <= qbit_port <= 65535) else 8080
    torrent_pref = (torrent_service or "auto").strip().lower()

    if torrent_pref == "none":
        torrent_cmd = "echo '===TORRENT===';"
    elif torrent_pref in ("transmission", "transmission-daemon"):
        torrent_cmd = (
            "echo '===TORRENT==='; "
            "if command -v transmission-remote >/dev/null 2>&1; then "
            "  transmission-remote -l 2>/dev/null; "
            "  transmission-remote -st 2>/dev/null | sed 's/^/TR_STATS:/'; "
            "fi;"
        )
    else:
        torrent_cmd = (
            "echo '===TORRENT==='; "
            "if systemctl is-active --quiet qbittorrent-nox 2>/dev/null || pgrep -x qbittorrent-nox >/dev/null 2>&1; then "
            "  echo 'QBIT_ACTIVE'; "
            f"  qinfo=$(curl -s --max-time 2 http://127.0.0.1:{safe_qbit_port}/api/v2/transfer/info 2>/dev/null); "
            "  if [ -n \"$qinfo\" ]; then "
            "    echo \"QBIT_TRANSFER:${qinfo}\"; "
            f"    qstates=$(curl -s --max-time 2 http://127.0.0.1:{safe_qbit_port}/api/v2/torrents/info 2>/dev/null | grep -o '\"state\":\"[^\"]*\"' | sort | uniq -c | tr '\\n' ';'); "
            "    echo \"QBIT_STATES:${qstates}\"; "
            "  fi; "
            "elif command -v transmission-remote >/dev/null 2>&1; then "
            "  transmission-remote -l 2>/dev/null; "
            "  transmission-remote -st 2>/dev/null | sed 's/^/TR_STATS:/'; "
            "elif command -v qbittorrent-nox >/dev/null 2>&1; then "
            "  echo 'QBIT_PRESENT'; "
            "fi;"
        )

    parts_cmd = [
        "PRIV=''; PRIV_MODE='limited'; "
        "if [ \"$(id -u)\" -eq 0 ]; then PRIV_MODE='root'; "
        "elif sudo -n true 2>/dev/null; then PRIV='sudo -n'; PRIV_MODE='sudo'; fi; "
        "echo '===SYS==='; "
        "hostname; uname -r; uname -m; cat /proc/uptime; "
        "date '+%Y-%m-%d %H:%M:%S|%Z'; cat /etc/os-release 2>/dev/null; "
        "cat /etc/debian_version 2>/dev/null; "
        "echo \"PRIV_MODE:$PRIV_MODE\"; "
        "if command -v dpkg-query >/dev/null 2>&1; then "
        "  echo \"OMV_VER:$(dpkg-query -W -f='${Version}' openmediavault 2>/dev/null || true)\"; "
        "fi; "
        "if command -v pveversion >/dev/null 2>&1; then "
        "  echo \"PVE_VER:$(pveversion 2>/dev/null | cut -d/ -f2)\"; "
        "fi; "
        "[ -f /etc/unraid-version ] && echo \"UNRAID_VER:$(grep -m1 version /etc/unraid-version 2>/dev/null | cut -d= -f2)\"; "
        "[ -f /etc.defaults/VERSION ] && echo \"SYNO_VER:$(grep -m1 productversion /etc.defaults/VERSION 2>/dev/null | cut -d= -f2)\"; "
        "cat /proc/loadavg;",
    ]

    if include_slow:
        parts_cmd.append(
            "echo \"DMI_SYS_VENDOR:$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)\"; "
            "echo \"DMI_BOARD_NAME:$(cat /sys/class/dmi/id/board_name 2>/dev/null)\"; "
            "echo \"DT_MODEL:$(tr -d '\\0' </proc/device-tree/model 2>/dev/null || true)\"; "
            "echo \"DMI_BOARD_VENDOR:$(cat /sys/class/dmi/id/board_vendor 2>/dev/null)\"; "
            "echo \"DMI_BIOS_VENDOR:$(cat /sys/class/dmi/id/bios_vendor 2>/dev/null)\"; "
            "echo \"DMI_BIOS_VERSION:$(cat /sys/class/dmi/id/bios_version 2>/dev/null)\"; "
            "echo \"DMI_BOARD_SERIAL:$(cat /sys/class/dmi/id/board_serial 2>/dev/null)\"; "
            "echo \"DMI_CHASSIS_TYPE:$(cat /sys/class/dmi/id/chassis_type 2>/dev/null)\"; "
            "if [ -r /etc/samba/smb.conf ]; then "
            "  grep -E '^\\[[^]]+\\]' /etc/samba/smb.conf 2>/dev/null "
            "  | tr -d '[]' | grep -viE '^(global|printers|print\\$|homes|ipc\\$)$' "
            "  | sed 's/^/SMB_SHARE:/'; "
            "fi;"
        )

    parts_cmd.extend([
        "echo '===CPU==='; "
        "grep -m1 -E '^(model name|Hardware|Model)[[:space:]]*:' /proc/cpuinfo 2>/dev/null || true; "
        "grep -m1 'vendor_id' /proc/cpuinfo 2>/dev/null || true; "
        "lscpu 2>/dev/null || true; "
        "echo \"NPROC:$(nproc 2>/dev/null || grep -c '^processor' /proc/cpuinfo 2>/dev/null || echo 1)\"; "
        "echo \"GOVERNOR:$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)\"; "
        "for f in /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq; do [ -r \"$f\" ] && echo \"FREQ_VAL:$(cat \"$f\" 2>/dev/null)\"; done; "
        "for t in /sys/class/thermal/thermal_zone*/temp; do [ -r \"$t\" ] && echo \"THERMAL_ZONE:$(cat \"$t\" 2>/dev/null)\"; done; "
        "cat /proc/stat;",

        "echo '===MEM==='; "
        "cat /proc/meminfo; echo \"ZRAM_INFO:$(zramctl 2>/dev/null | tail -n +2)\";",

        "echo '===NET==='; "
        "iface=$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=$(ip -6 route show default 2>/dev/null | awk '/default/ {print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $5; exit}'); "
        "[ -z \"$iface\" ] && iface=$(ls /sys/class/net 2>/dev/null | grep -v '^lo$' | head -n1); "
        "[ -z \"$iface\" ] && iface='eth0'; "
        "echo \"IFACE:$iface\"; "
        "echo \"IP4:$(ip -4 addr show dev \"$iface\" 2>/dev/null | awk '/inet / {print $2; exit}' | cut -d/ -f1)\"; "
        "echo \"GW4:$(ip route show default 2>/dev/null | awk '/default/ {print $3; exit}')\"; "
        "echo \"IPV6:$(ip -6 addr show dev \"$iface\" 2>/dev/null | awk '/inet6 / {print $2; exit}' | cut -d/ -f1)\"; "
        "echo \"GW6:$(ip -6 route show default 2>/dev/null | awk '/default/ {print $3; exit}')\"; "
        "echo \"MTU:$(cat \"/sys/class/net/$iface/mtu\" 2>/dev/null)\"; "
        "echo \"DUPLEX:$(cat \"/sys/class/net/$iface/duplex\" 2>/dev/null)\"; "
        "echo \"STATE:$(cat \"/sys/class/net/$iface/operstate\" 2>/dev/null)\"; "
        "echo \"PERM_MAC:$(cat \"/sys/class/net/$iface/bonding_slave/perm_hwaddr\" 2>/dev/null)\"; "
        "echo \"SPEED:$(cat \"/sys/class/net/$iface/speed\" 2>/dev/null)\"; "
        "echo \"RX_BYTES:$(cat \"/sys/class/net/$iface/statistics/rx_bytes\" 2>/dev/null)\"; "
        "echo \"TX_BYTES:$(cat \"/sys/class/net/$iface/statistics/tx_bytes\" 2>/dev/null)\"; "
        "cat \"/sys/class/net/$iface/address\" 2>/dev/null; "
        "cat /etc/resolv.conf 2>/dev/null | grep nameserver | awk '{print \"DNS:\"$2}'; "
        "ip -br addr 2>/dev/null | awk '{print \"SEC_IFACE:\"$1\"|\"$2\"|\"$3}' || true;",

        "echo '===FS==='; "
        "df -B1 -T -x tmpfs -x devtmpfs -x squashfs -x overlay -x shiftfs 2>/dev/null || df -kP 2>/dev/null;",

        "echo '===RAID==='; "
        "if [ -f /proc/mdstat ]; then cat /proc/mdstat; fi; $PRIV mdadm --detail --scan 2>/dev/null || true;",

        f"echo '===SVC==='; {services_cmd};",

        torrent_cmd,

        "echo '===DOCKER==='; "
        "if command -v docker >/dev/null 2>&1; then "
        "  out=$($PRIV docker ps -a --format '{{.ID}}|{{.Names}}|{{.Status}}|{{.Image}}|{{.Ports}}' 2>/dev/null); "
        "  if [ -n \"$out\" ]; then printf '%s\\n' \"$out\"; else echo 'DOCKER_INSTALLED_EMPTY'; fi; "
        "fi;",

        "echo '===POWER==='; "
        "if [ -e /sys/class/powercap/intel-rapl:0/energy_uj ]; then "
        "  euj=$($PRIV cat /sys/class/powercap/intel-rapl:0/energy_uj 2>/dev/null || true); "
        "  muj=$($PRIV cat /sys/class/powercap/intel-rapl:0/max_energy_range_uj 2>/dev/null || true); "
        "  [ -n \"$euj\" ] && echo \"RAPL_UJ:${euj}|${muj}\"; "
        "fi; "
        "for p in /sys/class/hwmon/hwmon*/power*_input /sys/class/hwmon/hwmon*/power*_average; do "
        "  [ -r \"$p\" ] || continue; "
        "  d=$(dirname \"$p\"); "
        "  echo \"HWMON_UW:$(cat \"$d/name\" 2>/dev/null)|$(cat \"${p%_*}_label\" 2>/dev/null)|$(cat \"$p\" 2>/dev/null)\"; "
        "done; "
        "if pgrep -x upsd >/dev/null 2>&1 && command -v upsc >/dev/null 2>&1; then "
        "  ups=$(upsc -l 2>/dev/null | head -n1); "
        "  if [ -n \"$ups\" ]; then "
        "    uw=$(upsc \"$ups\" ups.realpower 2>/dev/null || true); "
        "    [ -n \"$uw\" ] && echo \"UPS_W:${ups}|${uw}\"; "
        "  fi; "
        "fi;",
    ])

    if include_slow:
        parts_cmd.extend([
            "echo '===INODES==='; df -i -T -x tmpfs -x devtmpfs -x squashfs -x overlay 2>/dev/null || df -i 2>/dev/null;",
            "echo '===MOUNTS==='; cat /proc/mounts 2>/dev/null;",
            "echo '===DISKS==='; "
            "lsblk -b -P -o NAME,SIZE,MODEL,SERIAL,TYPE,TRAN,HOTPLUG,FSTYPE,MOUNTPOINT,ROTA,WWN,UUID,VENDOR,REV,ALIGNMENT,RM 2>/dev/null "
            "|| lsblk -b -P -o NAME,SIZE,MODEL,SERIAL,TYPE,TRAN,FSTYPE,MOUNTPOINT,ROTA 2>/dev/null;",
            "echo '===SMART==='; "
            "SMARTCTL=$(command -v smartctl 2>/dev/null || ([ -x /usr/sbin/smartctl ] && echo /usr/sbin/smartctl) || ([ -x /sbin/smartctl ] && echo /sbin/smartctl)); "
            "if [ -n \"$SMARTCTL\" ]; then "
            "  for d in $(lsblk -d -n -o NAME 2>/dev/null | grep -v -E '^loop|^ram|^zram|^sr'); do "
            "    echo \"===DISK:/dev/$d===\"; "
            "    $PRIV \"$SMARTCTL\" -n standby -a \"/dev/$d\" 2>/dev/null || true; "
            "  done; "
            "fi;",
            "echo '===DOCKER_STATS==='; "
            "if command -v docker >/dev/null 2>&1; then "
            "  $PRIV docker stats --no-stream --format '{{.ID}}|{{.CPUPerc}}|{{.MemUsage}}' 2>/dev/null || true; "
            "fi;",
            "echo '===SENSORS==='; "
            "if command -v sensors >/dev/null 2>&1; then sensors 2>/dev/null; fi;",
            "echo '===POOLS==='; "
            "if command -v zpool >/dev/null 2>&1; then "
            "  $PRIV zpool list -H -p -o name,size,alloc,free,health,frag,dedupratio 2>/dev/null | sed 's/^/ZFS|/'; "
            "fi; "
            "if command -v btrfs >/dev/null 2>&1; then "
            "  $PRIV btrfs filesystem show -m 2>/dev/null | sed 's/^/BTRFS|/'; "
            "fi;",
            "echo '===DISK_HEALTH==='; "
            "($PRIV dmesg 2>/dev/null || $PRIV journalctl -b -k --no-pager 2>/dev/null) "
            "| grep -iE 'I/O error, dev |Buffer I/O error|Medium Error|Unrecovered read error|Device Fault|Internal target failure|failed command: (READ|WRITE|FLUSH)|status: \\{ .*DF|error: \\{ (UNC|IDNF|ABRT)|EXT4-fs error|BTRFS error|XFS .*error|remounting filesystem read-only|hard resetting link|softreset failed|COMRESET failed|link is slow to respond|DID_BAD_TARGET|offlining |action 0x6 frozen' "
            "| tail -n 80 || true; "
            "echo '---FSTAB---'; "
            "cat /etc/fstab 2>/dev/null || true; "
            "echo '---FAILED_FSCK---'; "
            "systemctl --failed --no-legend --plain 2>/dev/null | grep -iE 'fsck|\\.mount' || true;",
        ])

    master_cmd = " ".join(parts_cmd)
    cmd_timeout = 18.0 if include_slow else 8.0

    t0 = time.perf_counter()
    raw, _, _ = ssh.run(master_cmd, timeout=cmd_timeout)
    fetch_time_ms = int((time.perf_counter() - t0) * 1000)

    known_sections = frozenset({
        "SYS",
        "CPU",
        "MEM",
        "NET",
        "FS",
        "INODES",
        "MOUNTS",
        "RAID",
        "SVC",
        "DISKS",
        "SMART",
        "TORRENT",
        "DOCKER",
        "DOCKER_STATS",
        "POWER",
        "SENSORS",
        "POOLS",
        "DISK_HEALTH",
    })
    sections: Dict[str, str] = {}
    current_tag = "INIT"
    current_lines: List[str] = []

    for line in (raw or "").splitlines():
        if line.startswith("===") and line.endswith("==="):
            tag = line.strip("=").strip()
            if tag in known_sections:
                sections[current_tag] = "\n".join(current_lines)
                current_tag = tag
                current_lines = []
                continue
        current_lines.append(line)
    sections[current_tag] = "\n".join(current_lines)

    sys_data = _parse_system_section(sections.get("SYS", ""))
    cpu_data = _parse_cpu_section(sections.get("CPU", ""), sys_data.get("architecture", "x86_64"))
    cpu_data["load_average"] = sys_data.get("load_average", "0.00, 0.00, 0.00")

    ram_data = _parse_ram_section(sections.get("MEM", ""))
    net_data = _parse_net_section(sections.get("NET", ""), sys_data.get("hostname", "unknown"))
    fs_data = _parse_fs_section(
        sections.get("FS", ""), sections.get("INODES", ""), sections.get("MOUNTS", "")
    )
    raid_data = _parse_raid_section(sections.get("RAID", ""))
    services_data = _parse_services_section(sections.get("SVC", ""), custom_services=custom_services)
    torrent_data = _parse_torrent_section(sections.get("TORRENT", ""))
    docker_data = _parse_docker_section(
        sections.get("DOCKER", ""), sections.get("DOCKER_STATS", "")
    )

    result: Dict[str, Any] = {
        "system": sys_data,
        "cpu": cpu_data,
        "ram": ram_data,
        "network": net_data,
        "services": services_data,
        "filesystem": fs_data,
        "filesystems": fs_data,
        "raid": raid_data,
        "torrent": torrent_data,
        "docker": docker_data,
        "last_update": time.strftime("%H:%M:%S"),
        "fetch_time_ms": fetch_time_ms,
        "is_slow_refresh": include_slow,
    }

    disks_data: Optional[List[Dict]] = None
    if include_slow:
        storage_health = _parse_storage_health(
            sections.get("DISK_HEALTH", ""), sections.get("MOUNTS", "")
        )
        disks_data = _parse_disks_and_smart(
            sections.get("DISKS", ""),
            sections.get("SMART", ""),
            fs_data,
            storage_health=storage_health,
        )
        result["disks"] = disks_data
        result["storage_health"] = storage_health
        result["sensors"] = _parse_sensors_section(sections.get("SENSORS", ""))
        result["storage_pools"] = _parse_storage_pools_section(sections.get("POOLS", ""))

    result["power"] = _parse_power_section(
        sections.get("POWER", ""), cpu_data, disks=disks_data
    )

    return result


# ==============================================================================
# STORAGE POOLS (ZFS & Btrfs) — Global NAS Support (OMV, TrueNAS, Proxmox, Linux)
# ==============================================================================
def _parse_storage_pools_section(text: str) -> List[Dict[str, Any]]:
    """Parse ``ZFS|...`` and ``BTRFS|...`` output into unified pool dictionaries."""
    pools: List[Dict[str, Any]] = []
    if not text:
        return pools

    btrfs_cur: Optional[Dict[str, Any]] = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("ZFS|"):
            parts = line[4:].split("\t")
            if len(parts) < 5:
                parts = line[4:].split()
            if len(parts) >= 5:
                name = parts[0]
                try:
                    size_b = int(float(parts[1]))
                    alloc_b = int(float(parts[2]))
                    free_b = int(float(parts[3]))
                except (ValueError, TypeError):
                    size_b = alloc_b = free_b = 0
                health = parts[4].upper()
                frag = parts[5] if len(parts) > 5 else "—"
                used_pct = round((alloc_b / size_b) * 100.0, 1) if size_b > 0 else 0.0
                pools.append(
                    {
                        "engine": "ZFS",
                        "name": name,
                        "size_bytes": size_b,
                        "used_bytes": alloc_b,
                        "free_bytes": free_b,
                        "used_percent": used_pct,
                        "health": health,
                        "detail": f"Frag: {frag}",
                    }
                )
        elif line.startswith("BTRFS|"):
            body = line[6:].strip()
            m_lbl = re.match(r"Label:\s*(.*?)\s+uuid:\s*([0-9a-fA-F-]+)", body)
            if m_lbl:
                if btrfs_cur:
                    pools.append(btrfs_cur)
                lbl = m_lbl.group(1).strip("'\" ")
                uid = m_lbl.group(2)
                btrfs_cur = {
                    "engine": "Btrfs",
                    "name": lbl if lbl and lbl != "none" else f"btrfs-{uid[:8]}",
                    "size_bytes": 0,
                    "used_bytes": 0,
                    "free_bytes": 0,
                    "used_percent": 0.0,
                    "health": "ONLINE",
                    "detail": f"UUID {uid[:8]}",
                }
            elif btrfs_cur is not None and "Total devices" in body:
                m_dev = re.search(r"Total devices\s+(\d+)\s+FS bytes used\s+([\d.]+\w+)", body)
                if m_dev:
                    btrfs_cur["detail"] = f"{m_dev.group(1)} disp. · usado {m_dev.group(2)}"
            elif btrfs_cur is not None and "missing" in body.lower():
                btrfs_cur["health"] = "DEGRADED"

    if btrfs_cur:
        pools.append(btrfs_cur)
    return pools


# ==============================================================================
# SYSTEMD SERVICE CONTROL, LIVE LOGS (JOURNALCTL / DOCKER) & CUSTOM SNIPPETS
# ==============================================================================
def resolve_systemd_units(service_name: str) -> List[str]:
    """Resolve a display name (e.g. 'AdGuard Home') or raw unit name into safe candidate units."""
    name = (service_name or "").strip()
    if not name:
        return []
    if name in MONITORED_SERVICES:
        return list(MONITORED_SERVICES[name])
    if _UNIT_NAME_SAFE_RE.match(name):
        return [name]
    return []


def systemd_service_action(ssh: Any, service_name: str, action: str) -> str:
    """Safely start, stop, or restart a systemd service on the NAS."""
    act = (action or "").strip().lower()
    if act not in ("start", "stop", "restart"):
        raise ValueError(f"Ação inválida para serviço systemd: {action}")

    units = resolve_systemd_units(service_name)
    if not units:
        raise ValueError(f"Nome de serviço inválido ou não suportado: {service_name}")

    # Pick the first installed/loaded unit on the NAS
    probe = " || ".join(
        f"(systemctl list-unit-files {shlex.quote(u + '.service')} --no-legend 2>/dev/null | grep -q . && echo {shlex.quote(u)})"
        for u in units
    )
    out, _, _ = ssh.run(probe, timeout=6.0)
    chosen = (out or "").strip().splitlines()[0].strip() if (out or "").strip() else units[0]
    if not _UNIT_NAME_SAFE_RE.match(chosen):
        raise ValueError(f"Unidade systemd inválida: {chosen}")

    _, err, rc = ssh.run(
        f"PRIV=''; [ \"$(id -u)\" -eq 0 ] || (sudo -n true 2>/dev/null && PRIV='sudo -n'); "
        f"$PRIV systemctl {act} {shlex.quote(chosen)} 2>&1",
        timeout=20.0,
    )
    if rc != 0:
        raise RuntimeError(err.strip() or f"Falha ao executar '{act}' em {chosen} (rc={rc}).")

    verbs = {"start": "iniciado", "stop": "parado", "restart": "reiniciado"}
    return f"Serviço '{service_name}' ({chosen}) {verbs[act]} com sucesso."


def fetch_systemd_logs(ssh: Any, service_name: str, lines: int = 120) -> str:
    """Fetch recent journalctl (or syslog fallback) log lines for a monitored or custom service."""
    units = resolve_systemd_units(service_name)
    if not units:
        raise ValueError(f"Nome de serviço inválido: {service_name}")
    n = max(10, min(500, int(lines)))
    unit_flags = " ".join(f"-u {shlex.quote(u)}" for u in units)
    out, err, _ = ssh.run(
        f"PRIV=''; [ \"$(id -u)\" -eq 0 ] || (sudo -n true 2>/dev/null && PRIV='sudo -n'); "
        f"if command -v journalctl >/dev/null 2>&1; then "
        f"  $PRIV journalctl {unit_flags} -n {n} --no-pager --output=short-iso 2>&1; "
        f"else "
        f"  $PRIV grep -i {shlex.quote(units[0])} /var/log/syslog /var/log/messages 2>/dev/null | tail -n {n}; "
        f"fi",
        timeout=12.0,
    )
    text = (out or "").strip() or (err or "").strip()
    return text or f"(Sem registros recentes de log para {service_name}.)"


def fetch_docker_logs(ssh: Any, container_id: str, lines: int = 120) -> str:
    """Fetch recent log lines for a Docker container."""
    cid = (container_id or "").strip()
    if not cid or not re.match(r"^[A-Za-z0-9_.-]{1,128}$", cid):
        raise ValueError(f"Identificador de container inválido: {container_id}")
    n = max(10, min(500, int(lines)))
    out, err, _ = ssh.run(
        f"PRIV=''; [ \"$(id -u)\" -eq 0 ] || (sudo -n true 2>/dev/null && PRIV='sudo -n'); "
        f"$PRIV docker logs --tail {n} --timestamps {shlex.quote(cid)} 2>&1",
        timeout=12.0,
    )
    text = (out or "").strip() or (err or "").strip()
    return text or f"(Sem logs disponíveis para o container {cid}.)"


def run_custom_snippet(ssh: Any, command: str, timeout: float = 20.0) -> str:
    """Execute a user-initiated SSH snippet with server-side timeout guard."""
    cmd = (command or "").strip()
    if not cmd:
        raise ValueError("Comando vazio.")
    t_sec = max(3, min(60, int(timeout)))
    wrapped = (
        f"if command -v timeout >/dev/null 2>&1; then "
        f"  timeout {t_sec}s sh -c {shlex.quote(cmd)}; "
        f"else "
        f"  sh -c {shlex.quote(cmd)}; "
        f"fi"
    )
    out, err, rc = ssh.run(wrapped, timeout=float(t_sec + 3))
    parts: List[str] = []
    if out and out.strip():
        parts.append(out.rstrip())
    if err and err.strip():
        parts.append(f"[stderr]\n{err.rstrip()}")
    parts.append(f"\n[exit code: {rc}]")
    return "\n".join(parts)
