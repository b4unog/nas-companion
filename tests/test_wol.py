"""Tests for wol.py: MAC validation, magic packet format, broadcast targets, ethtool parsing."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unittest

import wol


class TestWol(unittest.TestCase):
    def test_normalize_and_validate_mac(self) -> None:
        self.assertEqual(wol.normalize_mac("aa-bb-cc-dd-ee-ff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(wol.normalize_mac("aabbccddeeff"), "AA:BB:CC:DD:EE:FF")
        self.assertTrue(wol.is_valid_mac("AA:BB:CC:DD:EE:FF"))
        self.assertFalse(wol.is_valid_mac("00:00:00:00:00:00"))
        self.assertFalse(wol.is_valid_mac("FF:FF:FF:FF:FF:FF"))
        self.assertFalse(wol.is_valid_mac("invalid"))

    def test_build_magic_packet(self) -> None:
        pkt = wol.build_magic_packet("01:23:45:67:89:AB")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:], bytes.fromhex("0123456789AB") * 16)

    def test_derive_broadcast_addresses(self) -> None:
        targets = wol.derive_broadcast_addresses(host="192.168.1.100")
        self.assertEqual(targets, ["192.168.1.255", "255.255.255.255"])

        custom = wol.derive_broadcast_addresses(
            host="192.168.1.100",
            custom_broadcast="10.0.0.255",
        )
        self.assertEqual(custom, ["10.0.0.255", "192.168.1.255", "255.255.255.255"])

    def test_parse_ethtool_wol(self) -> None:
        sample = (
            "Settings for enp2s0:\n"
            "\tSpeed: 1000Mb/s\n"
            "\tSupports Wake-on: pumbg\n"
            "\tWake-on: g\n"
            "\tLink detected: yes\n"
        )
        parsed = wol.parse_ethtool_wol(sample)
        self.assertTrue(parsed["supports_magic_packet"])
        self.assertTrue(parsed["magic_packet_enabled"])
        self.assertEqual(parsed["speed"], "1000Mb/s")

    def test_build_wol_systemd_service(self) -> None:
        unit = wol.build_wol_systemd_service("enp2s0")
        self.assertIn("ExecStart=", unit)
        self.assertIn("ExecStop=", unit)
        self.assertIn("-s enp2s0 wol g", unit)
        self.assertIn("WantedBy=multi-user.target", unit)

        explicit = wol.build_wol_systemd_service("enp2s0", ethtool_bin="/usr/sbin/ethtool")
        self.assertIn("ExecStart=/usr/sbin/ethtool -s enp2s0 wol g", explicit)


if __name__ == "__main__":
    unittest.main()
