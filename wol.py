"""
wol.py
======

Wake-on-LAN utilities: MAC validation/normalization, Magic Packet construction,
multi-target UDP broadcast dispatch (directed subnet + global broadcast), and
helpers for diagnosing/enabling Wake-on-LAN on Linux NAS servers via ``ethtool``.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from typing import Dict, List, Tuple

logger = logging.getLogger("nasmonitor.wol")

_MAC_PATTERN = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
_INVALID_MACS = {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}


def normalize_mac(raw: str) -> str:
    """Normalize a MAC string to ``AA:BB:CC:DD:EE:FF`` or return stripped input."""
    if not raw or not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    if _MAC_PATTERN.match(text):
        return text.upper().replace("-", ":")
    clean = re.sub(r"[^0-9A-Fa-f]", "", text)
    if len(clean) == 12:
        return ":".join(clean[i : i + 2] for i in range(0, 12, 2)).upper()
    return text


def is_valid_mac(mac: str) -> bool:
    """Return True if ``mac`` is a valid non-zero unicast/ethernet MAC address."""
    if not mac or not isinstance(mac, str):
        return False
    norm = normalize_mac(mac)
    if not _MAC_PATTERN.match(norm):
        return False
    return norm not in _INVALID_MACS


def build_magic_packet(mac: str) -> bytes:
    """Construct a standard 102-byte Wake-on-LAN magic packet."""
    norm = normalize_mac(mac)
    if not is_valid_mac(norm):
        raise ValueError(f"Endereço MAC inválido: {mac!r}")
    mac_bytes = bytes.fromhex(norm.replace(":", ""))
    return b"\xff" * 6 + mac_bytes * 16


def derive_broadcast_addresses(host: str = "", custom_broadcast: str = "") -> List[str]:
    """Return ordered, deduplicated IPv4 broadcast targets for Wake-on-LAN.

    Sending both to the NAS's directed ``/24`` subnet broadcast (e.g.
    ``192.168.1.255``) and to ``255.255.255.255`` dramatically improves
    reliability on multi-homed hosts (Wi-Fi + Ethernet + Docker/VM bridges).
    Resolves hostnames via DNS when ``host`` is not a literal IPv4 address.
    """
    targets: List[str] = []

    def _add(addr: str) -> None:
        addr = (addr or "").strip()
        if not addr:
            return
        try:
            ipaddress.IPv4Address(addr)
        except ValueError:
            return
        if addr not in targets:
            targets.append(addr)

    _add(custom_broadcast)

    host_clean = (host or "").strip()
    if host_clean:
        resolved_ip = host_clean
        try:
            ipaddress.IPv4Address(resolved_ip)
        except ValueError:
            try:
                resolved_ip = socket.gethostbyname(host_clean)
            except OSError:
                resolved_ip = ""
        if resolved_ip:
            try:
                ip = ipaddress.IPv4Address(resolved_ip)
                if not ip.is_loopback:
                    net = ipaddress.IPv4Network(f"{ip}/24", strict=False)
                    _add(str(net.broadcast_address))
            except ValueError:
                pass

    _add("255.255.255.255")
    return targets


def send_wol_packet(
    mac: str,
    host: str = "",
    broadcast: str = "",
    port: int = 9,
) -> Tuple[bool, List[str], str]:
    """Dispatch a Wake-on-LAN Magic Packet to all derived broadcast targets.

    Returns
    -------
    tuple(success, targets_sent, detail_message)
    """
    norm_mac = normalize_mac(mac)
    if not is_valid_mac(norm_mac):
        return False, [], f"Endereço MAC inválido: '{mac}'"

    magic_packet = build_magic_packet(norm_mac)
    targets = derive_broadcast_addresses(host=host, custom_broadcast=broadcast)
    ports = [port] if port in (7, 9) else [port, 9]
    if 7 not in ports:
        ports.append(7)

    sent_targets: List[str] = []
    errors: List[str] = []

    for target in targets:
        target_ok = False
        for p in ports:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    sock.sendto(magic_packet, (target, p))
                target_ok = True
            except OSError as exc:
                logger.debug("Socket WoL falhou para %s:%d: %s", target, p, exc)
                errors.append(f"{target}:{p} ({exc})")

        if target_ok and target not in sent_targets:
            sent_targets.append(target)

    if sent_targets:
        msg = f"Pacote mágico enviado para {norm_mac} via {', '.join(sent_targets)} (porta {port})."
        logger.info(msg)
        return True, sent_targets, msg

    err_summary = "; ".join(errors[:3]) or "Nenhuma interface de broadcast disponível."
    logger.error("Falha ao enviar pacote WoL para %s: %s", norm_mac, err_summary)
    return False, [], f"Falha ao enviar pacote mágico: {err_summary}"


def parse_ethtool_wol(raw: str) -> Dict[str, object]:
    """Parse ``ethtool <iface>`` output for Wake-on-LAN capability and state."""
    supports_wol = ""
    wake_on = ""
    link_detected = "unknown"
    speed = "—"

    for line in (raw or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Supports Wake-on:"):
            supports_wol = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Wake-on:"):
            wake_on = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Link detected:"):
            link_detected = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Speed:"):
            speed = stripped.split(":", 1)[1].strip()

    return {
        "supports_wol": supports_wol or "—",
        "supports_magic_packet": "g" in supports_wol.lower(),
        "wake_on": wake_on or "—",
        "magic_packet_enabled": "g" in wake_on.lower(),
        "link_detected": link_detected,
        "speed": speed,
    }


def build_wol_systemd_service(iface: str, ethtool_bin: str = "") -> str:
    """Return a portable systemd service unit that persists ``wol g`` across boots and shutdowns."""
    safe_iface = re.sub(r"[^a-zA-Z0-9_.:@-]", "", iface) or "eth0"
    if ethtool_bin and re.match(r"^/[a-zA-Z0-9_./-]+$", ethtool_bin):
        exec_cmd = f"{ethtool_bin} -s {safe_iface} wol g"
    else:
        exec_cmd = f"/bin/sh -c 'ETH=$(command -v ethtool || echo /usr/sbin/ethtool); \"$ETH\" -s {safe_iface} wol g'"
    return (
        "[Unit]\n"
        f"Description=Enable Wake-on-LAN on {safe_iface}\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={exec_cmd}\n"
        f"ExecStop={exec_cmd}\n"
        "RemainAfterExit=yes\n"
        "\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
