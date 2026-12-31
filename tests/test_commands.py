"""Tests for commands.py parsing helpers, using a fake SSHClient."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unittest

import commands


class FakeSSHClient:
    """Minimal stand-in for ssh_client.SSHClient driven by a command->output map."""

    def __init__(self, responses: dict) -> None:
        self._responses = responses

    def run(self, command: str, timeout=None, **kwargs):
        for key, value in self._responses.items():
            if key in command:
                return value, "", 0
        return "", "", 0


class TestParsers(unittest.TestCase):
    def test_format_uptime(self) -> None:
        self.assertEqual(commands._format_uptime(59), "0m")
        self.assertEqual(commands._format_uptime(90), "1m")
        self.assertEqual(commands._format_uptime(3661), "1h 1m")
        self.assertEqual(commands._format_uptime(90000), "1d 1h 0m")

    def test_get_ram_info_meminfo(self) -> None:
        fake = FakeSSHClient(
            {
                "/proc/meminfo": (
                    "MemTotal:        8000000 kB\n"
                    "MemFree:         2000000 kB\n"
                    "MemAvailable:    4000000 kB\n"
                    "Buffers:          500000 kB\n"
                    "Cached:          1500000 kB\n"
                    "SwapTotal:       2000000 kB\n"
                    "SwapFree:        1500000 kB\n"
                )
            }
        )
        result = commands.get_ram_info(fake)
        self.assertEqual(result["total_bytes"], 8000000 * 1024)
        self.assertEqual(result["used_bytes"], 4000000 * 1024)
        self.assertEqual(result["percent"], 50.0)
        self.assertEqual(result["swap_used_bytes"], 500000 * 1024)

    def test_parse_services_section_no_false_positives(self) -> None:
        """Regression test: one active unit must NOT mark all services active."""
        raw = (
            "smbd=active\n"
            "samba=inactive\n"
            "nfs-kernel-server=inactive\n"
            "nfs-server=inactive\n"
            "docker=active\n"
            "ssh=active\n"
            "AdGuardHome=active\n"
            "jellyfin=inactive\n"
            "ollama=active\n"
            "magidonia=active\n"
        )
        result = commands._parse_services_section(raw, custom_services=["magidonia", "other_svc"])
        self.assertTrue(result["SMB"])
        self.assertFalse(result["NFS"])
        self.assertTrue(result["Docker"])
        self.assertTrue(result["SSH"])
        self.assertTrue(result["AdGuard Home"])
        self.assertFalse(result["Jellyfin"])
        self.assertTrue(result["Ollama"])
        self.assertTrue(result["magidonia"])
        self.assertFalse(result["other_svc"])

    def test_parse_single_smart_sata(self) -> None:
        raw = (
            "Device Model:     WDC WD40EFRX-68N32N0\n"
            "Serial Number:    WD-WCC7K1234567\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      "
            "UPDATED  WHEN_FAILED RAW_VALUE\n"
            "  5 Reallocated_Sector_Ct   0x0033   200   200   140    Pre-fail  "
            "Always       -       0\n"
            "  9 Power_On_Hours          0x0032   067   067   000    Old_age   "
            "Always       -       29200\n"
            " 12 Power_Cycle_Count       0x0032   099   099   000    Old_age   "
            "Always       -       45\n"
            "194 Temperature_Celsius     0x0022   115   103   000    Old_age   "
            "Always       -       37 (Min/Max 18/45)\n"
            "197 Current_Pending_Sector  0x0032   200   200   000    Old_age   "
            "Always       -       0\n"
        )
        smart = commands._parse_single_smart(raw)
        self.assertEqual(smart["model"], "WDC WD40EFRX-68N32N0")
        self.assertEqual(smart["health"], "PASSED")
        self.assertEqual(smart["temperature_c"], 37)
        self.assertEqual(smart["power_on_hours"], 29200)
        self.assertEqual(smart["power_cycle_count"], 45)
        self.assertEqual(smart["reallocated_sectors"], 0)
        self.assertEqual(smart["pending_sectors"], 0)
        level, _ = commands._evaluate_disk_status(smart)
        self.assertEqual(level, "green")

    def test_parse_single_smart_standby_and_empty(self) -> None:
        standby = commands._parse_single_smart("Device is in STANDBY mode, exit(2)")
        self.assertEqual(standby["health"], "STANDBY")
        self.assertEqual(commands._evaluate_disk_status(standby)[0], "green")

        empty = commands._parse_single_smart("")
        self.assertEqual(empty["model"], "—")
        self.assertEqual(empty["health"], "Unknown")
        self.assertEqual(commands._evaluate_disk_status(empty)[0], "yellow")

    def test_evaluate_disk_status_critical_cases(self) -> None:
        failed = {
            "health": "FAILED",
            "temperature_c": 30,
            "pending_sectors": 0,
            "reallocated_sectors": 0,
        }
        self.assertEqual(commands._evaluate_disk_status(failed)[0], "red")

        pending = {
            "health": "PASSED",
            "temperature_c": 30,
            "pending_sectors": 1,
            "reallocated_sectors": 0,
        }
        self.assertEqual(commands._evaluate_disk_status(pending)[0], "red")

        hot = {
            "health": "PASSED",
            "temperature_c": 55,
            "pending_sectors": 0,
            "reallocated_sectors": 0,
            "offline_uncorrectable": 0,
        }
        self.assertEqual(commands._evaluate_disk_status(hot)[0], "red")

        offline_unc = {
            "health": "PASSED",
            "temperature_c": 35,
            "pending_sectors": 0,
            "reallocated_sectors": 0,
            "offline_uncorrectable": 1,
        }
        lvl_unc, lbl_unc = commands._evaluate_disk_status(offline_unc)
        self.assertEqual(lvl_unc, "red")
        self.assertIn("🔴", lbl_unc)

        # Low reallocated sectors (1..9) with SMART PASSED -> orange/yellow attention
        low_realloc = {
            "health": "PASSED",
            "temperature_c": 33,
            "pending_sectors": 0,
            "reallocated_sectors": 1,
            "offline_uncorrectable": 0,
        }
        lvl_low, lbl_low = commands._evaluate_disk_status(low_realloc)
        self.assertEqual(lvl_low, "yellow")
        self.assertIn("🟠", lbl_low)

        # High reallocated sectors (>= 10) -> critical red
        high_realloc = {
            "health": "PASSED",
            "temperature_c": 33,
            "pending_sectors": 0,
            "reallocated_sectors": 10,
            "offline_uncorrectable": 0,
        }
        lvl_high, lbl_high = commands._evaluate_disk_status(high_realloc)
        self.assertEqual(lvl_high, "red")
        self.assertIn("🔴", lbl_high)

    def test_parse_docker_section(self) -> None:
        raw = (
            "abc123|adguardhome|Up 3 days|adguard/adguardhome:latest|0.0.0.0:3000->3000/tcp\n"
            "def456|jellyfin|Exited (0) 2 hours ago|jellyfin/jellyfin:latest|\n"
        )
        stats = "abc123|1.25%|120MiB / 8GiB\n"
        res = commands._parse_docker_section(raw, stats)
        self.assertTrue(res["installed"])
        self.assertEqual(res["running_containers"], 1)
        self.assertEqual(res["stopped_containers"], 1)
        self.assertEqual(res["total_containers"], 2)
        self.assertEqual(res["containers"][0]["cpu"], "1.25%")

    def test_docker_container_action_validation(self) -> None:
        fake = FakeSSHClient({"docker restart": "adguardhome"})
        msg = commands.docker_container_action(fake, "adguardhome", "restart")
        self.assertIn("adguardhome", msg)

        with self.assertRaises(ValueError):
            commands.docker_container_action(fake, "adguard; rm -rf /", "restart")

        with self.assertRaises(ValueError):
            commands.docker_container_action(fake, "adguardhome", "rm")

    def test_collect_all_fast_vs_slow_and_fetch_time(self) -> None:
        sample = (
            "===SYS===\n"
            "nas-omv\n"
            "6.12.0-amd64\n"
            "x86_64\n"
            "86400.00 1000.00\n"
            "2026-12-01 21:00:00|-03\n"
            "PRETTY_NAME=\"Debian GNU/Linux 13 (trixie)\"\n"
            "13\n"
            "OMV_VER:8.0.1-1\n"
            "0.15 0.20 0.25 1/120 500\n"
            "===CPU===\n"
            "model name : Intel(R) Core(TM) i3\n"
            "45000\n"
            "cpu  100 10 20 800 5 0 0 0 0 0\n"
            "===MEM===\n"
            "MemTotal: 4000000 kB\n"
            "MemAvailable: 2000000 kB\n"
            "===NET===\n"
            "IFACE:enp2s0\n"
            "STATE:up\n"
            "SPEED:1000\n"
            "RX_BYTES:1048576\n"
            "TX_BYTES:524288\n"
            "192.168.1.100\n"
            "aa:bb:cc:dd:ee:ff\n"
            "===SVC===\n"
            "ssh=active\n"
            "AdGuardHome=active\n"
            "jellyfin=inactive\n"
            "===DOCKER===\n"
            "DOCKER_INSTALLED_EMPTY\n"
        )
        fake = FakeSSHClient({"===SYS===": sample})
        snap = commands.collect_all(fake, include_slow=False)
        self.assertEqual(snap["system"]["hostname"], "nas-omv")
        self.assertEqual(snap["system"]["omv_full_name"], "OpenMediaVault 8.0.1-1")
        self.assertEqual(snap["cpu"]["temperature_c"], 45.0)
        self.assertEqual(snap["network"]["mac_address"], "AA:BB:CC:DD:EE:FF")
        self.assertTrue(snap["services"]["SSH"])
        self.assertTrue(snap["services"]["AdGuard Home"])
        self.assertFalse(snap["services"]["Jellyfin"])
        self.assertIn("fetch_time_ms", snap)
        self.assertFalse(snap["is_slow_refresh"])
        self.assertNotIn("disks", snap)

    def test_format_speed_bps_scales_units(self) -> None:
        self.assertEqual(commands.format_speed_bps(0), "0 B/s")
        self.assertEqual(commands.format_speed_bps(512), "512 B/s")
        self.assertEqual(commands.format_speed_bps(16 * 1024), "16.0 KB/s")
        self.assertEqual(commands.format_speed_bps(2.5 * 1024 * 1024), "2.50 MB/s")

    def test_parse_torrent_qbittorrent_transfer_and_states(self) -> None:
        raw = (
            "QBIT_ACTIVE\n"
            'QBIT_TRANSFER:{"dl_info_speed": 262144, "up_info_speed": 120177, '
            '"dl_info_data": 15965511713, "up_info_data": 387383590}\n'
            'QBIT_STATES: 1 "state":"downloading"; 1 "state":"forcedUP"; '
            '5 "state":"stalledUP"; 1 "state":"stoppedUP"; 1 "state":"uploading";\n'
        )
        res = commands._parse_torrent_section(raw)
        self.assertEqual(res["service"], "qBittorrent")
        self.assertEqual(res["status"], "Ativo")
        self.assertEqual(res["active_downloads"], 1)
        self.assertEqual(res["active_uploads"], 2)
        self.assertEqual(res["paused_torrents"], 1)
        self.assertEqual(res["torrents_count"], 9)
        self.assertEqual(res["download_speed_human"], "256.0 KB/s")
        self.assertEqual(res["upload_speed_human"], "117.4 KB/s")
        self.assertEqual(res["session_download_bytes"], 15965511713)
        self.assertEqual(res["session_upload_bytes"], 387383590)
        self.assertEqual(res["session_download_human"], "14.87 GB")
        self.assertEqual(res["session_upload_human"], "369.4 MB")

    def test_parse_torrent_qbittorrent_fallback_when_auth_required(self) -> None:
        raw = "QBIT_ACTIVE\nQBIT_TRANSFER:Forbidden\n"
        res = commands._parse_torrent_section(raw)
        self.assertEqual(res["service"], "qBittorrent")
        self.assertEqual(res["status"], "Ativo")
        self.assertEqual(res["download_speed_human"], "—")
        self.assertEqual(res["upload_speed_human"], "—")

    def test_collect_all_preserves_smartctl_section_headers(self) -> None:
        """Regression test: smartctl prints '=== START OF INFORMATION SECTION ==='
        which must NOT hijack the top-level section splitter."""
        sample = (
            "===SYS===\n"
            "nas\n6.12\nx86_64\n100.0 50.0\n2026-12-03 12:00:00|-03\n"
            "===DISKS===\n"
            'NAME="sdb" SIZE="3000592982016" MODEL="WDC WD30PURZ" SERIAL="123" TYPE="disk" TRAN="sata" ROTA="1"\n'
            "===SMART===\n"
            "===DISK:/dev/sdb===\n"
            "smartctl 7.4\n"
            "=== START OF INFORMATION SECTION ===\n"
            "Device Model:     WDC WD30PURZ-85GU6Y0\n"
            "Serial Number:    WD-123\n"
            "=== START OF READ SMART DATA SECTION ===\n"
            "SMART overall-health self-assessment test result: PASSED\n"
            "  5 Reallocated_Sector_Ct   0x0033   200   200   140    Pre-fail  Always       -       0\n"
            "  9 Power_On_Hours          0x0032   090   090   000    Old_age   Always       -       5000\n"
            "194 Temperature_Celsius     0x0022   115   103   000    Old_age   Always       -       34\n"
            "197 Current_Pending_Sector  0x0032   200   200   000    Old_age   Always       -       0\n"
            "===SENSORS===\n"
        )
        fake = FakeSSHClient({"===SYS===": sample})
        snap = commands.collect_all(fake, include_slow=True)
        self.assertEqual(len(snap["disks"]), 1)
        disk = snap["disks"][0]
        self.assertEqual(disk["device"], "/dev/sdb")
        self.assertEqual(disk["temperature_c"], 34)
        self.assertEqual(disk["health"], "PASSED")
        self.assertEqual(disk["status_level"], "green")
        self.assertIn("saudável", disk["status_reason"].lower())

    def test_disk_status_reason_and_smart_action_validation(self) -> None:
        reason = commands._build_disk_status_reason({
            "health": "PASSED",
            "reallocated_sectors": 1,
            "pending_sectors": 0,
            "offline_uncorrectable": 0,
            "temperature_c": 33,
        })
        self.assertIn("1 setor(es) realocado(s)", reason)

        fake = FakeSSHClient({"smartctl": "SMART OK"})
        self.assertIn("SMART OK", commands.get_disk_full_smart(fake, "/dev/sda"))
        self.assertIn("SMART OK", commands.run_disk_smart_long_test(fake, "/dev/sda"))
        with self.assertRaises(ValueError):
            commands.get_disk_full_smart(fake, "/dev/sda; rm -rf /")
        with self.assertRaises(ValueError):
            commands.run_disk_smart_short_test(fake, "badpath")
        with self.assertRaises(ValueError):
            commands.run_disk_smart_long_test(fake, "/dev/sda && id")

    def test_disk_maintenance_and_hdparm_helpers(self) -> None:
        fake = FakeSSHClient(
            {
                "tune2fs": "Filesystem state: clean",
                "e4defrag": "Fragmentation score: 2",
                "fstrim": "/: 10 GiB trimmed",
                "hdparm": "drive state is: active/idle",
            }
        )
        self.assertIn("clean", commands.get_disk_fs_health(fake, "/dev/sdb1"))
        self.assertIn("score", commands.check_disk_fragmentation(fake, "/srv/dev-disk-by-uuid-123"))
        self.assertIn("score", commands.defragment_disk(fake, "/srv/dev-disk-by-uuid-123"))
        self.assertIn("trimmed", commands.trim_ssd(fake, "/"))
        self.assertIn("próximo boot", commands.schedule_fsck_on_boot(fake, "/dev/sdb1"))
        self.assertIn("active/idle", commands.get_hdparm_info(fake, "/dev/sdb"))
        self.assertIn(
            "active/idle",
            commands.apply_hdparm_settings(fake, "/dev/sdb", spindown=241, write_cache=True, persist=True),
        )
        self.assertIn("active/idle", commands.put_disk_standby(fake, "/dev/sdb"))

        # Validation guards against injection / invalid args
        with self.assertRaises(ValueError):
            commands.get_disk_fs_health(fake, "/dev/sdb1; rm -rf /")
        with self.assertRaises(ValueError):
            commands.check_disk_fragmentation(fake, "/srv/../etc")
        with self.assertRaises(ValueError):
            commands.defragment_disk(fake, "relative/path")
        with self.assertRaises(ValueError):
            commands.trim_ssd(fake, "—")
        with self.assertRaises(ValueError):
            commands.apply_hdparm_settings(fake, "/dev/sdb")  # no setting selected
        with self.assertRaises(ValueError):
            commands.apply_hdparm_settings(fake, "/dev/sdb", spindown=999)
        with self.assertRaises(ValueError):
            commands.apply_hdparm_settings(fake, "/dev/sdb", apm=0)
        with self.assertRaises(ValueError):
            commands.put_disk_standby(fake, "invalid")

    def test_parse_disks_extracts_partition_field(self) -> None:
        lsblk = 'NAME="sdb" SIZE="3000592982016" MODEL="WDC WD30PURZ" SERIAL="123" TYPE="disk" TRAN="sata" ROTA="1"\n'
        fs_list = [
            {
                "filesystem": "/dev/sdb1",
                "type": "ext4",
                "size_bytes": 3000000000000,
                "used_bytes": 1000000000000,
                "free_bytes": 2000000000000,
                "percent": 33.3,
                "mount": "/srv/dev-disk-by-uuid-abc",
                "uuid": "—",
            }
        ]
        disks = commands._parse_disks_and_smart(lsblk, "", fs_list)
        self.assertEqual(len(disks), 1)
        self.assertEqual(disks[0]["partition"], "/dev/sdb1")
        self.assertEqual(disks[0]["mount"], "/srv/dev-disk-by-uuid-abc")
        self.assertEqual(disks[0]["filesystem"], "ext4")

    def test_power_measured_hybrid_and_estimated(self) -> None:
        # 1. Hardware board/PSU sensor -> measured
        cpu = {"model": "Intel(R) Atom(TM) CPU D525 @ 1.80GHz", "cores": 2, "usage_percent": 20.0}
        disks = [
            {"type": "SSD", "health": "PASSED"},
            {"type": "HDD", "health": "PASSED"},
        ]
        measured = commands._parse_power_section("HWMON_UW:corsairpsu|power total|42500000\n", cpu, disks)
        self.assertEqual(measured["mode"], "measured")
        self.assertEqual(measured["total_watts"], 42.5)
        self.assertIn("Medido", measured["source_label"])

        # 2. UPS sensor -> measured
        ups = commands._parse_power_section("UPS_W:apc|31.4\n", cpu, disks)
        self.assertEqual(ups["mode"], "measured")
        self.assertEqual(ups["total_watts"], 31.4)

        # 3. CPU sensor only -> hybrid
        hybrid = commands._parse_power_section("HWMON_UW:zenpower|package|18000000\n", cpu, disks)
        self.assertEqual(hybrid["mode"], "hybrid")
        self.assertEqual(hybrid["cpu_watts"], 18.0)
        self.assertEqual(hybrid["disks_watts"], 8.0)
        self.assertAlmostEqual(hybrid["total_watts"], 37.0, places=1)

        # 4. No sensors -> estimated dynamically (Atom D525: TDP 13W, 1 SSD + 1 HDD)
        est_active = commands._parse_power_section("", cpu, disks)
        self.assertEqual(est_active["mode"], "estimated")
        self.assertEqual(est_active["cpu_tdp_watts"], 13.0)
        self.assertEqual(est_active["disks_watts"], 8.0)
        self.assertGreater(est_active["total_watts"], 20.0)
        self.assertLess(est_active["total_watts"], 35.0)

        # HDD in standby reduces estimated wattage
        disks_standby = [
            {"type": "SSD", "health": "PASSED"},
            {"type": "HDD", "health": "STANDBY"},
        ]
        est_standby = commands._parse_power_section("", cpu, disks_standby)
        self.assertLess(est_standby["total_watts"], est_active["total_watts"])
        self.assertEqual(est_standby["standby_hdds"], 1)

    def test_ipv6_status_and_validation(self) -> None:
        raw_on = (
            "IFACE:ens33\n"
            "GLOBAL6:2804:45c8:8210:9500:d227:88ff:fe6f:4da2/64\n"
            "LINK6:fe80::d227:88ff:fe6f:4da2/64\n"
            "DISABLE6:0\n"
            "ACCEPT_RA:1\n"
            "OMV:yes\n"
            "OMV_METHOD6:auto\n"
            "NFT:yes\n"
            "FW_GUARD:yes\n"
            "QBIT_PORT:55260\n"
        )
        st = commands._parse_ipv6_status(raw_on)
        self.assertTrue(st["enabled"])
        self.assertEqual(st["interface"], "ens33")
        self.assertEqual(st["global_ipv6"], "2804:45c8:8210:9500:d227:88ff:fe6f:4da2")
        self.assertTrue(st["firewall_active"])
        self.assertEqual(st["torrent_port"], 55260)

        st_off = commands._parse_ipv6_status("IFACE:ens33\nDISABLE6:0\nOMV:yes\nOMV_METHOD6:manual\n")
        self.assertFalse(st_off["enabled"])
        self.assertEqual(st_off["global_ipv6"], "—")

        fake = FakeSSHClient({"RESULT_IFACE": "RESULT_IFACE:ens33\nRESULT_GLOBAL6:2804::1/64\n"})
        ok, msg = commands.set_ipv6_on_nas(fake, enable=True, protect_firewall=True, torrent_port=55260)
        self.assertTrue(ok)
        self.assertIn("2804::1/64", msg)
        with self.assertRaises(ValueError):
            commands.set_ipv6_on_nas(fake, enable=True, torrent_port=99999)

    def test_power_schedule_parsing_and_validation(self) -> None:
        parsed = commands._parse_power_schedule(
            "CRON_LINE:30 2 * * 1,2,3,4,5 root /usr/sbin/poweroff || /sbin/poweroff\n"
        )
        self.assertTrue(parsed["enabled"])
        self.assertEqual(parsed["action"], "poweroff")
        self.assertEqual(parsed["hour"], 2)
        self.assertEqual(parsed["minute"], 30)
        self.assertEqual(parsed["days"], [1, 2, 3, 4, 5])
        self.assertIn("02:30", parsed["summary"])
        self.assertIn("Seg a Sex", parsed["summary"])

        parsed_off = commands._parse_power_schedule("")
        self.assertFalse(parsed_off["enabled"])

        fake = FakeSSHClient({"nasmonitor-power": "", "shutdown": "Scheduled"})
        ok, msg = commands.set_power_schedule(fake, enabled=True, hour=3, minute=15, days=[0, 6], action="poweroff")
        self.assertTrue(ok)
        self.assertIn("03:15", msg)

        ok_rm, _ = commands.set_power_schedule(fake, enabled=False)
        self.assertTrue(ok_rm)

        ok_one, msg_one = commands.schedule_oneshot_power(fake, minutes=45, action="poweroff")
        self.assertTrue(ok_one)
        self.assertIn("45", msg_one)

        ok_cancel, _ = commands.cancel_oneshot_power(fake)
        self.assertTrue(ok_cancel)

        with self.assertRaises(ValueError):
            commands.set_power_schedule(fake, enabled=True, hour=25, minute=0)
        with self.assertRaises(ValueError):
            commands.set_power_schedule(fake, enabled=True, hour=2, minute=0, days=[])
        with self.assertRaises(ValueError):
            commands.schedule_oneshot_power(fake, minutes=0)
        with self.assertRaises(ValueError):
            commands.schedule_oneshot_power(fake, minutes=30, action="format")


if __name__ == "__main__":
    unittest.main()
