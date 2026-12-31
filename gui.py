"""
gui.py
======

The main application window: top toolbar (title, status, IP, quick actions,
theme, settings), the :class:`dashboard.Dashboard` as central widget, status
bar with SSH latency, system tray integration (including Wake-on-LAN),
Wake-on-LAN diagnostics/configuration via ``ethtool``, Docker container
control, power actions (shutdown/reboot), and PDF report export.
"""

from __future__ import annotations

import logging
import webbrowser
from datetime import datetime
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QDateTime, QSettings, QTimer, Slot
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStatusBar,
    QSystemTrayIcon,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

import alerts_notifier
import commands
import i18n
import paths
import pdf_report
import resources
import tools_dialogs
import wol
from config import AppConfig, ConfigManager, missing_connection_fields
from core.smb_launcher import open_smb_share
from dashboard import Dashboard
from disk_detail import DiskDetailDialog
from history import MetricsHistoryStore
from settings import SettingsDialog
from workers import ActionWorker, MonitorWorker, UpdateCheckWorker, WolWaitWorker

logger = logging.getLogger("nasmonitor.gui")


class MainWindow(QMainWindow):
    """Top level application window."""

    def __init__(self, initial_config: Optional[AppConfig] = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{paths.APP_NAME} v{paths.APP_VERSION}")
        self.setMinimumSize(680, 480)
        self._apply_initial_screen_geometry()
        self.setWindowIcon(resources.app_icon())

        self._config_manager = ConfigManager()
        self._config: AppConfig = initial_config if initial_config is not None else self._config_manager.load()
        i18n.set_language(getattr(self._config, "language", "pt_BR"))
        self._history = MetricsHistoryStore()
        self._alert_dispatcher = alerts_notifier.ExternalAlertDispatcher()
        self._is_connected: bool = False
        self._last_snapshot: dict = {}
        self._active_alerts: list[str] = []
        self._dismissed_alerts: set[str] = set()
        self._action_worker: Optional[ActionWorker] = None
        self._wol_worker: Optional[WolWaitWorker] = None
        self._update_worker: Optional[UpdateCheckWorker] = None
        self._update_release_url: str = ""
        self._cleaned_up = False

        self.dashboard = Dashboard()
        self.dashboard.apply_config(self._config)
        self.dashboard.control_panel.wol_requested.connect(self.wake_on_lan)
        self.dashboard.control_panel.reboot_requested.connect(self.reboot_nas)
        self.dashboard.control_panel.shutdown_requested.connect(self.shutdown_nas)
        self.dashboard.control_panel.wol_check_requested.connect(self.check_and_configure_wol)
        self.dashboard.control_panel.smb_share_requested.connect(self.open_smb_in_file_manager)
        self.dashboard.control_panel.terminal_requested.connect(self.open_ssh_terminal)
        self.dashboard.web_services_card.open_url_requested.connect(self.open_url)
        self.dashboard.docker_card.container_action_requested.connect(self.run_docker_action)
        self.dashboard.docker_card.container_logs_requested.connect(self.open_docker_logs)
        self.dashboard.services_card.service_action_requested.connect(self.run_systemd_action)
        self.dashboard.services_card.service_logs_requested.connect(self.open_systemd_logs)
        self.dashboard.disks_card.disk_details_requested.connect(self.open_disk_details)
        self.dashboard.alerts_changed.connect(self._on_alerts_changed)
        self.dashboard.open_settings_section_requested.connect(self.open_settings)
        self.dashboard.profile_selected.connect(self.switch_profile)
        self.dashboard.add_profile_requested.connect(self.add_new_profile)
        self.dashboard.terminal_requested.connect(self.open_ssh_terminal)
        self.dashboard.snippets_requested.connect(self.open_snippets)
        self.dashboard.configure_connection_requested.connect(self._on_configure_connection_requested)
        self.dashboard.retry_connection_requested.connect(self.force_refresh)
        self.dashboard.about_requested.connect(self.open_about)
        self.dashboard.history_widget.range_changed.connect(lambda _r: self._refresh_history_view())
        self.setCentralWidget(self.dashboard)

        self._build_toolbar()
        self._build_statusbar()
        self._build_tray_icon()
        self._apply_theme(self._config.theme)
        self._apply_language()
        self._refresh_history_view()
        self._restore_window_state()

        self._monitor = MonitorWorker(self._config)
        self._monitor.data_ready.connect(self._on_data_ready)
        self._monitor.connection_changed.connect(self._on_connection_changed)
        self._monitor.error_occurred.connect(self._on_error)
        self._monitor.mac_discovered.connect(self._on_mac_discovered)
        self._monitor.start()

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start(1000)
        self._update_clock()

        QShortcut(QKeySequence("Ctrl+Q"), self).activated.connect(self._quit_application)

        # Show setup banner & auto-open onboarding whenever essential SSH fields are missing
        missing = missing_connection_fields(self._config)
        if missing:
            self.dashboard.show_connection_error(
                "Faltam dados obrigatórios para conectar à NAS: " + ", ".join(missing) + ".",
                missing_setup=True,
            )
            if QApplication.platformName() != "offscreen":
                QTimer.singleShot(250, self._maybe_show_onboarding)

        # Optional non-blocking GitHub Releases update check
        if (
            bool(getattr(self._config, "check_updates_on_start", True))
            and str(getattr(self._config, "github_update_repo", "") or "").strip()
            and QApplication.platformName() != "offscreen"
        ):
            QTimer.singleShot(2000, self._start_update_check)

    # ------------------------------------------------------------------ #
    # Window State Persistence & Adaptive Screen Sizing
    # ------------------------------------------------------------------ #
    def _apply_initial_screen_geometry(self) -> None:
        """Adapt initial window size and position to whatever screen/PC is running the app."""
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1200, 780)
            return
        avail = screen.availableGeometry()
        target_w = min(1360, max(680, int(avail.width() * 0.88)))
        target_h = min(880, max(480, int(avail.height() * 0.88)))
        self.resize(target_w, target_h)
        x = avail.x() + max(0, (avail.width() - target_w) // 2)
        y = avail.y() + max(0, (avail.height() - target_h) // 2)
        self.move(x, y)

    def _save_window_state(self) -> None:
        """Persist window geometry and state."""
        settings = QSettings("NASCompanion", "NASCompanionGUI")
        settings.setValue("geometry", self.saveGeometry())
        settings.setValue("windowState", self.saveState())

    def _restore_window_state(self) -> None:
        """Restore window geometry safely, re-fitting if the screen changed or shrank."""
        settings = QSettings("NASCompanion", "NASCompanionGUI")
        geometry = settings.value("geometry")
        if geometry:
            self.restoreGeometry(geometry)
            # Ensure restored window fits inside an available screen on this PC
            screens = QApplication.screens()
            frame = self.frameGeometry()
            if screens and not any(s.availableGeometry().intersects(frame) for s in screens):
                self._apply_initial_screen_geometry()
            else:
                primary = self.screen() or QApplication.primaryScreen()
                if primary is not None:
                    avail = primary.availableGeometry()
                    if self.width() > avail.width() or self.height() > avail.height():
                        self._apply_initial_screen_geometry()
        state = settings.value("windowState")
        if state:
            self.restoreState(state)

    # ------------------------------------------------------------------ #
    # UI construction
    # ------------------------------------------------------------------ #
    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Principal")
        toolbar.setObjectName("MainToolBar")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setContentsMargins(6, 4, 6, 4)
        self.addToolBar(toolbar)

        self.brand_badge = QLabel()
        self.brand_badge.setObjectName("TransparentBox")
        self.brand_badge.setFixedSize(26, 26)
        self._brand_badge_action = toolbar.addWidget(self.brand_badge)
        self._brand_badge_action.setVisible(False)

        title = QLabel(paths.APP_NAME)
        title.setObjectName("TitleLabel")
        toolbar.addWidget(title)

        toolbar.addWidget(self._spacer(14))

        self.status_label = QLabel("Offline")
        self.status_label.setObjectName("StatusOffline")
        toolbar.addWidget(self.status_label)

        toolbar.addWidget(self._spacer(10))

        self.ip_label = QLabel(self._config.host)
        self.ip_label.setObjectName("IpLabel")
        toolbar.addWidget(self.ip_label)

        expanding = QWidget()
        expanding.setObjectName("TransparentBox")
        expanding.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        toolbar.addWidget(expanding)

        ico_color = resources.icon_color_for_theme(self._config.theme)

        self.alerts_btn = QPushButton("Alertas")
        self.alerts_btn.setObjectName("AlertsButton")
        self.alerts_btn.setIcon(resources.icon(resources.ICON_BELL, ico_color))
        self.alerts_btn.setToolTip("Ver notificações e alertas ativos da NAS")
        self.alerts_btn.clicked.connect(self.open_notifications)
        toolbar.addWidget(self.alerts_btn)

        self.update_btn = QPushButton("")
        self.update_btn.setObjectName("ActionButton")
        self.update_btn.setToolTip("Abrir página da nova versão no GitHub Releases")
        self.update_btn.clicked.connect(lambda _c=False: self.open_url(self._update_release_url))
        self._update_btn_action = toolbar.addWidget(self.update_btn)
        self._update_btn_action.setVisible(False)

        toolbar.addWidget(self._spacer(4))

        self.refresh_btn = QPushButton("Atualizar")
        self.refresh_btn.setIcon(resources.icon(resources.ICON_REFRESH, ico_color))
        self.refresh_btn.setToolTip("Forçar coleta completa imediata (CPU, RAM, SMART e serviços)")
        self.refresh_btn.clicked.connect(self.force_refresh)
        toolbar.addWidget(self.refresh_btn)

        toolbar.addWidget(self._spacer(4))

        self.pdf_btn = QPushButton("Exportar PDF")
        self.pdf_btn.setIcon(resources.icon(resources.ICON_PDF, ico_color))
        self.pdf_btn.setToolTip("Exportar relatório completo em PDF")
        self.pdf_btn.clicked.connect(self.export_pdf_report)
        toolbar.addWidget(self.pdf_btn)

        toolbar.addWidget(self._spacer(4))

        self.theme_btn = QPushButton("Tema")
        self.theme_btn.setIcon(resources.theme_icon(resources.ICON_ADJUST, self._config.theme, ico_color))
        self.theme_btn.setToolTip("Alternar tema visual: Escuro → Cinza → Claro → Umbrela (umbrelOS)")
        self.theme_btn.clicked.connect(self.toggle_theme)
        toolbar.addWidget(self.theme_btn)

        toolbar.addWidget(self._spacer(4))

        self.settings_btn = QPushButton("Configurações")
        self.settings_btn.setIcon(resources.icon(resources.ICON_SETTINGS, ico_color))
        self.settings_btn.clicked.connect(lambda _c=False: self.open_settings("connection"))
        toolbar.addWidget(self.settings_btn)

        toolbar.addWidget(self._spacer(6))

        # Global Power Menu at top-right (Apple HIG / ISO 9241-110 / OMV / TrueNAS / Proxmox pattern)
        self.power_btn = QPushButton(i18n.tr("tb.power"))
        self.power_btn.setObjectName("PowerMenuButton")
        self.power_btn.setIcon(resources.theme_icon(resources.ICON_POWER, self._config.theme, ico_color))
        self.power_btn.setToolTip("Controle de energia da NAS (Ligar WoL, Reiniciar, Desligar, Agendar)")
        self.power_menu = QMenu(self)

        self._act_power_wol = QAction(i18n.tr("act.wol"), self)
        self._act_power_wol.triggered.connect(self.wake_on_lan)

        self._act_power_reboot = QAction(i18n.tr("act.reboot"), self)
        self._act_power_reboot.setEnabled(False)
        self._act_power_reboot.triggered.connect(self.reboot_nas)

        self._act_power_shutdown = QAction(i18n.tr("act.shutdown"), self)
        self._act_power_shutdown.setEnabled(False)
        self._act_power_shutdown.triggered.connect(self.shutdown_nas)

        self._act_power_check_wol = QAction(i18n.tr("act.verify_wol"), self)
        self._act_power_check_wol.setEnabled(False)
        self._act_power_check_wol.triggered.connect(self.check_and_configure_wol)

        self._act_power_schedule = QAction(i18n.tr("act.schedule_power"), self)
        self._act_power_schedule.triggered.connect(lambda _c=False: self.open_settings("power"))

        self.power_menu.addAction(self._act_power_wol)
        self.power_menu.addSeparator()
        self.power_menu.addAction(self._act_power_reboot)
        self.power_menu.addAction(self._act_power_shutdown)
        self.power_menu.addSeparator()
        self.power_menu.addAction(self._act_power_check_wol)
        self.power_menu.addAction(self._act_power_schedule)

        self.power_btn.setMenu(self.power_menu)
        toolbar.addWidget(self.power_btn)

    @staticmethod
    def _spacer(width: int) -> QWidget:
        spacer = QWidget()
        spacer.setObjectName("TransparentBox")
        spacer.setFixedWidth(width)
        return spacer

    def _build_statusbar(self) -> None:
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        self.msg_status_label = QLabel("Inicializando monitor...")
        self.status_bar.addWidget(self.msg_status_label, 1)

        self.ssh_time_label = QLabel("SSH: — ms")
        self.ssh_time_label.setStyleSheet("padding: 0 8px;")
        self.status_bar.addPermanentWidget(self.ssh_time_label)

        self.last_update_label = QLabel("Última atualização: —")
        self.last_update_label.setStyleSheet("padding: 0 8px;")
        self.status_bar.addPermanentWidget(self.last_update_label)

        self.clock_label = QLabel()
        self.clock_label.setStyleSheet("padding: 0 8px;")
        self.status_bar.addPermanentWidget(self.clock_label)

    def _build_tray_icon(self) -> None:
        self.tray_icon = QSystemTrayIcon(resources.app_icon(), self)
        self.tray_icon.setToolTip(f"{paths.APP_NAME} - Monitorando {self._config.host}")

        menu = QMenu()
        self._tray_show_action = QAction(i18n.tr("tray.show"), self)
        self._tray_show_action.triggered.connect(self._restore_from_tray)

        self._tray_wol_action = QAction(i18n.tr("tray.wol"), self)
        self._tray_wol_action.triggered.connect(self.wake_on_lan)

        self._tray_web_action = QAction(i18n.tr("tray.open_web"), self)
        self._tray_web_action.triggered.connect(self.open_omv_in_browser)

        self._tray_about_action = QAction(i18n.tr("tray.about"), self)
        self._tray_about_action.triggered.connect(self.open_about)

        self._tray_quit_action = QAction(i18n.tr("tray.quit"), self)
        self._tray_quit_action.triggered.connect(self._quit_application)

        menu.addAction(self._tray_show_action)
        menu.addSeparator()
        menu.addAction(self._tray_wol_action)
        menu.addAction(self._tray_web_action)
        menu.addSeparator()
        menu.addAction(self._tray_about_action)
        menu.addAction(self._tray_quit_action)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    # ------------------------------------------------------------------ #
    # Data handling
    # ------------------------------------------------------------------ #
    @Slot(dict)
    def _on_data_ready(self, snapshot: dict) -> None:
        self._last_snapshot = snapshot
        self.dashboard.update_data(snapshot)

        # Persist time-series sample in SQLite & refresh History/Trends only when written
        pid = self._config.active_profile_id or "default"
        trend_alerts: list[str] = []
        if self._history.record_snapshot(pid, snapshot):
            self._refresh_history_view()
            trends = self._history.detect_smart_trends(pid, days=7)
            trend_alerts = [
                f"Tendência SMART ({t['device']}): sinais de degradação nos últimos 7 dias "
                f"(Realoc. +{t['reallocated_delta']}, Pend. +{t['pending_delta']}, ATA +{t.get('ata_errors_delta', 0)})"
                for t in trends
                if t.get("degrading")
            ]

        combined_alerts = list(self.dashboard.active_alerts()) + [
            a for a in trend_alerts if a not in self.dashboard.active_alerts()
        ]
        if combined_alerts:
            self._alert_dispatcher.dispatch_alerts(
                self._config,
                combined_alerts,
                host_label=f"{self._config.profile_name} ({self._config.host})",
            )

        now_text = datetime.now().strftime("%H:%M:%S")
        self.dashboard.set_last_update(now_text)
        self.last_update_label.setText(i18n.tr("status.last_update", time=now_text))

        fetch_ms = snapshot.get("fetch_time_ms")
        if fetch_ms is not None:
            tier = "completo" if snapshot.get("is_slow_refresh") else "rápido"
            self.ssh_time_label.setText(f"SSH: {fetch_ms} ms ({tier})")
        else:
            self.ssh_time_label.setText("SSH: OK")

        self.msg_status_label.setText(i18n.tr("status.connected"))

    @Slot(bool)
    def _on_connection_changed(self, connected: bool) -> None:
        self._is_connected = bool(connected)
        self.dashboard.set_connected(connected)

        text = i18n.tr("status.online") if connected else i18n.tr("status.offline")
        obj_name = "StatusOnline" if connected else "StatusOffline"
        self.status_label.setText(text)
        self.status_label.setObjectName(obj_name)
        style = self.status_label.style()
        if style is not None:
            style.unpolish(self.status_label)
            style.polish(self.status_label)

        state_msg = "NAS conectada." if connected else "NAS offline ou inacessível."
        self.msg_status_label.setText(state_msg)
        self._sync_power_menu_state(connected)
        if connected:
            self.dashboard.clear_connection_error()
        else:
            self.ssh_time_label.setText("SSH: Offline")

        if self._config.notifications_enabled:
            self._notify(paths.APP_NAME, f"A NAS está {text.lower()}.")

    @Slot(str)
    def _on_mac_discovered(self, mac: str) -> None:
        self._config.mac_address = mac
        try:
            self._config_manager.save(self._config)
        except Exception as exc:
            logger.warning("Não foi possível salvar MAC descoberto: %s", exc)
        self.dashboard.apply_config(self._config)
        self.msg_status_label.setText(f"Endereço MAC da NAS salvo automaticamente: {mac}")

    @Slot(str)
    def _on_error(self, message: str) -> None:
        logger.warning("Monitor error: %s", message)
        self.msg_status_label.setText(f"Status: {message}")
        missing = missing_connection_fields(self._config)
        if missing:
            self.dashboard.show_connection_error(
                "Faltam dados obrigatórios para conectar à NAS: " + ", ".join(missing) + ".",
                missing_setup=True,
            )
        else:
            self.dashboard.show_connection_error(message, missing_setup=False)

    def _on_configure_connection_requested(self) -> None:
        if missing_connection_fields(self._config):
            self._maybe_show_onboarding()
        else:
            self.open_settings("connection")

    def _update_clock(self) -> None:
        self.clock_label.setText(QDateTime.currentDateTime().toString("dd/MM/yyyy HH:mm:ss"))

    def force_refresh(self) -> None:
        """Request immediate full polling on the existing background thread."""
        self.msg_status_label.setText("Atualizando todos os dados...")
        if hasattr(self, "_monitor") and self._monitor:
            if not self._monitor.isRunning():
                self._monitor.start()
            else:
                self._monitor.request_refresh(include_slow=True)

    # ------------------------------------------------------------------ #
    # Actions: Web, Wake-on-LAN, Power, Docker
    # ------------------------------------------------------------------ #
    def open_url(self, url: str) -> None:
        """Open a network service URL in the user's default browser."""
        target = (url or "").strip()
        if not target:
            return
        if not target.startswith(("http://", "https://")):
            target = f"http://{target}"
        webbrowser.open(target)
        self.msg_status_label.setText(f"Abrindo {target}...")

    def open_smb_in_file_manager(self, share: str = "") -> None:
        """Open the NAS SMB root or a specific Samba share in the OS file manager."""
        ok, msg = open_smb_share(self._config.host, share)
        self.msg_status_label.setText(msg)
        if not ok:
            QMessageBox.information(self, "Pastas SMB", msg)

    def _start_update_check(self) -> None:
        repo = str(getattr(self._config, "github_update_repo", "") or "").strip()
        if not repo or (self._update_worker and self._update_worker.isRunning()):
            return
        self._update_worker = UpdateCheckWorker(repo, paths.APP_VERSION, parent=self)
        self._update_worker.update_available.connect(self._on_update_available)
        self._update_worker.start()

    @Slot(str, str)
    def _on_update_available(self, tag: str, url: str) -> None:
        self._update_release_url = url
        self.update_btn.setText(f"⬆ {i18n.tr('tb.update_avail', tag=tag)}")
        self._update_btn_action.setVisible(True)
        self.msg_status_label.setText(f"Nova versão disponível no GitHub: {tag}")

    def open_omv_in_browser(self) -> None:
        """Open the primary configured NAS web panel in the default browser."""
        web_items = self._config.effective_web_services()
        if web_items:
            self.open_url(web_items[0]["url"])
            return
        url = self._config.omv_url or f"http://{self._config.host}"
        self.open_url(url)

    def wake_on_lan(self) -> None:
        """Send a Wake-on-LAN magic packet to the configured MAC address."""
        raw_mac = (self._config.mac_address or "").strip()
        if not raw_mac:
            box = QMessageBox(self)
            box.setWindowTitle("Wake-on-LAN")
            box.setText(
                "Para ligar a NAS pela rede é necessário configurar o endereço MAC.\n\n"
                "Dica: se a NAS estiver ligada agora, o NAS Monitor detecta o MAC automaticamente."
            )
            configure_btn = box.addButton("Configurar agora", QMessageBox.AcceptRole)
            box.addButton("Cancelar", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() == configure_btn:
                self.open_settings("network")
            return

        if not wol.is_valid_mac(raw_mac):
            QMessageBox.warning(
                self, "Wake-on-LAN", f"Endereço MAC inválido configurado: '{raw_mac}'"
            )
            return

        self.msg_status_label.setText("Enviando pacote mágico Wake-on-LAN...")
        ok, targets, detail = wol.send_wol_packet(
            mac=raw_mac,
            host=self._config.host,
            broadcast=self._config.wol_broadcast,
            port=self._config.wol_port,
        )

        if not ok:
            QMessageBox.critical(self, "Wake-on-LAN", detail)
            self.msg_status_label.setText("Falha ao enviar Wake-on-LAN.")
            return

        self.msg_status_label.setText(f"Pacote WoL enviado ({', '.join(targets)}). Aguardando NAS...")
        self._notify("Wake-on-LAN", detail)
        self._start_wol_wait()

    def _start_wol_wait(self) -> None:
        """Start waiting for the NAS to respond via SSH after a WOL packet."""
        if self._wol_worker and self._wol_worker.isRunning():
            self._wol_worker.stop()

        self._wol_worker = WolWaitWorker(self._config, parent=self)
        self._wol_worker.status_changed.connect(
            lambda msg: self.msg_status_label.setText(msg)
        )
        self._wol_worker.nas_online.connect(self._on_wol_nas_online)
        self._wol_worker.timed_out.connect(self._on_wol_timeout)
        self._wol_worker.start()

    def _on_wol_nas_online(self) -> None:
        """Called when the NAS answers SSH after Wake-on-LAN."""
        self.msg_status_label.setText("NAS ligada e online! Atualizando painel...")
        self._notify("Wake-on-LAN", "A NAS ligou e está online novamente.")
        self.force_refresh()

    def _on_wol_timeout(self) -> None:
        self.msg_status_label.setText(
            "A NAS não respondeu em 120s. Verifique BIOS (WoL), cabo de rede e MAC."
        )
        self._notify(
            "Wake-on-LAN",
            "A NAS não respondeu dentro do tempo esperado. Verifique BIOS e ethtool.",
        )

    def check_and_configure_wol(self) -> None:
        """Inspect NIC Wake-on-LAN status on the NAS and offer 1-click Debian/OMV persistence."""
        if self._action_worker and self._action_worker.isRunning():
            QMessageBox.information(
                self, "Ação em andamento", "Aguarde a conclusão da operação atual."
            )
            return

        self.msg_status_label.setText("Diagnosticando Wake-on-LAN na NAS via SSH...")
        self._action_worker = ActionWorker(self._config, commands.check_wol_status, parent=self)
        self._action_worker.result_ready.connect(self._on_wol_diag_ready)
        self._action_worker.failed.connect(
            lambda err: (
                self.msg_status_label.setText("Falha ao diagnosticar Wake-on-LAN."),
                QMessageBox.critical(self, "Diagnóstico Wake-on-LAN", err),
            )
        )
        self._action_worker.start()

    def _on_wol_diag_ready(self, info: Any) -> None:
        if not isinstance(info, dict):
            return

        iface = str(info.get("interface", "eth0"))
        mac = str(info.get("mac", "—"))
        driver = str(info.get("driver", "—"))
        ethtool_ok = bool(info.get("ethtool_installed", False))
        supports_wol = str(info.get("supports_wol", "—"))
        supports_g = bool(info.get("supports_magic_packet", False))
        wake_on = str(info.get("wake_on", "—"))
        enabled_g = bool(info.get("magic_packet_enabled", False))
        wol_service = str(info.get("wol_service", "disabled"))

        if wol.is_valid_mac(mac) and not self._config.mac_address:
            self._config.mac_address = wol.normalize_mac(mac)
            self._config_manager.save(self._config)
            self.dashboard.apply_config(self._config)

        status_line = (
            "✅ Wake-on-LAN (Magic Packet 'g') ATIVO"
            if enabled_g
            else "⚠️ Wake-on-LAN (Magic Packet 'g') INATIVO"
        )
        if not ethtool_ok:
            status_line = "❌ Utilitário 'ethtool' não está instalado na NAS (instale com: apt install ethtool)"

        details = (
            f"Interface principal: {iface}\n"
            f"Endereço MAC: {mac}\n"
            f"Driver da placa de rede: {driver}\n"
            f"Supports Wake-on: {supports_wol}\n"
            f"Estado atual (Wake-on): {wake_on}\n"
            f"Serviço persistente (wol.service): {wol_service}\n\n"
            "Lembrete: para ligar a NAS desligada, ative também 'Wake on LAN / Power On by PCI-E' "
            "na BIOS da placa-mãe da sua NAS."
        )

        self.msg_status_label.setText(f"Diagnóstico WoL concluído ({iface}: Wake-on={wake_on}).")

        box = QMessageBox(self)
        box.setWindowTitle("Diagnóstico Wake-on-LAN")
        box.setText(status_line)
        box.setInformativeText(details)

        enable_btn = None
        if ethtool_ok and (not enabled_g or wol_service != "enabled"):
            btn_label = (
                "Ativar WoL (g) + Persistir (wol.service)"
                if supports_g or supports_wol == "—"
                else "Tentar ativar WoL (g)"
            )
            enable_btn = box.addButton(btn_label, QMessageBox.AcceptRole)
        box.addButton("Fechar", QMessageBox.RejectRole)
        box.exec()

        if enable_btn is not None and box.clickedButton() == enable_btn:
            self._run_action(
                "Configurar Wake-on-LAN",
                lambda ssh: commands.enable_wol_on_nas(ssh, iface, persist=True)[1],
            )

    def open_disk_details(self, disk: dict) -> None:
        """Open the deep SMART diagnostics dialog for a selected disk."""
        dialog = DiskDetailDialog(self._config, disk, self)
        resources.exec_dismissible_dialog(dialog, self)

    @Slot(list)
    def _on_alerts_changed(self, alerts: list) -> None:
        """Update the toolbar alerts button (external dispatch runs once in _on_data_ready)."""
        self._active_alerts = [str(a) for a in alerts]
        self._dismissed_alerts &= set(self._active_alerts)
        self._refresh_alerts_button()

    def _refresh_alerts_button(self) -> None:
        unread = [a for a in self._active_alerts if a not in self._dismissed_alerts]
        total = len(self._active_alerts)
        norm = resources.normalize_theme(self._config.theme)
        ico_color = resources.icon_color_for_theme(norm)
        lbl_base = i18n.tr("tb.alerts")
        if unread:
            self.alerts_btn.setText(f"{lbl_base} ({len(unread)})")
            self.alerts_btn.setObjectName("AlertsButtonActive")
            self.alerts_btn.setIcon(resources.theme_icon(resources.ICON_BELL, norm, resources.WARNING))
        elif total > 0:
            self.alerts_btn.setText(f"{lbl_base} ({total})")
            self.alerts_btn.setObjectName("AlertsButton")
            self.alerts_btn.setIcon(resources.theme_icon(resources.ICON_BELL, norm, ico_color))
        else:
            self.alerts_btn.setText("Alertas")
            self.alerts_btn.setObjectName("AlertsButton")
            self.alerts_btn.setIcon(resources.theme_icon(resources.ICON_BELL, norm, ico_color))
        style = self.alerts_btn.style()
        if style is not None:
            style.unpolish(self.alerts_btn)
            style.polish(self.alerts_btn)

    def open_notifications(self) -> None:
        """Show hidden alerts/notifications on demand when the user clicks the Alerts button."""
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Notificações e Alertas — {paths.APP_NAME}")
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            dialog.resize(min(560, int(avail.width() * 0.72)), min(380, int(avail.height() * 0.65)))
        else:
            dialog.resize(520, 340)

        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)

        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setSpacing(8)

        if not self._active_alerts:
            empty_lbl = QLabel("✅ Nenhuma notificação ou alerta ativo no momento.")
            empty_lbl.setWordWrap(True)
            content_layout.addWidget(empty_lbl)
        else:
            disks_by_dev = {
                str(d.get("device", "")): d
                for d in self._last_snapshot.get("disks", [])
                if d.get("device")
            }
            for alert_text in self._active_alerts:
                row_widget = QWidget()
                row_layout = QHBoxLayout(row_widget)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(8)

                lbl = QLabel(f"⚠️  {alert_text}")
                lbl.setObjectName("AlertBanner")
                lbl.setWordWrap(True)
                row_layout.addWidget(lbl, 1)

                # If alert references a disk, offer a direct button to open SMART details
                matched_disk = next(
                    (disk for dev, disk in disks_by_dev.items() if dev in alert_text),
                    None,
                )
                if matched_disk is not None:
                    inspect_btn = QPushButton("Ver SMART")
                    inspect_btn.setObjectName("SmallActionBtn")
                    inspect_btn.clicked.connect(
                        lambda _c=False, d_obj=matched_disk: (dialog.accept(), self.open_disk_details(d_obj))
                    )
                    row_layout.addWidget(inspect_btn)

                content_layout.addWidget(row_widget)

        content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        if self._active_alerts:
            mark_read_btn = QPushButton("Ocultar aviso (marcar como lido)")
            mark_read_btn.clicked.connect(
                lambda: (
                    self._dismissed_alerts.update(self._active_alerts),
                    self._refresh_alerts_button(),
                    dialog.accept(),
                )
            )
            btn_row.addWidget(mark_read_btn)
        btn_row.addStretch(1)
        close_btn = QPushButton("Fechar")
        close_btn.clicked.connect(dialog.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        resources.exec_dismissible_dialog(dialog, self)

    def shutdown_nas(self) -> None:
        """Ask for confirmation and shut down the NAS safely via SSH."""
        self._confirm_and_run(
            "Desligar NAS",
            f"Tem certeza de que deseja DESLIGAR a NAS ({self._config.host}) agora?",
            lambda ssh: commands.safe_power_command(ssh, "poweroff"),
        )

    def reboot_nas(self) -> None:
        """Ask for confirmation and reboot the NAS safely via SSH."""
        self._confirm_and_run(
            "Reiniciar NAS",
            f"Tem certeza de que deseja REINICIAR a NAS ({self._config.host}) agora?",
            lambda ssh: commands.safe_power_command(ssh, "reboot"),
        )

    def run_docker_action(self, container_id: str, action: str) -> None:
        """Start, stop, or restart a Docker container on the NAS."""
        labels = {"start": "INICIAR", "stop": "PARAR", "restart": "REINICIAR"}
        verb = labels.get(action, action.upper())
        self._confirm_and_run(
            "Docker",
            f"Deseja {verb} o container '{container_id}' na NAS?",
            lambda ssh: commands.docker_container_action(ssh, container_id, action),
            refresh_after=True,
        )

    def open_docker_logs(self, container_id: str, display_name: str = "") -> None:
        """Open searchable live log viewer for a Docker container."""
        dlg = tools_dialogs.LogViewerDialog(
            self._config,
            f"Docker · {display_name or container_id}",
            lambda ssh, lines: commands.fetch_docker_logs(ssh, container_id, lines),
            parent=self,
        )
        resources.exec_dismissible_dialog(dlg, self)

    def run_systemd_action(self, service_name: str, action: str) -> None:
        """Start, stop, or restart a systemd service on the NAS."""
        labels = {"start": "INICIAR", "stop": "PARAR", "restart": "REINICIAR"}
        verb = labels.get(action, action.upper())
        self._confirm_and_run(
            "Serviço Systemd",
            f"Deseja {verb} o serviço '{service_name}' na NAS ({self._config.host})?",
            lambda ssh: commands.systemd_service_action(ssh, service_name, action),
            refresh_after=True,
        )

    def open_systemd_logs(self, service_name: str) -> None:
        """Open searchable journalctl live log viewer for a systemd service."""
        dlg = tools_dialogs.LogViewerDialog(
            self._config,
            f"systemd · {service_name}",
            lambda ssh, lines: commands.fetch_systemd_logs(ssh, service_name, lines),
            parent=self,
        )
        resources.exec_dismissible_dialog(dlg, self)

    def open_ssh_terminal(self) -> None:
        """Launch the OS native terminal connected to the active NAS via SSH."""
        ok, msg = tools_dialogs.launch_ssh_terminal(self._config)
        self.msg_status_label.setText(msg)
        if not ok:
            QMessageBox.information(self, "Terminal SSH", msg)

    def open_snippets(self) -> None:
        """Open the quick SSH snippets dialog and persist user edits."""
        def _save_snippets(snips: list[dict[str, str]]) -> None:
            self._config.snippets = snips
            self._config_manager.save(self._config)

        dlg = tools_dialogs.SnippetsDialog(self._config, on_snippets_changed=_save_snippets, parent=self)
        resources.exec_dismissible_dialog(dlg, self)

    def open_about(self) -> None:
        """Open the dynamic, self-updating About dialog."""
        dlg = tools_dialogs.AboutDialog(self._config, parent=self)
        resources.exec_dismissible_dialog(dlg, self)

    def switch_profile(self, profile_id: str) -> None:
        """Switch active NAS profile from the sidebar selector and reconnect."""
        if not profile_id or profile_id == self._config.active_profile_id:
            return
        if not self._config.switch_profile(profile_id):
            return
        self._config_manager.save(self._config)
        self._last_snapshot = {}
        self._active_alerts = []
        self._dismissed_alerts.clear()
        self.ip_label.setText(self._config.host)
        self.tray_icon.setToolTip(
            f"{paths.APP_NAME} — {self._config.profile_name} ({self._config.host})"
        )
        self.dashboard.apply_config(self._config)
        self.dashboard.set_connected(False)
        self._refresh_history_view()
        self._monitor.update_config(self._config)
        self.msg_status_label.setText(
            f"Perfil alternado para {self._config.profile_name} ({self._config.host})."
        )
        self.force_refresh()

    def add_new_profile(self) -> None:
        """Open Settings on the Multi-NAS Profiles section to add a new NAS."""
        self.open_settings("connection")

    def _refresh_history_view(self) -> None:
        pid = self._config.active_profile_id or "default"
        rng = self.dashboard.history_widget.current_range()
        series = self._history.query_system_series(pid, range_key=rng)
        trends = self._history.detect_smart_trends(pid, days=7)
        self.dashboard.history_widget.update_history(series, trends)

    def _apply_language(self) -> None:
        i18n.set_language(getattr(self._config, "language", "pt_BR"))
        self.dashboard.apply_language()
        if hasattr(self, "refresh_btn"):
            self.refresh_btn.setText(i18n.tr("tb.refresh"))
        if hasattr(self, "pdf_btn"):
            self.pdf_btn.setText(i18n.tr("tb.pdf"))
        if hasattr(self, "settings_btn"):
            self.settings_btn.setText(i18n.tr("tb.settings"))
        if hasattr(self, "power_btn"):
            self.power_btn.setText(i18n.tr("tb.power"))
            self._sync_power_menu_state(self._is_connected)
            self._act_power_reboot.setText(i18n.tr("act.reboot"))
            self._act_power_shutdown.setText(i18n.tr("act.shutdown"))
            self._act_power_check_wol.setText(i18n.tr("act.verify_wol"))
            self._act_power_schedule.setText(i18n.tr("act.schedule_power"))
        if hasattr(self, "status_label"):
            self.status_label.setText(i18n.tr("status.online") if self._is_connected else i18n.tr("status.offline"))
        if hasattr(self, "_tray_show_action"):
            self._tray_show_action.setText(i18n.tr("tray.show"))
            self._tray_wol_action.setText(i18n.tr("tray.wol"))
            self._tray_web_action.setText(i18n.tr("tray.open_web"))
            self._tray_about_action.setText(i18n.tr("tray.about"))
            self._tray_quit_action.setText(i18n.tr("tray.quit"))
        if hasattr(self, "alerts_btn"):
            self._refresh_alerts_button()

    def _maybe_show_onboarding(self) -> None:
        dlg = tools_dialogs.OnboardingDialog(self._config, self)
        if resources.exec_dismissible_dialog(dlg, self) == QDialog.DialogCode.Accepted:
            self._config = dlg.apply_to_config(self._config)
            self._config_manager.save(self._config)
            self.ip_label.setText(self._config.host)
            self.dashboard.clear_connection_error()
            self.dashboard.apply_config(self._config)
            self._apply_theme(self._config.theme)
            self._apply_language()
            self._monitor.update_config(self._config)
            self.force_refresh()

    def _confirm_and_run(
        self,
        title: str,
        message: str,
        action: Callable[[Any], Any],
        refresh_after: bool = False,
    ) -> None:
        """Confirma e executa uma ação remota em segundo plano."""
        reply = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )

        if reply != QMessageBox.Yes:
            self.msg_status_label.setText("Operação cancelada.")
            return

        self._run_action(title, action, refresh_after=refresh_after)

    def _run_action(
        self,
        title: str,
        action: Callable[[Any], Any],
        refresh_after: bool = False,
    ) -> None:
        if self._action_worker and self._action_worker.isRunning():
            QMessageBox.information(
                self,
                "Ação em andamento",
                "Já existe um comando sendo executado.",
            )
            return

        self._action_worker = ActionWorker(self._config, action, parent=self)
        self._action_worker.started_action.connect(
            lambda msg: self.msg_status_label.setText(msg)
        )

        def _on_ok(msg: str) -> None:
            final_msg = msg or "Comando executado com sucesso."
            self.msg_status_label.setText(final_msg)
            self._notify(title, final_msg)
            if refresh_after:
                QTimer.singleShot(1200, self.force_refresh)

        def _on_fail(err: str) -> None:
            self.msg_status_label.setText("Erro ao executar comando.")
            logger.error("Erro na ação '%s': %s", title, err)
            QMessageBox.critical(self, title, err or "Falha ao executar o comando no servidor.")

        self._action_worker.finished_ok.connect(_on_ok)
        self._action_worker.failed.connect(_on_fail)
        self._action_worker.start()

    # ------------------------------------------------------------------ #
    # Theme & Settings
    # ------------------------------------------------------------------ #
    def toggle_theme(self) -> None:
        """Cycle between macOS themes: Escuro (dark) → Cinza (gray) → Claro (light)."""
        current = resources.normalize_theme(self._config.theme)
        order = resources.VALID_THEMES
        next_idx = (order.index(current) + 1) % len(order)
        new_theme = order[next_idx]
        self._config.theme = new_theme
        self._config_manager.save(self._config)
        self._apply_theme(new_theme)
        label = resources.THEME_LABELS.get(new_theme, new_theme)
        self.msg_status_label.setText(f"Tema alterado para {label}.")

    def _apply_theme(self, theme: str) -> None:
        resources.ensure_fonts_loaded()
        normalized = resources.normalize_theme(theme)
        self._config.theme = normalized
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(resources.load_stylesheet(normalized))
        self.dashboard.set_theme(normalized)

        ico_color = resources.icon_color_for_theme(normalized)
        is_umbrella = normalized == resources.UMBRELLA_THEME
        short_labels = {
            resources.DARK_THEME: "Escuro",
            resources.GRAY_THEME: "Cinza",
            resources.LIGHT_THEME: "Claro",
            resources.UMBRELLA_THEME: "Umbrela",
        }
        if hasattr(self, "brand_badge") and hasattr(self, "_brand_badge_action"):
            if is_umbrella:
                pm = resources.umbrel_tile_icon(
                    resources.ICON_UMBRELLA, "#5351f3", "#7b79ff", size=24
                ).pixmap(24, 24)
                self.brand_badge.setPixmap(pm)
                self._brand_badge_action.setVisible(True)
            else:
                self._brand_badge_action.setVisible(False)
        if hasattr(self, "refresh_btn"):
            self.refresh_btn.setIcon(resources.theme_icon(resources.ICON_REFRESH, normalized, ico_color))
        if hasattr(self, "pdf_btn"):
            self.pdf_btn.setIcon(resources.theme_icon(resources.ICON_PDF, normalized, ico_color))
        if hasattr(self, "theme_btn"):
            theme_ico_color = resources.UMBREL_ACCENT_LIGHT if is_umbrella else ico_color
            self.theme_btn.setIcon(resources.theme_icon(resources.ICON_ADJUST, normalized, theme_ico_color))
            self.theme_btn.setText(f"Tema: {short_labels.get(normalized, 'Escuro')}")
        if hasattr(self, "settings_btn"):
            self.settings_btn.setIcon(resources.theme_icon(resources.ICON_SETTINGS, normalized, ico_color))
        if hasattr(self, "power_btn"):
            self._refresh_power_menu_icons(normalized)
        if hasattr(self, "alerts_btn"):
            self._refresh_alerts_button()

    def _sync_power_menu_state(self, connected: bool) -> None:
        if not hasattr(self, "_act_power_wol"):
            return
        self._act_power_wol.setEnabled(not connected)
        self._act_power_wol.setText(
            i18n.tr("act.wol_already_on") if connected else i18n.tr("act.wol")
        )
        self._act_power_reboot.setEnabled(connected)
        self._act_power_shutdown.setEnabled(connected)
        self._act_power_check_wol.setEnabled(connected)

    def _refresh_power_menu_icons(self, normalized_theme: str) -> None:
        ico_color = resources.icon_color_for_theme(normalized_theme)
        ok_col = resources.semantic_color("ok", normalized_theme)
        danger_col = resources.semantic_color("danger", normalized_theme)
        accent_col = (
            resources.UMBREL_ACCENT_LIGHT
            if normalized_theme == resources.UMBRELLA_THEME
            else resources.ACCENT_COLOR
        )
        self.power_btn.setIcon(resources.theme_icon(resources.ICON_POWER, normalized_theme, danger_col))
        self._act_power_wol.setIcon(resources.theme_icon(resources.ICON_BOLT, normalized_theme, ok_col))
        self._act_power_reboot.setIcon(resources.theme_icon(resources.ICON_REBOOT, normalized_theme, accent_col))
        self._act_power_shutdown.setIcon(resources.theme_icon(resources.ICON_SHUTDOWN, normalized_theme, danger_col))
        self._act_power_check_wol.setIcon(resources.theme_icon(resources.ICON_WRENCH, normalized_theme, ico_color))
        self._act_power_schedule.setIcon(resources.theme_icon(resources.ICON_CLOCK, normalized_theme, ico_color))

    def open_settings(self, initial_section: str = "connection") -> None:
        """Open the macOS-style settings dialog on the requested section."""
        sec = initial_section if isinstance(initial_section, str) and initial_section else "connection"
        dialog = SettingsDialog(self._config, self, initial_section=sec)
        if resources.exec_dismissible_dialog(dialog, self) == SettingsDialog.Accepted:
            self._config = dialog.result_config()
            self._config_manager.save(self._config)
            self.ip_label.setText(self._config.host)
            self.tray_icon.setToolTip(f"{paths.APP_NAME} - Monitorando {self._config.host}")
            self.dashboard.clear_connection_error()
            self.dashboard.apply_config(self._config)
            self._apply_theme(self._config.theme)
            self._apply_language()
            self._refresh_history_view()
            self._monitor.update_config(self._config)
            self.msg_status_label.setText("Configurações atualizadas.")
            self.force_refresh()

    # ------------------------------------------------------------------ #
    # PDF Export
    # ------------------------------------------------------------------ #
    def export_pdf_report(self) -> None:
        """Export the most recent snapshot as a PDF report."""
        if not self._last_snapshot:
            QMessageBox.information(self, "Exportar PDF", "Nenhum dado disponível para exportação.")
            return

        self.msg_status_label.setText("Gerando relatório PDF...")
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar relatório", "nas_companion_report.pdf", "PDF (*.pdf)"
        )
        if not path:
            self.msg_status_label.setText("Exportação cancelada.")
            return

        try:
            enriched_snapshot = dict(self._last_snapshot)
            pid = self._config.active_profile_id or "default"
            summary_24h = self._history.query_summary(pid, range_key="24h")
            if summary_24h.get("samples", 0) > 0:
                enriched_snapshot["history_24h"] = {
                    "Amostras (24h)": int(summary_24h["samples"]),
                    "CPU Média / Pico": f"{summary_24h['avg_cpu']:.1f}% / {summary_24h['max_cpu']:.1f}%",
                    "Temp. CPU Média / Pico": f"{summary_24h['avg_temp']:.1f}°C / {summary_24h['max_temp']:.1f}°C",
                    "RAM Média / Pico": f"{summary_24h['avg_ram']:.1f}% / {summary_24h['max_ram']:.1f}%",
                    "Energia Média / Pico": f"{summary_24h['avg_watts']:.1f} W / {summary_24h['max_watts']:.1f} W",
                }
            saved_path = pdf_report.export_report_pdf(
                path,
                enriched_snapshot,
                host=self._config.host,
                nas_online=self._is_connected,
                config=self._config,
                alerts=self.dashboard.active_alerts(),
            )

            self.msg_status_label.setText("Relatório PDF exportado com sucesso.")
            self._notify("Exportar PDF", f"Relatório salvo em {saved_path}")
        except Exception as exc:
            logger.error("Erro ao gerar PDF: %s", exc)
            self.msg_status_label.setText("Erro ao exportar PDF.")
            QMessageBox.critical(self, "Exportar PDF", "Ocorreu um erro ao gerar o arquivo PDF.")

    def _build_report_html(self) -> str:
        return pdf_report.build_report_html(
            self._last_snapshot,
            host=self._config.host,
            nas_online=self._is_connected,
            config=self._config,
            alerts=self.dashboard.active_alerts(),
        )

    # ------------------------------------------------------------------ #
    # Tray / notifications / lifecycle
    # ------------------------------------------------------------------ #
    def _notify(self, title: str, message: str) -> None:
        if self._config.notifications_enabled and self.tray_icon.isVisible():
            self.tray_icon.showMessage(title, message, QSystemTrayIcon.Information, 4000)

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _stop_all_workers(self) -> None:
        """Safely stop and wait for all active background workers."""
        if hasattr(self, "_monitor") and self._monitor and self._monitor.isRunning():
            self._monitor.stop()
        if hasattr(self, "_wol_worker") and self._wol_worker and self._wol_worker.isRunning():
            self._wol_worker.stop()
        if hasattr(self, "_action_worker") and self._action_worker and self._action_worker.isRunning():
            self._action_worker.stop()
        if hasattr(self, "_update_worker") and self._update_worker and self._update_worker.isRunning():
            self._update_worker.quit()
            self._update_worker.wait(1000)

    def cleanup(self) -> None:
        """Cleanly persist window state and release background workers on exit."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._save_window_state()
        self._stop_all_workers()
        if hasattr(self, "tray_icon"):
            self.tray_icon.hide()

    def _quit_application(self) -> None:
        self.cleanup()
        QApplication.instance().quit()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        self._save_window_state()
        if self._config.minimize_to_tray and self.tray_icon.isVisible():
            event.ignore()
            self.hide()
            self._notify(paths.APP_NAME, "O aplicativo continua sendo executado na bandeja.")
        else:
            self.cleanup()
            event.accept()
