"""Unit tests for pdf_report HTML builder and PDF exporter."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pdf_report


class TestPdfReport(unittest.TestCase):
    def test_html_uses_pt_units_not_px_for_fonts(self) -> None:
        """Regression test: CSS px font sizes shrink to microscopic text in Qt PDFs."""
        html_str = pdf_report.build_report_html({}, host="192.168.1.100")
        self.assertIsNone(re.search(r"font-size\s*:\s*\d+(?:\.\d+)?px", html_str))
        self.assertRegex(html_str, r"font-size\s*:\s*\d+(?:\.\d+)?pt")

    def test_html_escapes_special_characters(self) -> None:
        snapshot = {
            "system": {"hostname": "nas<script>&1", "os_name": 'Debian "13"'},
            "docker": {
                "installed": True,
                "containers": [
                    {"name": "app<1>", "status": "Up", "image": "img:v1&2", "cpu": "1%", "ram": "10MB"}
                ],
            },
            "services": {"Svc<&>": True},
        }
        html_str = pdf_report.build_report_html(snapshot, host="10.0.0.1")
        self.assertNotIn("<script>", html_str)
        self.assertIn("nas&lt;script&gt;&amp;1", html_str)
        self.assertIn("app&lt;1&gt;", html_str)
        self.assertIn("Svc&lt;&amp;&gt;", html_str)

    def test_zero_and_unknown_metrics_render_clean_placeholders(self) -> None:
        snapshot = {
            "cpu": {"frequency_mhz": 0.0, "temperature_c": 0.0, "usage_percent": 5.2},
            "disks": [
                {
                    "device": "/dev/sda",
                    "type": "SSD",
                    "model": "TestSSD",
                    "size_bytes": 1000 * 1024**3,
                    "used_bytes": 100 * 1024**3,
                    "free_bytes": 900 * 1024**3,
                    "health": "Unknown",
                    "temperature_c": 0,
                    "power_on_hours": 0,
                    "power_cycle_count": "—",
                    "reallocated_sectors": 0,
                    "pending_sectors": 0,
                    "ssd_life_remaining": "—",
                }
            ],
        }
        html_str = pdf_report.build_report_html(snapshot, host="192.168.1.100")
        self.assertNotIn("0.0 MHz", html_str)
        self.assertNotIn("0 °C", html_str)
        self.assertNotIn("0 h", html_str)

    def test_export_report_pdf_creates_valid_pdf_file(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        snapshot = {
            "system": {"hostname": "nas", "os_name": "Debian 13", "kernel": "7.2", "uptime_human": "1d"},
            "cpu": {"model": "Atom D525", "cores": 2, "threads": 4, "usage_percent": 10.0, "temperature_c": 45.0},
            "ram": {"total_bytes": 2 * 1024**3, "used_bytes": 512 * 1024**2, "free_bytes": 1024**3, "percent": 25.0},
            "network": {"interface": "ens33", "ip": "192.168.1.100", "mac": "AA:BB:CC:DD:EE:FF", "speed_mbps": 1000},
            "raid": {"configured": False, "status": "Sem RAID"},
            "disks": [],
            "docker": {"installed": False, "containers": []},
            "services": {"SSH": True, "SMB": True, "Docker": False},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "relatorio_teste"
            saved = pdf_report.export_report_pdf(
                target,
                snapshot,
                host="192.168.1.100",
                nas_online=True,
                generated_at=datetime(2026, 12, 2, 21, 10, 13),
            )
            self.assertEqual(saved.suffix, ".pdf")
            self.assertTrue(saved.exists())
            data = saved.read_bytes()
            self.assertTrue(data.startswith(b"%PDF-"))
            self.assertGreater(len(data), 5000)

    def test_power_section_uses_config_tariff_currency_and_offset(self) -> None:
        from config import AppConfig

        cfg = AppConfig(
            energy_cost_kwh=1.00,
            energy_currency="R$",
            power_offset_watts=5.0,
            pdf_auto_include_new_sections=True,
        )
        snapshot = {
            "power": {
                "mode": "estimated",
                "source_label": "Consumo aproximado",
                "total_watts": 25.0,
                "cpu_watts": 6.0,
                "disks_watts": 8.0,
                "base_watts": 11.0,
            }
        }
        html_str = pdf_report.build_report_html(snapshot, host="192.168.1.100", config=cfg)
        self.assertIn("Consumo de Energia", html_str)
        # 25.0 + 5.0 offset = 30.0 W -> 21.6 kWh/mês * R$ 1.00 = R$ 21,60/mês
        self.assertIn("~30.0 W", html_str)
        self.assertIn("21.6 kWh/mês", html_str)
        self.assertIn("R$ 21,60/mês", html_str)

    def test_auto_discovers_future_snapshot_sections_and_respects_toggle(self) -> None:
        from config import AppConfig

        snapshot = {
            "system": {"hostname": "nas"},
            "power": {"mode": "estimated", "total_watts": 25.0, "cpu_watts": 6.0, "disks_watts": 8.0, "base_watts": 11.0},
            "tailscale_vpn": {
                "connected": True,
                "tailnet_ip": "100.64.0.10",
                "exit_node": "<none>",
            },
            "backups": [
                {"job": "Fotos", "size_bytes": 2 * 1024**3, "status": "OK"},
            ],
            "unused_module": {"available": False},
        }

        html_on = pdf_report.build_report_html(
            snapshot,
            host="192.168.1.100",
            config=AppConfig(pdf_auto_include_new_sections=True),
            alerts=["Disco /dev/sda: 1 setor realocado (atenção)"],
        )
        self.assertIn("Alertas Ativos", html_on)
        self.assertIn("Consumo de Energia", html_on)
        self.assertIn("Tailscale VPN", html_on)
        self.assertIn("100.64.0.10", html_on)
        self.assertIn("&lt;none&gt;", html_on)
        self.assertIn("Backups", html_on)
        self.assertIn("2.0 GB", html_on)
        self.assertNotIn("Unused Module", html_on)

        html_off = pdf_report.build_report_html(
            snapshot,
            host="192.168.1.100",
            config=AppConfig(pdf_auto_include_new_sections=False),
            alerts=["Disco /dev/sda: 1 setor realocado (atenção)"],
        )
        self.assertIn("Alertas Ativos", html_off)
        self.assertIn("Consumo de Energia", html_off)
        self.assertNotIn("Tailscale VPN", html_off)
        self.assertNotIn("Backups", html_off)
        self.assertIn("Sistema", html_off)

    def test_register_custom_pdf_section(self) -> None:
        try:
            pdf_report.register_pdf_section(
                "custom_test",
                "Módulo Customizado",
                lambda ctx: pdf_report._section_header("Módulo Customizado") + "<p>Custom OK</p>",
                order=200,
                consumed_keys=("custom_data",),
                core=False,
            )
            html_str = pdf_report.build_report_html({"custom_data": {"x": 1}}, host="nas")
            self.assertIn("Módulo Customizado", html_str)
            self.assertIn("Custom OK", html_str)
        finally:
            pdf_report.unregister_pdf_section("custom_test")


if __name__ == "__main__":
    unittest.main()
