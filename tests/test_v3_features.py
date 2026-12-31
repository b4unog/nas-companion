"""Unit tests for NAS Monitor v3.0.0 global features.

Covers:
* Multi-NAS profile management & encrypted secret storage (config.py)
* Persistent SQLite metrics history & Scrutiny-style SMART degradation trends (history.py)
* Internationalization PT-BR / EN / ES (i18n.py)
* SSH TOFU known_hosts fingerprint storage & reset (ssh_client.py)
* ZFS / Btrfs storage pool parsing & systemd/docker log validation (commands.py)
* External alerts dispatcher cooldown & channel detection (alerts_notifier.py)
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import paramiko

import alerts_notifier
import commands
import i18n
import ssh_client
from config import AppConfig, ConfigManager
from history import MetricsHistoryStore


class _DummySSH:
    def __init__(self, stdout: str = "", stderr: str = "", rc: int = 0) -> None:
        self.calls: list[str] = []
        self._stdout = stdout
        self._stderr = stderr
        self._rc = rc

    def run(self, cmd: str, timeout: float = 10.0):
        self.calls.append(cmd)
        return self._stdout, self._stderr, self._rc


class TestV3GlobalFeatures(unittest.TestCase):
    def test_multi_nas_profiles_and_encrypted_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            mgr = ConfigManager(cfg_path)
            cfg = AppConfig(
                profile_name="NAS Casa",
                host="10.0.0.10",
                password="pass-primary",
                alert_telegram_token="123456:SECRET_TG_TOKEN",
                alert_discord_url="https://discord.com/api/webhooks/999/SECRET_HOOK",
            )
            p2_id = cfg.add_profile("Raspberry Pi", "10.0.0.20", password="pass-rpi")
            self.assertEqual(cfg.host, "10.0.0.20")
            self.assertEqual(len(cfg.profiles), 2)
            mgr.save(cfg)

            raw_disk = cfg_path.read_text(encoding="utf-8")
            self.assertNotIn("pass-primary", raw_disk)
            self.assertNotIn("pass-rpi", raw_disk)
            self.assertNotIn("SECRET_TG_TOKEN", raw_disk)
            self.assertNotIn("SECRET_HOOK", raw_disk)

            loaded = mgr.load()
            self.assertEqual(loaded.host, "10.0.0.20")
            self.assertEqual(loaded.password, "pass-rpi")
            self.assertEqual(loaded.alert_telegram_token, "123456:SECRET_TG_TOKEN")

            # Switch back to primary profile
            self.assertTrue(loaded.switch_profile("default"))
            self.assertEqual(loaded.host, "10.0.0.10")
            self.assertEqual(loaded.password, "pass-primary")

            # Delete second profile cleanly
            self.assertTrue(loaded.delete_profile(p2_id))
            self.assertEqual(len(loaded.profiles), 1)
            # Cannot delete last remaining profile
            self.assertFalse(loaded.delete_profile("default"))

    def test_sqlite_history_and_smart_degradation_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MetricsHistoryStore(Path(tmp) / "metrics.db")
            base_ts = 1_750_000_000.0

            for i in range(6):
                snap = {
                    "cpu": {"usage_percent": 20.0 + i * 5.0, "temperature_c": 42.0 + i},
                    "ram": {"percent": 35.0 + i},
                    "network": {"rx_speed_bps": 100_000.0 * (i + 1), "tx_speed_bps": 250_000.0 * (i + 1)},
                    "power": {"total_watts": 25.0 + i * 0.5},
                    "disks": [
                        {
                            "device": "/dev/sda",
                            "serial": "SER1",
                            "temperature_c": 34 + i,
                            "reallocated_sectors": 1 + (i // 2),  # increases from 1 -> 3!
                            "pending_sectors": 0,
                            "offline_uncorrectable": 0,
                            "health": "PASSED",
                        }
                    ],
                }
                self.assertTrue(store.record_snapshot("default", snap, now_ts=base_ts + i * 300, force=True))

            series = store.query_system_series("default", range_key="24h", now_ts=base_ts + 2000)
            self.assertEqual(len(series), 6)
            self.assertAlmostEqual(series[-1]["cpu_pct"], 45.0)

            summary = store.query_summary("default", range_key="24h", now_ts=base_ts + 2000)
            self.assertEqual(summary["samples"], 6)
            self.assertAlmostEqual(summary["max_cpu"], 45.0)

            trends = store.detect_smart_trends("default", days=7, now_ts=base_ts + 2000)
            self.assertEqual(len(trends), 1)
            self.assertEqual(trends[0]["device"], "/dev/sda")
            self.assertEqual(trends[0]["reallocated_delta"], 2)
            self.assertTrue(trends[0]["degrading"])

    def test_i18n_pt_en_es_switching(self) -> None:
        try:
            i18n.set_language("pt_BR")
            self.assertEqual(i18n.tr("nav.storage"), "Armazenamento")
            i18n.set_language("en")
            self.assertEqual(i18n.tr("nav.storage"), "Storage")
            i18n.set_language("es")
            self.assertEqual(i18n.tr("nav.storage"), "Almacenamiento")
        finally:
            i18n.set_language("pt_BR")

    def test_ssh_tofu_fingerprint_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kh = Path(tmp) / "known_hosts"
            key = paramiko.RSAKey.generate(2048)
            hk = paramiko.HostKeys()
            hk.add("10.0.0.55", key.get_name(), key)
            hk.save(str(kh))

            fp = ssh_client.get_saved_host_fingerprint("10.0.0.55", 22, known_hosts_path=kh)
            self.assertIn("SHA256:", fp)
            self.assertTrue(ssh_client.reset_saved_host_key("10.0.0.55", 22, known_hosts_path=kh))
            self.assertEqual(ssh_client.get_saved_host_fingerprint("10.0.0.55", 22, known_hosts_path=kh), "")

    def test_zfs_btrfs_parsing_and_service_action_validation(self) -> None:
        raw = (
            "ZFS|tank\t4000000000000\t1200000000000\t2800000000000\tONLINE\t4%\t1.00x\n"
            "BTRFS|Label: 'media'  uuid: 1234abcd-5678-90ef-1234-567890abcdef\n"
            "BTRFS|\tTotal devices 2 FS bytes used 512.00GiB\n"
        )
        pools = commands._parse_storage_pools_section(raw)
        self.assertEqual(len(pools), 2)
        self.assertEqual(pools[0]["engine"], "ZFS")
        self.assertEqual(pools[0]["name"], "tank")
        self.assertEqual(pools[0]["health"], "ONLINE")
        self.assertEqual(pools[1]["engine"], "Btrfs")
        self.assertEqual(pools[1]["name"], "media")

        fake = _DummySSH(stdout="smbd\n", rc=0)
        msg = commands.systemd_service_action(fake, "SMB", "restart")
        self.assertIn("reiniciado", msg)
        with self.assertRaises(ValueError):
            commands.systemd_service_action(fake, "SMB; rm -rf /", "restart")
        with self.assertRaises(ValueError):
            commands.fetch_docker_logs(fake, "bad;container")

    def test_external_alert_dispatcher_channel_detection(self) -> None:
        empty_cfg = AppConfig()
        self.assertFalse(alerts_notifier.ExternalAlertDispatcher.has_any_channel(empty_cfg))
        ntfy_cfg = AppConfig(alert_webhook_url="https://ntfy.sh/test-nas")
        self.assertTrue(alerts_notifier.ExternalAlertDispatcher.has_any_channel(ntfy_cfg))

    def test_silent_smart_ata_device_fault_and_udma_crc_detection(self) -> None:
        """Regression test for WD Purple-style silent failure: SMART PASSED + 0 bad sectors,
        but 1313 ATA errors & Device Fault in SMART error log."""
        raw_wd = (
            "Device Model:     WDC WD30PURZ-85GU6Y0\n"
            "Serial Number:    SN-TEST-0001\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE\n"
            "  5 Reallocated_Sector_Ct   0x0033   200   200   140    Pre-fail  Always       -       0\n"
            "194 Temperature_Celsius     0x0022   117   096   000    Old_age   Always       -       33\n"
            "197 Current_Pending_Sector  0x0032   200   200   000    Old_age   Always       -       0\n"
            "198 Offline_Uncorrectable   0x0030   100   253   000    Old_age   Offline      -       0\n"
            "199 UDMA_CRC_Error_Count    0x0032   200   200   000    Old_age   Always       -       0\n"
            "ATA Error Count: 1313 (device log contains only the most recent five errors)\n"
            "  04 61 02 00 00 00 a0  Device Fault; Error: ABRT\n"
        )
        smart = commands._parse_single_smart(raw_wd)
        self.assertEqual(smart["health"], "PASSED")
        self.assertEqual(smart["ata_error_count"], 1313)
        self.assertTrue(smart["smart_device_fault"])
        lvl, lbl = commands._evaluate_disk_status(smart)
        self.assertEqual(lvl, "red")
        self.assertIn("Device Fault", lbl)
        reason = commands._build_disk_status_reason(smart)
        self.assertIn("Device Fault", reason)
        self.assertIn("1313", reason)

        # UDMA CRC cable error alone -> orange attention alert
        raw_crc = (
            "Device Model:     Test Disk\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE\n"
            "199 UDMA_CRC_Error_Count    0x0032   200   200   000    Old_age   Always       -       4\n"
        )
        smart_crc = commands._parse_single_smart(raw_crc)
        self.assertEqual(smart_crc["udma_crc_errors"], 4)
        lvl_crc, lbl_crc = commands._evaluate_disk_status(smart_crc)
        self.assertEqual(lvl_crc, "yellow")
        self.assertIn("CRC", lbl_crc)

    def test_storage_health_dmesg_missing_mount_failed_fsck_and_readonly(self) -> None:
        disk_health_raw = (
            "[Mon Dec 28 05:13:17 2026] ata2.00: failed command: WRITE FPDMA QUEUED\n"
            "[Mon Dec 28 05:13:17 2026] ata2.00: status: { DRDY DF ERR }\n"
            "[Mon Dec 28 05:13:17 2026] ata2.00: error: { IDNF }\n"
            "[Mon Dec 28 05:23:28 2026] I/O error, dev sdb, sector 2052 op 0x0:(READ)\n"
            "[Mon Dec 28 05:23:28 2026] EXT4-fs error (device sdb1): Cannot read block bitmap\n"
            "---FSTAB---\n"
            "UUID=root-uuid / ext4 errors=remount-ro 0 1\n"
            "/dev/disk/by-uuid/missing-uuid /srv/missing ext4 defaults,nofail 0 2\n"
            "/dev/disk/by-uuid/ro-crash /srv/crashed ext4 defaults,nofail 0 2\n"
            "/dev/disk/by-uuid/ro-manual /srv/readonly_ok ext4 ro,noload,nofail 0 0\n"
            "/dev/disk/by-uuid/noauto-disk /srv/optional ext4 defaults,noauto 0 0\n"
            "---FAILED_FSCK---\n"
            "systemd-fsck@dev-disk-by\\x2duuid-missing.service loaded failed failed File System Check\n"
        )
        mounts_raw = (
            "/dev/sda1 / ext4 rw,relatime 0 0\n"
            "/dev/sdb1 /srv/crashed ext4 ro,relatime 0 0\n"
            "/dev/sdc1 /srv/readonly_ok ext4 ro,relatime,norecovery 0 0\n"
        )
        health = commands._parse_storage_health(disk_health_raw, mounts_raw)

        # Kernel I/O errors detected for /dev/sdb and ata2
        devs = {e["device"]: e for e in health["kernel_io_errors"]}
        self.assertIn("/dev/sdb", devs)
        self.assertIn("I/O error", devs["/dev/sdb"]["kinds"])
        self.assertIn("ata2", devs)
        self.assertIn("IDNF (erro de escrita/setor)", devs["ata2"]["kinds"])

        # Missing mount detected (noauto ignored!)
        missing_mps = [m["mount"] for m in health["missing_mounts"]]
        self.assertEqual(missing_mps, ["/srv/missing"])

        # Failed fsck unit detected
        self.assertEqual(len(health["failed_fsck_units"]), 1)

        # Read-only mounts distinguish unexpected crash vs intentional fstab ro
        ro_map = {r["mount"]: r for r in health["readonly_mounts"]}
        self.assertFalse(ro_map["/srv/crashed"]["intentional"])
        self.assertTrue(ro_map["/srv/readonly_ok"]["intentional"])

        # Verify DashboardWidget._compute_alerts surfaces all critical storage alerts
        from PySide6.QtWidgets import QApplication
        import dashboard

        app = QApplication.instance() or QApplication([])
        dash = dashboard.Dashboard()
        try:
            snap = {
                "cpu": {"temperature_c": 40.0},
                "ram": {"percent": 25.0},
                "disks": [
                    {
                        "device": "/dev/sdb",
                        "temperature_c": 33,
                        "health": "PASSED",
                        "reallocated_sectors": 0,
                        "pending_sectors": 0,
                        "offline_uncorrectable": 0,
                        "ata_error_count": 1313,
                        "udma_crc_errors": 2,
                        "nvme_media_errors": 0,
                        "smart_device_fault": True,
                        "kernel_io_errors": 2,
                    }
                ],
                "storage_health": health,
            }
            alerts = dash._compute_alerts(snap)
            joined = "\n".join(alerts)
            self.assertIn("SMART Device Fault", joined)
            self.assertIn("1313 erros ATA", joined)
            self.assertIn("UDMA CRC", joined)
            self.assertIn("Kernel I/O (/dev/sdb)", joined)
            self.assertIn("Falha de montagem: /srv/missing", joined)
            self.assertIn("Falha no boot (fsck/mount)", joined)
            self.assertIn("/srv/crashed", joined)
            # Intentional ro mount must NOT trigger critical crash alert
            self.assertNotIn("/srv/readonly_ok", joined)
        finally:
            dash.deleteLater()
            app.processEvents()

    def test_extra_silent_smart_predictors_and_seagate_packed_timeout(self) -> None:
        raw_hdd = (
            "Device Model:     ST4000VN008-2DR166\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE\n"
            "  9 Power_On_Hours          0x0032   080   080   000    Old_age   Always       -       17532\n"
            " 10 Spin_Retry_Count        0x0013   100   100   097    Pre-fail  Always       -       2\n"
            " 11 Calibration_Retry_Count 0x0032   100   100   000    Old_age   Always       -       1\n"
            "184 End-to-End_Error        0x0032   100   100   099    Old_age   Always       -       1\n"
            "187 Reported_Uncorrect      0x0032   098   098   000    Old_age   Always       -       3\n"
            "188 Command_Timeout         0x0032   100   099   000    Old_age   Always       -       4295032833\n"
            "193 Load_Cycle_Count        0x0032   050   050   000    Old_age   Always       -       350000\n"
            "200 Multi_Zone_Error_Rate   0x0008   100   100   000    Old_age   Offline      -       12\n"
        )
        smart = commands._parse_single_smart(raw_hdd)
        self.assertEqual(smart["spin_retry_count"], 2)
        self.assertEqual(smart["calibration_retry_count"], 1)
        self.assertEqual(smart["end_to_end_error"], 1)
        self.assertEqual(smart["reported_uncorrect"], 3)
        # Seagate 48-bit packed 4295032833 (0x100010001) -> lower 16 bits == 1
        self.assertEqual(smart["command_timeout"], 1)
        self.assertEqual(smart["load_cycle_count"], 350000)
        self.assertEqual(smart["multi_zone_errors"], 12)
        lvl, lbl = commands._evaluate_disk_status(smart)
        self.assertEqual(lvl, "red")
        self.assertIn("🔴", lbl)

        # NVMe Critical Warning + low Available Spare
        raw_nvme = (
            "Model Number: Samsung SSD 980 PRO\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "Critical Warning: 0x04\n"
            "Temperature: 42 Celsius\n"
            "Available Spare: 5%\n"
            "Available Spare Threshold: 10%\n"
            "Percentage Used: 92%\n"
            "Power On Hours: 10,000\n"
            "Media and Data Integrity Errors: 0\n"
        )
        nvme = commands._parse_single_smart(raw_nvme)
        self.assertEqual(nvme["nvme_critical_warning"], 4)
        self.assertEqual(nvme["nvme_available_spare"], 5)
        self.assertEqual(nvme["nvme_spare_threshold"], 10)
        self.assertEqual(commands._evaluate_disk_status(nvme)[0], "red")

        # dmesg SATA link reset + DID_BAD_TARGET
        sh = commands._parse_storage_health(
            "[Dec 30] ata2: hard resetting link\n"
            "[Dec 30] ata2: link is slow to respond, please be patient (ready=0)\n"
            "[Dec 30] sd 1:0:0:0: [sdb] FAILED Result: hostbyte=DID_BAD_TARGET\n"
        )
        dev_map = {e["device"]: e for e in sh["kernel_io_errors"]}
        self.assertIn("Reset/instabilidade link SATA", dev_map["ata2"]["kinds"])
        self.assertIn("Disco expulso do barramento", dev_map["/dev/sdb"]["kinds"])

    def test_disk_lifespan_estimator_hours_days_months_years(self) -> None:
        self.assertEqual(commands.format_hours_long(14), "14 horas")
        self.assertEqual(commands.format_hours_long(54), "2 dias, 6 horas")
        self.assertEqual(commands.format_hours_long(1500), "2 meses, 1 dia")
        self.assertEqual(commands.format_hours_long(46452), "5 anos, 3 meses, 18 dias")
        self.assertEqual(commands.format_hours_compact(46452), "5a 3m")
        self.assertEqual(commands.format_hours_compact(1500), "2m 1d")

        # 1) Healthy new HDD (~1 year used -> ~4 years left)
        new_hdd = commands._default_smart()
        new_hdd.update({"health": "PASSED", "power_on_hours": 8766})
        est_new = commands.estimate_disk_lifespan(new_hdd, "HDD")
        self.assertEqual(est_new["life_level"], "green")
        self.assertEqual(est_new["age_human"], "1 ano")
        self.assertIn("4 anos", est_new["remaining_human"])
        self.assertIn("4a", est_new["remaining_short"])

        # 2) Healthy >5y HDD -> "Hora extra" (yellow, honest)
        old_ok = commands._default_smart()
        old_ok.update({"health": "PASSED", "power_on_hours": 50000})
        est_old = commands.estimate_disk_lifespan(old_ok, "HDD")
        self.assertEqual(est_old["life_level"], "yellow")
        self.assertIn("Hora extra", est_old["remaining_short"])

        # 3) Failing WD Purple (Device Fault) -> critical < 30 days
        dying = commands._default_smart()
        dying.update({"health": "PASSED", "power_on_hours": 46452, "smart_device_fault": True, "ata_error_count": 1313})
        est_dying = commands.estimate_disk_lifespan(dying, "HDD")
        self.assertEqual(est_dying["life_level"], "red")
        self.assertEqual(est_dying["remaining_hours"], 0)
        self.assertIn("Crítico", est_dying["remaining_short"])

        # 4) SSD with 80% remaining after 8766h (20% used in 1y -> ~4y left)
        ssd = commands._default_smart()
        ssd.update({"health": "PASSED", "power_on_hours": 8766, "ssd_life_remaining": "80%", "ssd_wear_level": "20%"})
        est_ssd = commands.estimate_disk_lifespan(ssd, "SSD")
        self.assertEqual(est_ssd["life_level"], "green")
        self.assertIn("4 anos", est_ssd["remaining_human"])
        self.assertIn("80%", est_ssd["remaining_human"])

        # 5) Regression: Seagate Nytro XF1230 Enterprise SSD (89% life, 16 historical timeouts, 1 realloc)
        # must NOT be flagged as < 30 days critical!
        nytro_raw = (
            "Device Model:     XF1230-1A0960\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE\n"
            "  5 Reallocated_Sector_Ct   0x0032   100   100   036    Old_age   Always       -       1\n"
            "  9 Power_On_Hours          0x0032   067   067   000    Old_age   Always       -       29603\n"
            "188 Command_Timeout         0x0032   100   100   000    Old_age   Always       -       16\n"
            "194 Temperature_Celsius     0x0002   066   052   000    Old_age   Always       -       34\n"
            "231 SSD_Life_Left_Perc      0x0033   089   089   001    Pre-fail  Always       -       89\n"
            "SMART Error Log Version: 1\n"
            "ATA Error Count: 1\n"
            "  04 61 02 00 00 00 a0  Device Fault; Error: ABRT\n"
        )
        nytro_smart = commands._parse_single_smart(nytro_raw)
        # Register dump after SMART Error Log must NOT produce bogus '61 (Fault;)' attribute
        self.assertEqual(nytro_smart["smart_failing_attrs"], [])

        # Without Device Fault, Nytro SSD should be yellow attention with years of life left
        nytro_clean_raw = nytro_raw.replace("Device Fault; Error: ABRT", "Error: ABRT")
        nytro_ok = commands._parse_single_smart(nytro_clean_raw)
        self.assertEqual(commands._evaluate_disk_status(nytro_ok)[0], "yellow")
        est_nytro = commands.estimate_disk_lifespan(nytro_ok, "SSD")
        self.assertNotEqual(est_nytro["life_level"], "red")
        self.assertGreater(est_nytro["remaining_hours"], 20000)


if __name__ == "__main__":
    unittest.main()
