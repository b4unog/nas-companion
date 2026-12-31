"""Tests for config.py: password encryption round-trip, validation, and SSH discovery."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unittest
from tempfile import TemporaryDirectory

from config import AppConfig, ConfigManager, validate_config


class _FakeSSH:
    def __init__(self, stdout: str = "") -> None:
        self._stdout = stdout

    def run(self, command: str, timeout=None):
        return self._stdout, "", 0


class TestConfigManager(unittest.TestCase):
    def test_save_and_load_roundtrip(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            manager = ConfigManager(config_path)

            original = AppConfig(
                host="10.0.0.5",
                password="s3cr3t-pass",
                wol_broadcast="10.0.0.255",
                wol_port=9,
                adguard_url="http://10.0.0.5:3000",
                jellyfin_url="http://10.0.0.5:8096",
                custom_services="ollama, magidonia",
            )
            manager.save(original)

            loaded = manager.load()
            self.assertEqual(loaded.host, "10.0.0.5")
            self.assertEqual(loaded.password, "s3cr3t-pass")
            self.assertEqual(loaded.wol_broadcast, "10.0.0.255")
            self.assertEqual(loaded.adguard_url, "http://10.0.0.5:3000")
            self.assertEqual(loaded.jellyfin_url, "http://10.0.0.5:8096")
            self.assertEqual(loaded.parsed_custom_services(), ["ollama", "magidonia"])

    def test_password_is_encrypted_on_disk(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            manager = ConfigManager(config_path)
            manager.save(AppConfig(password="plain-text-password"))

            raw_contents = config_path.read_text(encoding="utf-8")
            self.assertNotIn("plain-text-password", raw_contents)

    def test_default_config_created_when_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            manager = ConfigManager(config_path)
            config = manager.load()
            self.assertTrue(config_path.exists())
            self.assertEqual(config.port, 22)

    def test_mac_address_roundtrip(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            manager = ConfigManager(config_path)
            manager.save(AppConfig(mac_address="AA:BB:CC:DD:EE:FF"))
            loaded = manager.load()
            self.assertEqual(loaded.mac_address, "AA:BB:CC:DD:EE:FF")

    def test_mac_address_optional(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            manager = ConfigManager(config_path)
            manager.save(AppConfig(mac_address=""))
            loaded = manager.load()
            self.assertEqual(loaded.mac_address, "")

    def test_key_file_follows_config_path(self) -> None:
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            ConfigManager(config_path).save(AppConfig(password="abc"))
            self.assertTrue((Path(tmp) / ".secret.key").exists())

    def test_discover_mac_unpacks_three_tuple(self) -> None:
        """Regression test: SSHClient.run returns (stdout, stderr, exit_code)."""
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            manager = ConfigManager(config_path)
            manager.save(AppConfig(mac_address=""))
            mac = manager.discover_mac(_FakeSSH("aa:bb:cc:dd:ee:ff\n"))
            self.assertEqual(mac, "AA:BB:CC:DD:EE:FF")
            self.assertEqual(manager.load().mac_address, "AA:BB:CC:DD:EE:FF")

    def test_validate_wol_broadcast_and_port(self) -> None:
        ok, _ = validate_config(AppConfig(wol_broadcast="192.168.1.255", wol_port=9))
        self.assertTrue(ok)
        bad_bc, _ = validate_config(AppConfig(wol_broadcast="not-an-ip"))
        self.assertFalse(bad_bc)
        bad_port, _ = validate_config(AppConfig(wol_port=70000))
        self.assertFalse(bad_port)


if __name__ == "__main__":
    unittest.main()
