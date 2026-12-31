"""Comprehensive regression & universalization tests for NAS Monitor v4.0.0."""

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

import alerts_engine
import alerts_notifier
import commands
import config as cfg_mod
import formatting
import i18n
import pdf_report
import resources
import tools_dialogs
import wol
from history import MetricsHistoryStore


class TestV4Universal(unittest.TestCase):
    def test_ntfy_header_sanitization_and_url_validation(self) -> None:
        # Must strip em-dash and non-ASCII accents so http.client latin-1 encoding never crashes
        clean = alerts_notifier.sanitize_http_header("NAS Monitor — Servidor Produção (Água)")
        clean.encode("latin-1")
        self.assertIn("NAS Monitor - Servidor Producao", clean)

        ok_file, _ = alerts_notifier._validate_http_url("file:///etc/passwd")
        self.assertFalse(ok_file)
        ok_http, _ = alerts_notifier._validate_http_url("https://ntfy.sh/my-nas")
        self.assertTrue(ok_http)

    def test_raid_degraded_and_failed_disk_detection(self) -> None:
        mdstat_degraded = (
            "Personalities : [raid1]\n"
            "md0 : active raid1 sda1[0] sdb1[2](F)\n"
            "      1953382400 blocks super 1.2 [2/1] [U_]\n"
        )
        raid = commands._parse_raid_section(mdstat_degraded)
        self.assertTrue(raid["configured"])
        self.assertEqual(raid["status"], "Degradado")
        self.assertIn("🔴", raid["health"])
        self.assertEqual(raid["failed_disks"], ["sdb1"])

        alerts = alerts_engine.compute_alerts({"raid": raid})
        self.assertTrue(any("DEGRADADO" in a and "sdb1" in a for a in alerts))

    def test_universal_platform_detection_non_omv_and_arm(self) -> None:
        raw_proxmox = (
            "pve-node1\n"
            "6.8.12-pve\n"
            "x86_64\n"
            "12345.00 100.00\n"
            "2026-12-30 21:00:00|UTC\n"
            'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n'
            "PVE_VER:8.2.4\n"
            "DT_MODEL:Raspberry Pi 5 Model B Rev 1.0\n"
            "0.20 0.15 0.10 1/200 1234\n"
        )
        info = commands._parse_system_section(raw_proxmox)
        self.assertEqual(info["omv_full_name"], "")
        self.assertEqual(info["platform_name"], "Proxmox VE 8.2.4")
        self.assertEqual(info["motherboard_model"], "Raspberry Pi 5 Model B Rev 1.0")

    def test_cpu_temp_above_100c_and_df_with_spaces_and_sas_smart(self) -> None:
        cpu_raw = (
            "Model : Raspberry Pi 5\n"
            "NPROC:4\n"
            "THERMAL_ZONE:105000\n"
            "cpu  100 0 20 800 0 0 0 0 0 0\n"
        )
        commands.reset_delta_caches()
        cpu = commands._parse_cpu_section(cpu_raw, "aarch64")
        self.assertEqual(cpu["temperature_c"], 105.0)
        self.assertEqual(cpu["cores"], 4)

        df_raw = (
            "Filesystem Type 1B-blocks Used Available Use% Mounted on\n"
            "/dev/sdb1 ext4 1000000 400000 600000 40% /mnt/HD Externo 3TB\n"
        )
        fs = commands._parse_fs_section(df_raw)
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0]["mount"], "/mnt/HD Externo 3TB")

        # SAS/SCSI SMART health status
        sas = commands._parse_single_smart("SMART Health Status: OK\nCurrent Drive Temperature: 35 C\n")
        self.assertEqual(sas["health"], "OK")

    def test_config_universal_web_services_migration_and_webhook_encryption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            mgr = cfg_mod.ConfigManager(cfg_path)
            cfg = cfg_mod.AppConfig(
                host="10.0.0.50",
                password="secret-ssh",
                alert_webhook_url="https://hooks.example.com/secret-token-xyz",
                web_services=[
                    {"name": "Proxmox VE", "url": "https://{host}:8006", "service": "Proxmox", "icon": "server"},
                ],
            )
            mgr.save(cfg)
            raw_text = cfg_path.read_text(encoding="utf-8")
            self.assertNotIn("secret-token-xyz", raw_text)

            loaded = mgr.load()
            self.assertEqual(loaded.alert_webhook_url, "https://hooks.example.com/secret-token-xyz")
            web = loaded.effective_web_services()
            self.assertEqual(len(web), 1)
            self.assertEqual(web[0]["url"], "https://10.0.0.50:8006")

            # Export strips all secrets including alert_webhook_url
            exp = Path(tmp) / "exported.json"
            self.assertTrue(mgr.export_config(exp))
            exp_text = exp.read_text(encoding="utf-8")
            self.assertNotIn("secret-token-xyz", exp_text)
            self.assertNotIn("secret-ssh", exp_text)

    def test_launch_ssh_terminal_rejects_shell_injection(self) -> None:
        bad_cfg = cfg_mod.AppConfig(host="192.168.1.1; rm -rf /", username="root")
        ok, msg = tools_dialogs.launch_ssh_terminal(bad_cfg)
        self.assertFalse(ok)
        self.assertIn("inválido", msg.lower())

        bad_user = cfg_mod.AppConfig(host="192.168.1.10", username='root" & calc')
        ok2, _ = tools_dialogs.launch_ssh_terminal(bad_user)
        self.assertFalse(ok2)

    def test_history_v2_network_keys_and_serial_keyed_smart_trends(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MetricsHistoryStore(Path(tmp) / "metrics.db")
            base = 1_750_000_000.0
            snap1 = {
                "cpu": {"percent": 20.0, "temperature_c": 40.0},
                "ram": {"percent": 30.0},
                "network": {"download_bps": 1_500_000.0, "upload_bps": 250_000.0},
                "disks": [{
                    "device": "/dev/sdb",
                    "serial": "WD-TEST123",
                    "temperature_c": 35,
                    "reallocated_sectors": 0,
                    "pending_sectors": 0,
                    "offline_uncorrectable": 0,
                    "ata_error_count": 10,
                    "smart_device_fault": False,
                    "health": "PASSED",
                }],
            }
            # Simulate reboot renumbering /dev/sdb -> /dev/sda with same serial + rising ATA errors!
            snap2 = {
                "cpu": {"percent": 25.0, "temperature_c": 41.0},
                "ram": {"percent": 32.0},
                "network": {"download_bps": 2_000_000.0, "upload_bps": 300_000.0},
                "disks": [{
                    "device": "/dev/sda",
                    "serial": "WD-TEST123",
                    "temperature_c": 37,
                    "reallocated_sectors": 0,
                    "pending_sectors": 0,
                    "offline_uncorrectable": 0,
                    "ata_error_count": 500,
                    "smart_device_fault": True,
                    "health": "PASSED",
                    "status_level": "red",
                }],
            }
            self.assertTrue(store.record_snapshot("default", snap1, now_ts=base, force=True))
            self.assertTrue(store.record_snapshot("default", snap2, now_ts=base + 600, force=True))

            series = store.query_system_series("default", range_key="24h", now_ts=base + 1000)
            self.assertEqual(len(series), 2)
            self.assertAlmostEqual(series[-1]["rx_bps"], 2_000_000.0)
            self.assertAlmostEqual(series[-1]["tx_bps"], 300_000.0)

            trends = store.detect_smart_trends("default", days=7, now_ts=base + 1000)
            self.assertEqual(len(trends), 1)
            self.assertEqual(trends[0]["serial"], "WD-TEST123")
            self.assertEqual(trends[0]["ata_errors_delta"], 490)
            self.assertTrue(trends[0]["degrading"])

    def test_pdf_report_renders_silent_disk_failure_and_storage_health_cleanly(self) -> None:
        snap = {
            "system": {"hostname": "truenas-box", "os_name": "TrueNAS SCALE"},
            "disks": [{
                "device": "/dev/sda",
                "type": "HDD",
                "model": "WDC WD30PURZ",
                "size_bytes": 3_000_000_000_000,
                "used_bytes": 2_000_000_000_000,
                "free_bytes": 1_000_000_000_000,
                "health": "PASSED",
                "status_level": "red",
                "status_smart": "🔴 Device Fault",
                "status_reason": "Device Fault registrado no log SMART.",
                "age_human": "5 anos, 3 meses",
                "estimated_life_short": "⚠️ Crítico (< 30d)",
                "ata_error_count": 22112,
                "smart_device_fault": True,
            }],
            "storage_health": {
                "kernel_io_errors": [{"device": "/dev/sda", "count": 5, "kinds": ["Device Fault", "IDNF"]}],
                "missing_mounts": [{"mount": "/srv/data", "fstype": "ext4"}],
                "failed_fsck_units": [],
                "readonly_mounts": [],
            },
        }
        html_out = pdf_report.build_report_html(snap, host="10.0.0.10", nas_online=True)
        self.assertIn("Device Fault", html_out)
        self.assertIn("22112", html_out)
        self.assertIn("/srv/data", html_out)
        # Must NOT dump raw Python dict repr into HTML
        self.assertNotIn("{'device':", html_out)

    def test_semantic_colors_and_wol_service_portable(self) -> None:
        # Light theme uses darkened high-contrast tones instead of neon green/yellow
        self.assertEqual(resources.semantic_color("ok", "light"), "#15803d")
        self.assertEqual(resources.semantic_color("warning", "light"), "#b45309")
        self.assertEqual(resources.semantic_color("danger", "light"), "#c7282e")

        unit = wol.build_wol_systemd_service("enp3s0")
        self.assertIn("enp3s0", unit)
        self.assertIn("command -v ethtool", unit)
        self.assertEqual(formatting.format_bytes(1024 * 1024), "1.0 MB")

    def test_i18n_universal_network_and_tray_keys(self) -> None:
        try:
            i18n.set_language("en")
            self.assertEqual(i18n.tr("nav.network"), "Network")
            self.assertEqual(i18n.tr("tray.open_web"), "Open Web Panel")
            i18n.set_language("es")
            self.assertEqual(i18n.tr("nav.network"), "Red")
            self.assertEqual(i18n.tr("status.online"), "En línea")
            self.assertEqual(i18n.tr("act.save"), "Guardar")
            self.assertEqual(i18n.tr("act.cancel"), "Cancelar")
        finally:
            i18n.set_language("pt_BR")

    def test_dismissible_dialog_closes_on_outside_backdrop_click(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication, QDialog, QWidget

        app = QApplication.instance() or QApplication([])
        host = QWidget()
        host.resize(800, 600)
        host.show()
        app.processEvents()

        dlg = QDialog(host)
        dlg.resize(300, 200)

        def _click_outside() -> None:
            backdrop = getattr(dlg, "_dismiss_backdrop", None)
            self.assertIsNotNone(backdrop)
            ev = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(10.0, 10.0),
                QPointF(10.0, 10.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            backdrop.mousePressEvent(ev)

        QTimer.singleShot(30, _click_outside)
        result = resources.exec_dismissible_dialog(dlg, host)
        self.assertEqual(result, int(QDialog.DialogCode.Rejected))
        self.assertIsNone(getattr(dlg, "_dismiss_backdrop", None))
        host.close()
        host.deleteLater()
        app.processEvents()

    def test_history_pre_v2_migration_no_false_ata_degradation(self) -> None:
        from contextlib import closing
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "metrics.db"
            store = MetricsHistoryStore(db_path=db_path)
            # Simulate a pre-v2 migrated row where status_level is '' and ata_error_count defaulted to 0
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute(
                    """
                    INSERT INTO disk_metrics
                        (ts, profile_id, device, serial, temp_c, reallocated, pending, uncorrectable, health,
                         ata_error_count, udma_crc_errors, reported_uncorrect, command_timeout,
                         smart_device_fault, kernel_io_errors, status_level)
                    VALUES (?, 'p1', '/dev/sdb', 'SSD-OK', 34.0, 1, 0, 0, 'PASSED', 0, 0, 0, 0, 0, 0, '')
                    """,
                    (1700000000.0,),
                )
                conn.commit()
            # Now v4 records a healthy SSD that always had 1 historical ATA error and status_level='green'
            snap = {
                "disks": [
                    {
                        "device": "/dev/sdb",
                        "serial": "SSD-OK",
                        "temperature_c": 34.0,
                        "reallocated_sectors": 1,
                        "pending_sectors": 0,
                        "uncorrectable_sectors": 0,
                        "smart_health": "PASSED",
                        "ata_error_count": 1,
                        "udma_crc_errors": 0,
                        "reported_uncorrect": 0,
                        "command_timeout": 16,
                        "smart_device_fault": False,
                        "kernel_io_errors": 0,
                        "status_level": "green",
                    }
                ],
                "cpu": {},
                "ram": {},
                "power": {},
                "network": {},
            }
            store.record_snapshot("p1", snap, now_ts=1700000600.0)
            trends = store.detect_smart_trends("p1", days=7, now_ts=1700000700.0)
            self.assertEqual(len(trends), 1)
            self.assertEqual(trends[0]["ata_errors_delta"], 0)
            self.assertFalse(trends[0]["degrading"])

    def test_ssh_error_classification_and_missing_fields(self) -> None:
        import errno
        import socket
        import paramiko
        import ssh_client

        # Factory default config has missing IP + credentials
        fresh = cfg_mod.AppConfig()
        missing = cfg_mod.missing_connection_fields(fresh)
        self.assertIn("IP / Hostname da NAS", missing)
        self.assertIn("Senha ou Chave SSH", missing)
        self.assertFalse(cfg_mod.is_connection_configured(fresh))

        # Configured profile has no missing fields
        ready = cfg_mod.AppConfig(host="10.0.0.5", username="admin", password="secret")
        self.assertEqual(cfg_mod.missing_connection_fields(ready), [])
        self.assertTrue(cfg_mod.is_connection_configured(ready))

        # Missing host / username / key file checked before network connect
        c_no_host = ssh_client.SSHClient(host="", username="root", password="x")
        self.assertFalse(c_no_host.connect())
        self.assertEqual(c_no_host.last_error_kind, "missing_host")

        c_bad_key = ssh_client.SSHClient(host="10.0.0.5", username="root", key_path="/nonexistent/id_test_key")
        self.assertFalse(c_bad_key.connect())
        self.assertEqual(c_bad_key.last_error_kind, "key_not_found")

        # Friendly diagnostics for all common connection failures
        kind, msg = ssh_client.classify_ssh_error(TimeoutError("timed out"), "192.168.1.99", 22, "root")
        self.assertEqual(kind, "timeout")
        self.assertIn("Não encontrei a NAS no IP 192.168.1.99:22", msg)

        kind, msg = ssh_client.classify_ssh_error(socket.gaierror(-2, "Name or service not known"), "meunas.invalido", 22)
        self.assertEqual(kind, "dns_not_found")
        self.assertIn("meunas.invalido", msg)

        kind, msg = ssh_client.classify_ssh_error(ConnectionRefusedError("Connection refused"), "192.168.1.50", 2222)
        self.assertEqual(kind, "connection_refused")
        self.assertIn("recusou a conexão na porta 2222", msg)

        unreach = OSError(errno.EHOSTUNREACH, "No route to host")
        kind, msg = ssh_client.classify_ssh_error(unreach, "10.99.0.5", 22)
        self.assertEqual(kind, "host_unreachable")
        self.assertIn("10.99.0.5", msg)

        kind, msg = ssh_client.classify_ssh_error(paramiko.AuthenticationException("Auth failed"), "10.0.0.5", 22, "nasadmin")
        self.assertEqual(kind, "auth")
        self.assertIn("nasadmin@10.0.0.5", msg)

        kind, msg = ssh_client.classify_ssh_error(paramiko.PasswordRequiredException("encrypted"), "10.0.0.5", 22, "root", "/tmp/id_ed25519")
        self.assertEqual(kind, "key_passphrase")
        self.assertIn("passphrase", msg)

    def test_onboarding_dialog_and_connection_error_banner(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dashboard import Dashboard

        app = QApplication.instance() or QApplication([])
        fresh = cfg_mod.AppConfig()
        dlg = tools_dialogs.OnboardingDialog(fresh)
        self.assertIn("IP / Hostname da NAS", dlg.missing_banner.text())
        self.assertIn("Senha ou Chave SSH", dlg.missing_banner.text())
        self.assertEqual(dlg.save_btn.text(), "Salvar e Conectar")
        self.assertEqual(dlg.test_btn.text(), "Testar Conexão")
        dlg.close()
        dlg.deleteLater()

        dash = Dashboard()
        dash.show_connection_error("Não encontrei a NAS no IP 192.168.1.99:22 (tempo esgotado).")
        self.assertFalse(dash._conn_banner.isHidden())
        self.assertIn("192.168.1.99:22", dash._conn_banner_label.text())
        dash.clear_connection_error()
        self.assertTrue(dash._conn_banner.isHidden())
        dash.close()
        dash.deleteLater()
        app.processEvents()

    def test_lan_discovery_and_smb_launcher_helpers(self) -> None:
        from core.network_discovery import DiscoveredDevice
        from core.smb_launcher import build_smb_url, parse_smb_shares

        dev = DiscoveredDevice(
            ip="192.168.1.50",
            hostname="omv.local",
            ssh_banner="SSH-2.0-OpenSSH_9.2p1 Debian-2",
            hints=["HTTP", "Jellyfin"],
        )
        self.assertIn("192.168.1.50", dev.display_label)
        self.assertIn("omv.local", dev.display_label)
        self.assertIn("Debian/OMV", dev.display_label)

        smb_conf = """
        [global]
        workgroup = WORKGROUP
        [printers]
        browseable = no
        [Media]
        path = /srv/media
        [Backups]
        path = /srv/backups
        """
        self.assertEqual(parse_smb_shares(smb_conf), ["Media", "Backups"])
        self.assertEqual(build_smb_url("192.168.1.50", "Media", platform="linux"), "smb://192.168.1.50/Media")
        self.assertEqual(build_smb_url("192.168.1.50", "Media", platform="win32"), r"\\192.168.1.50\Media")
        self.assertEqual(build_smb_url("bad host;rm -rf /", "Media", platform="linux"), "")

    def test_custom_alert_thresholds_privilege_mode_and_i18n_ssh_errors(self) -> None:
        import alerts_engine
        import ssh_client

        snap = {
            "cpu": {"temperature_c": 65.0},
            "ram": {"percent": 82.0},
            "disks": [{"device": "/dev/nvme0n1", "temperature_c": 54.0, "health": "PASSED"}],
            "filesystem": [{"mount": "/srv/data", "percent": 88.0}],
        }
        # Strict thresholds trigger alerts
        strict_alerts = alerts_engine.compute_alerts(
            snap,
            cpu_temp_limit=60.0,
            disk_temp_limit=50.0,
            ram_usage_limit=80.0,
            disk_usage_warn_pct=85.0,
            disk_usage_crit_pct=95.0,
        )
        self.assertTrue(any("CPU" in a for a in strict_alerts))
        self.assertTrue(any("RAM" in a for a in strict_alerts))
        self.assertTrue(any("/dev/nvme0n1" in a for a in strict_alerts))
        self.assertTrue(any("/srv/data" in a for a in strict_alerts))

        # Relaxed thresholds for hot mini-PC / NVMe suppress those alerts
        relaxed_alerts = alerts_engine.compute_alerts(
            snap,
            cpu_temp_limit=80.0,
            disk_temp_limit=65.0,
            ram_usage_limit=95.0,
            disk_usage_warn_pct=90.0,
            disk_usage_crit_pct=98.0,
        )
        self.assertEqual(relaxed_alerts, [])

        # System parser extracts PRIV_MODE and SMB_SHARE
        sys_txt = (
            "my-nas\n6.8.0\nx86_64\n100.0 50.0\n2026-01-01 10:00:00|UTC\n"
            "PRETTY_NAME=\"Ubuntu 24.04\"\nPRIV_MODE:limited\nSMB_SHARE:Filmes\nSMB_SHARE:Fotos\n0.10 0.20 0.30\n"
        )
        parsed = commands._parse_system_section(sys_txt)
        self.assertEqual(parsed["privilege_mode"], "limited")
        self.assertEqual(parsed["smb_shares"], ["Filmes", "Fotos"])

        # SSH error diagnostics translate cleanly into English & Spanish
        try:
            i18n.set_language("en")
            kind, msg_en = ssh_client.classify_ssh_error(TimeoutError("timed out"), "10.0.0.5", 22)
            self.assertEqual(kind, "timeout")
            self.assertIn("Could not find the NAS", msg_en)
            i18n.set_language("es")
            _, msg_es = ssh_client.classify_ssh_error(TimeoutError("timed out"), "10.0.0.5", 22)
            self.assertIn("No encontré el NAS", msg_es)
        finally:
            i18n.set_language("pt_BR")

    def test_contextual_hero_and_topbar_power_menu(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dashboard import ControlPanelCard

        app = QApplication.instance() or QApplication([])
        card = ControlPanelCard()

        # When offline: Wake-on-LAN hero button is visible; SMB/SSH disabled
        card.set_connected(False)
        self.assertFalse(card.wol_btn.isHidden())
        self.assertFalse(card.smb_btn.isEnabled())
        self.assertFalse(card.ssh_btn.isEnabled())

        # When online: Wake-on-LAN hero button hides (no visual noise); SMB/SSH enabled
        card.set_connected(True)
        self.assertTrue(card.wol_btn.isHidden())
        self.assertTrue(card.smb_btn.isEnabled())
        self.assertTrue(card.ssh_btn.isEnabled())
        self.assertFalse(hasattr(card, "shutdown_btn"))
        self.assertFalse(hasattr(card, "reboot_btn"))

        card.close()
        card.deleteLater()
        app.processEvents()

    def test_dynamic_about_info_registry_and_dialog(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        import core.app_info as app_info
        import paths

        snap = app_info.build_about_snapshot(cfg_mod.AppConfig())
        self.assertEqual(snap["version"], paths.APP_VERSION)
        self.assertEqual(snap["release_notes"][0][0], paths.APP_VERSION)
        self.assertGreaterEqual(snap["dynamic_stats"]["themes"], 4)
        self.assertGreaterEqual(snap["dynamic_stats"]["pdf_sections"], 10)
        self.assertIn("b4unog/nas-companion", snap["repo_url"])

        # Extensible capability registry updates dynamically like pdf_report
        orig_len = len(app_info.REGISTERED_CAPABILITIES)
        try:
            app_info.register_capability("test_cap", "🧪", "Módulo Teste", "Descrição dinâmica")
            snap2 = app_info.build_about_snapshot()
            self.assertEqual(len(snap2["capabilities"]), orig_len + 1)
            diag_txt = app_info.format_diagnostics_text(snap2)
            self.assertIn(paths.APP_VERSION, diag_txt)
        finally:
            app_info.REGISTERED_CAPABILITIES[:] = [
                c for c in app_info.REGISTERED_CAPABILITIES if c.key != "test_cap"
            ]

        app = QApplication.instance() or QApplication([])
        dlg = tools_dialogs.AboutDialog(cfg_mod.AppConfig())
        self.assertIn(paths.APP_VERSION, dlg.windowTitle())
        self.assertEqual(dlg.tabs.count(), 3)
        dlg.close()
        dlg.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
