"""Unit & offscreen GUI tests for NAS Monitor v2.0.0 macOS redesign."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

import resources
from config import AppConfig
from dashboard import Dashboard
from settings import SettingsDialog


class TestMacOSRedesignV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_four_themes_including_umbrella_load_and_normalize(self) -> None:
        self.assertEqual(resources.VALID_THEMES, ("dark", "gray", "light", "umbrella"))
        resources.ensure_fonts_loaded()
        for theme in resources.VALID_THEMES:
            qss = resources.load_stylesheet(theme)
            self.assertIn("#NavSidebar", qss, f"Missing #NavSidebar in {theme}")
            self.assertIn("#MacCard", qss, f"Missing #MacCard in {theme}")
            self.assertIn("#SettingsNav", qss, f"Missing #SettingsNav in {theme}")
            self.assertIn("ActionButton:disabled", qss, f"Missing ActionButton:disabled in {theme}")

        self.assertEqual(resources.normalize_theme("GRAY"), "gray")
        self.assertEqual(resources.normalize_theme("umbrela"), "umbrella")
        self.assertEqual(resources.normalize_theme("umbrelOS"), "umbrella")
        self.assertEqual(resources.normalize_theme("unknown"), "dark")
        self.assertEqual(resources.icon_color_for_theme("light"), resources.LIGHT_ICON_COLOR)
        self.assertEqual(resources.icon_color_for_theme("gray"), resources.DARK_ICON_COLOR)
        self.assertFalse(resources.theme_icon(resources.ICON_HOME, "umbrella").isNull())
        self.assertFalse(resources.umbrel_tile_icon(resources.ICON_UMBRELLA).isNull())

    def test_dashboard_four_sidebar_pages_and_responsive_relayout(self) -> None:
        dash = Dashboard()
        cfg = AppConfig(host="192.168.1.100", theme="gray")
        dash.apply_config(cfg)

        self.assertEqual(dash._pages.count(), 5)
        self.assertEqual(len(dash._nav_buttons), 5)
        # Only direct operational tools remain in sidebar (no duplicate Settings tabs)
        self.assertEqual(len(dash._shortcut_buttons), 2)

        # Switch through all 5 sidebar pages
        for idx in range(5):
            dash._select_page(idx)
            self.assertEqual(dash._pages.currentIndex(), idx)

        # Switch across all 3 themes without errors
        for theme in resources.VALID_THEMES:
            dash.set_theme(theme)
            self.assertEqual(dash._theme, theme)

        # Responsive resize: wide -> narrow -> wide
        dash.resize(1280, 820)
        dash.resize(760, 600)
        dash.resize(1100, 760)

        # Online -> Offline transition clears live values
        dash.set_connected(True)
        dash.update_data(
            {
                "system": {"hostname": "nas", "uptime": "2h 10m"},
                "cpu": {"percent": 24.0, "temperature_c": 45.0, "cores": 2, "threads": 4},
                "ram": {"percent": 38.0, "total_bytes": 2 * 1024**3, "used_bytes": 800 * 1024**2},
                "network": {
                    "interface": "ens33",
                    "ip": "192.168.1.100",
                    "rx_speed_human": "1.2 MB/s",
                    "tx_speed_human": "2.4 MB/s",
                    "rx_total_human": "1.5 GB",
                    "tx_total_human": "4.2 GB",
                },
                "power": {"mode": "estimated", "total_watts": 25.0, "cpu_watts": 6.5, "disks_watts": 8.0, "base_watts": 10.5},
                "torrent": {
                    "service": "qBittorrent",
                    "status": "Ativo",
                    "active_downloads": 0,
                    "active_uploads": 3,
                    "download_speed_human": "0 B/s",
                    "upload_speed_human": "1.5 MB/s",
                    "session_download_human": "120 MB",
                    "session_upload_human": "5.4 GB",
                },
                "services": {"SSH": True, "qBittorrent": True},
                "docker": {"installed": False, "containers": []},
                "disks": [],
                "filesystem": [],
                "raid": {"configured": False},
            }
        )
        dash.set_connected(False)
        self.assertEqual(dash.power_card.watts_value.text(), "0.0 W")
        self.assertEqual(dash.torrent_card.status_value.text(), "Offline")
        dash.close()
        dash.deleteLater()
        self.app.processEvents()

    def test_settings_dialog_five_coherent_sections_and_theme_roundtrip(self) -> None:
        # Leave password empty so switching sections does not trigger SSH in unit tests
        cfg = AppConfig(host="192.168.1.100", password="", theme="gray")
        dlg = SettingsDialog(cfg, initial_section="power")
        self.assertEqual(dlg.nav_list.count(), 6)
        self.assertEqual(dlg.pages.count(), 6)
        self.assertEqual(dlg.nav_list.currentRow(), 2)  # power section

        # Switch across all 6 sections cleanly
        for row in range(6):
            dlg.nav_list.setCurrentRow(row)
            self.assertEqual(dlg.pages.currentIndex(), row)

        # Verify localized Save / Cancel buttons
        self.assertEqual(dlg.save_btn.text(), "Salvar")
        self.assertEqual(dlg.cancel_btn.text(), "Cancelar")

        # Verify theme combo preserves "gray" and can switch to "light"
        res = dlg.result_config()
        self.assertEqual(res.theme, "gray")

        umb_idx = dlg.theme_combo.findData("umbrella")
        self.assertGreaterEqual(umb_idx, 0)
        dlg.theme_combo.setCurrentIndex(umb_idx)
        self.assertEqual(dlg.result_config().theme, "umbrella")

        light_idx = dlg.theme_combo.findData("light")
        self.assertGreaterEqual(light_idx, 0)
        dlg.theme_combo.setCurrentIndex(light_idx)
        self.assertEqual(dlg.result_config().theme, "light")
        dlg.close()
        dlg.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
