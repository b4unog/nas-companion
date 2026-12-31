"""
core/network_discovery.py
=========================

Zero-dependency local network (LAN) scanner to discover SSH-capable NAS
servers (OpenMediaVault, TrueNAS, Proxmox, Synology, Unraid, Raspberry Pi,
Debian/Ubuntu/Alpine servers) automatically during setup.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

logger = logging.getLogger("nasmonitor.discovery")

# Common NAS web / admin ports checked only after SSH (port 22) responds
_NAS_HINT_PORTS: Tuple[Tuple[int, str], ...] = (
    (8006, "Proxmox"),
    (5000, "Synology"),
    (9090, "Cockpit"),
    (80, "HTTP"),
    (443, "HTTPS"),
    (8096, "Jellyfin"),
    (8080, "qBittorrent/Web"),
    (3000, "AdGuard/Web"),
)


@dataclass
class DiscoveredDevice:
    """Represents a discovered SSH-capable host on the local network."""

    ip: str
    port: int = 22
    hostname: str = ""
    ssh_banner: str = ""
    hints: List[str] = field(default_factory=list)

    @property
    def display_label(self) -> str:
        host_part = f" ({self.hostname})" if self.hostname and self.hostname != self.ip else ""
        tags = list(self.hints)
        if self.ssh_banner:
            low = self.ssh_banner.lower()
            if "debian" in low and "Debian" not in tags:
                tags.insert(0, "Debian/OMV")
            elif "ubuntu" in low and "Ubuntu" not in tags:
                tags.insert(0, "Ubuntu")
            elif "freebsd" in low and "FreeBSD/TrueNAS" not in tags:
                tags.insert(0, "FreeBSD/TrueNAS")
            elif "raspbian" in low and "Raspberry Pi" not in tags:
                tags.insert(0, "Raspberry Pi")
        extra = f" · {', '.join(tags[:3])}" if tags else " · SSH"
        return f"{self.ip}{host_part}{extra}"


def _is_private_lan_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
        return addr.is_private and not addr.is_loopback and not addr.is_link_local
    except ValueError:
        return False


def detect_local_ipv4_networks() -> List[ipaddress.IPv4Network]:
    """Return unique private IPv4 /24 networks attached to this machine."""
    found_ips: List[str] = []

    # Primary outbound interface IP (no packets actually sent for UDP connect)
    for target in ("8.8.8.8", "1.1.1.1", "192.168.1.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect((target, 80))
            local_ip = sock.getsockname()[0]
            if _is_private_lan_ip(local_ip) and local_ip not in found_ips:
                found_ips.append(local_ip)
                break
        except OSError:
            continue
        finally:
            sock.close()

    # Additional host interfaces via getaddrinfo
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            cand = str(info[4][0])
            if _is_private_lan_ip(cand) and cand not in found_ips:
                found_ips.append(cand)
    except OSError:
        pass

    networks: List[ipaddress.IPv4Network] = []
    seen: set[str] = set()
    for ip_str in found_ips:
        net = ipaddress.IPv4Network(f"{ip_str}/24", strict=False)
        key = str(net)
        if key not in seen:
            seen.add(key)
            networks.append(net)

    return networks


def _tcp_port_open(ip: str, port: int, timeout: float) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((ip, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def _read_ssh_banner(ip: str, port: int, timeout: float) -> Tuple[bool, str]:
    """Return ``(is_open, ssh_banner)`` for ``ip:port``."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        if sock.connect_ex((ip, port)) != 0:
            return False, ""
        try:
            raw = sock.recv(160)
            banner = raw.decode("utf-8", errors="ignore").splitlines()[0].strip() if raw else ""
        except OSError:
            banner = ""
        return True, banner
    except OSError:
        return False, ""
    finally:
        sock.close()


def probe_host(ip: str, timeout: float = 0.35, ssh_port: int = 22) -> Optional[DiscoveredDevice]:
    """Probe a single IPv4 host for SSH and common NAS management ports."""
    is_open, banner = _read_ssh_banner(ip, ssh_port, timeout)
    if not is_open:
        return None

    hints: List[str] = []
    for port, label in _NAS_HINT_PORTS:
        if _tcp_port_open(ip, port, min(timeout, 0.22)):
            hints.append(label)

    hostname = ""
    try:
        prev_to = socket.getdefaulttimeout()
        try:
            hostname = socket.gethostbyaddr(ip)[0]
        finally:
            socket.setdefaulttimeout(prev_to)
    except (OSError, socket.herror, socket.gaierror):
        hostname = ""

    return DiscoveredDevice(
        ip=ip,
        port=ssh_port,
        hostname=hostname,
        ssh_banner=banner,
        hints=hints,
    )


def discover_lan_nas_devices(
    networks: Optional[Sequence[ipaddress.IPv4Network]] = None,
    *,
    max_workers: int = 64,
    timeout: float = 0.35,
    ssh_port: int = 22,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[DiscoveredDevice]:
    """Scan local /24 network(s) concurrently and return discovered SSH/NAS devices."""
    nets = list(networks) if networks is not None else detect_local_ipv4_networks()
    if not nets:
        return []

    # Limit to at most 2 /24 subnets (508 hosts) so scans complete in ~2-4 seconds
    candidate_ips: List[str] = []
    for net in nets[:2]:
        for host in net.hosts():
            candidate_ips.append(str(host))

    discovered: List[DiscoveredDevice] = []
    with ThreadPoolExecutor(max_workers=max(4, min(max_workers, 96))) as pool:
        futures = {
            pool.submit(probe_host, ip, timeout, ssh_port): ip
            for ip in candidate_ips
        }
        for fut in as_completed(futures):
            if cancel_check is not None and cancel_check():
                for pending in futures:
                    pending.cancel()
                break
            try:
                dev = fut.result()
                if dev is not None:
                    discovered.append(dev)
            except Exception as exc:
                logger.debug("Erro ao sondar host LAN: %s", exc)

    # Sort: hosts with NAS hints/banners first, then by IP address
    discovered.sort(
        key=lambda d: (
            0 if d.hints else 1,
            0 if d.ssh_banner else 1,
            tuple(int(p) for p in d.ip.split(".")) if d.ip.count(".") == 3 else (999,),
        )
    )
    return discovered
