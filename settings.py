"""
settings.py
===========

macOS System Settings-inspired configuration dialog for NAS Monitor.

Organizes every setting and remote NAS configuration into 5 coherent domains
via a clean left navigation sidebar:

1. ``Conexão SSH`` — Host, port, credentials, polling intervals, connection test.
2. ``Rede & IPv6`` — Wake-on-LAN (MAC, broadcast, port) and NAS IPv6 + nftables guard.
3. ``Energia & Automação`` — Energy tariff/calibration, recurring NAS shutdown/reboot, one-shot timer.
4. ``Serviços Web`` — OMV, AdGuard Home, Jellyfin, qBittorrent, Portainer, extra systemd units.
5. ``Aparência & Geral`` — 3 macOS themes (Escuro, Cinza Grafite, Claro), tray, notifications, dynamic PDF.
"""

from __future__ import annotations

import copy
import logging
import threading
from typing import Any, Callable, List, Optional

from PySide6.QtCore import QSize, Qt, QTime
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

import alerts_notifier
import commands
from config import AppConfig, validate_config
import i18n
import paths
import resources
import ssh_client
from wol import normalize_mac
from workers import ActionWorker, ConnectionTestWorker, NetworkDiscoveryWorker

logger = logging.getLogger("nasmonitor.settings")


class SettingsDialog(QDialog):
    """macOS System Settings-style modal dialog for app and NAS configuration."""

    SECTIONS = (
        ("connection", "Perfis & SSH", resources.ICON_SYSTEM),
        ("network", "Rede & IPv6", resources.ICON_NETWORK),
        ("power", "Energia & Automação", resources.ICON_CLOCK),
        ("services", "Serviços Web", resources.ICON_GLOBE),
        ("alerts", "Alertas & Webhooks", resources.ICON_BELL),
        ("general", "Aparência & Idioma", resources.ICON_PALETTE),
    )

    def __init__(
        self,
        config: AppConfig,
        parent: Optional[QWidget] = None,
        initial_section: str = "connection",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Configurações — {paths.APP_NAME} v{paths.APP_VERSION}")

        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(920, max(760, int(avail.width() * 0.78)))
            h = min(650, max(520, int(avail.height() * 0.84)))
            self.resize(min(w, avail.width()), min(h, avail.height()))
            self.setMinimumSize(min(680, avail.width()), min(460, avail.height()))
        else:
            self.resize(880, 620)
            self.setMinimumSize(680, 460)

        self._config = copy.deepcopy(config) if config is not None else AppConfig()
        self._config.ensure_profiles_synced()
        self._test_worker: Optional[ConnectionTestWorker] = None
        self._nas_worker: Optional[ActionWorker] = None
        self._scan_worker: Optional[NetworkDiscoveryWorker] = None
        self._ipv6_loaded: bool = False
        self._sched_loaded: bool = False
        self._nas_action_buttons: List[QPushButton] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(14)

        # Left macOS System Settings Sidebar
        self.nav_list = QListWidget()
        self.nav_list.setObjectName("SettingsNav")
        self.nav_list.setFixedWidth(212)
        self.nav_list.setIconSize(QSize(18, 18))
        self.nav_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        ico_color = resources.icon_color_for_theme(self._config.theme)
        for sec_key, label, icon_name in self.SECTIONS:
            loc_label = i18n.tr(f"cfg.{sec_key}", default=label)
            item = QListWidgetItem(
                resources.theme_icon(icon_name, self._config.theme, ico_color),
                f"  {loc_label}",
            )
            item.setData(Qt.UserRole, sec_key)
            self.nav_list.addItem(item)

        body.addWidget(self.nav_list)

        # Right Stacked Pages
        self.pages = QStackedWidget()
        self.pages.addWidget(self._wrap_scroll(self._build_connection_page()))
        self.pages.addWidget(self._wrap_scroll(self._build_network_ipv6_page()))
        self.pages.addWidget(self._wrap_scroll(self._build_power_automation_page()))
        self.pages.addWidget(self._wrap_scroll(self._build_services_page()))
        self.pages.addWidget(self._wrap_scroll(self._build_alerts_page()))
        self.pages.addWidget(self._wrap_scroll(self._build_appearance_general_page()))
        body.addWidget(self.pages, 1)

        root.addLayout(body, 1)

        # Footer Save / Cancel (localized & styled cleanly)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.cancel_btn = QPushButton(i18n.tr("act.cancel"))
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton(i18n.tr("act.save"))
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_accept)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

        self.nav_list.currentRowChanged.connect(self._on_section_changed)

        # Select initial section cleanly
        start_idx = 0
        for idx, (sec_key, _, _) in enumerate(self.SECTIONS):
            if sec_key == initial_section:
                start_idx = idx
                break
        self.nav_list.setCurrentRow(start_idx)

    @staticmethod
    def _wrap_scroll(inner: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(inner)
        return scroll

    @staticmethod
    def _page_header(title: str, subtitle: str) -> QWidget:
        box = QWidget()
        box.setObjectName("TransparentBox")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("PageHeaderTitle")
        s = QLabel(subtitle)
        s.setObjectName("PageHeaderSubtitle")
        s.setWordWrap(True)
        lay.addWidget(t)
        lay.addWidget(s)
        return box

    # ------------------------------------------------------------------ #
    # Page 0: Conexão SSH
    # ------------------------------------------------------------------ #
    def _build_connection_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 8, 8)
        layout.setSpacing(10)

        layout.addWidget(self._page_header(
            "Perfis & Conexão SSH",
            "Gerencie múltiplas NAS/servidores, credenciais SSH, segurança TOFU e intervalos de coleta.",
        ))

        prof_box = QGroupBox("Perfil da NAS (Multi-Servidor)")
        p_form = QFormLayout(prof_box)
        p_form.setSpacing(8)
        sel_row = QHBoxLayout()
        self.profile_selector = QComboBox()
        self._reload_profile_selector()
        self.profile_selector.currentIndexChanged.connect(self._on_profile_changed)
        add_prof_btn = QPushButton("+ Novo Perfil")
        add_prof_btn.clicked.connect(self._on_add_profile)
        self.delete_prof_btn = QPushButton("Remover")
        self.delete_prof_btn.setEnabled(len(self._config.profiles) > 1)
        self.delete_prof_btn.clicked.connect(self._on_delete_profile)
        sel_row.addWidget(self.profile_selector, 1)
        sel_row.addWidget(add_prof_btn)
        sel_row.addWidget(self.delete_prof_btn)

        self.profile_name_edit = QLineEdit(self._config.profile_name or "NAS Principal")
        self.profile_name_edit.setPlaceholderText("Ex.: NAS Principal, Backup, Raspberry Pi...")
        p_form.addRow("Perfil selecionado:", sel_row)
        p_form.addRow("Nome do perfil ativo:", self.profile_name_edit)
        layout.addWidget(prof_box)

        conn_box = QGroupBox("Servidor && Credenciais")
        form = QFormLayout(conn_box)
        form.setSpacing(8)

        host_row = QHBoxLayout()
        self.host_edit = QLineEdit(self._config.host)
        self.host_edit.setPlaceholderText("Ex.: 192.168.1.100 ou nas.local")
        self.scan_lan_btn = QPushButton(i18n.tr("act.discover_lan"))
        self.scan_lan_btn.setToolTip("Procurar servidores NAS com SSH ativo na rede local")
        self.scan_lan_btn.clicked.connect(self._on_scan_lan)
        host_row.addWidget(self.host_edit, 1)
        host_row.addWidget(self.scan_lan_btn)

        self.lan_results_combo = QComboBox()
        self.lan_results_combo.hide()
        self.lan_results_combo.currentIndexChanged.connect(self._on_lan_device_selected)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(self._config.port) if isinstance(self._config.port, int) else 22)

        self.username_edit = QLineEdit(self._config.username)
        self.username_edit.setPlaceholderText("root")

        self.password_edit = QLineEdit(self._config.password)
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Senha SSH (ou passphrase da chave)")

        key_row = QHBoxLayout()
        self.ssh_key_edit = QLineEdit(self._config.ssh_key_path)
        self.ssh_key_edit.setPlaceholderText("Opcional: ~/.ssh/id_ed25519")
        browse_btn = QPushButton("Procurar...")
        browse_btn.clicked.connect(self._browse_ssh_key)
        key_row.addWidget(self.ssh_key_edit, 1)
        key_row.addWidget(browse_btn)

        self.ssh_tofu_checkbox = QCheckBox(
            "Verificar chave do servidor SSH (TOFU — proteção contra MITM)"
        )
        self.ssh_tofu_checkbox.setChecked(bool(getattr(self._config, "ssh_strict_host_key", True)))

        tofu_row = QHBoxLayout()
        fp = ssh_client.get_saved_host_fingerprint(self._config.host, self._config.port)
        self.host_fp_label = QLabel(fp or "Ainda não registrada (será salva na 1ª conexão)")
        self.host_fp_label.setObjectName("CardHintLabel")
        self.host_fp_label.setWordWrap(True)
        reset_fp_btn = QPushButton("Redefinir Chave (TOFU)")
        reset_fp_btn.clicked.connect(self._on_reset_host_key)
        tofu_row.addWidget(self.host_fp_label, 1)
        tofu_row.addWidget(reset_fp_btn)

        test_row = QHBoxLayout()
        self.test_btn = QPushButton("Testar Conexão SSH")
        self.test_btn.setObjectName("ActionButton")
        self.test_btn.clicked.connect(self._on_test_connection)
        self.test_status_label = QLabel("")
        self.test_status_label.setWordWrap(True)
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_status_label, 1)

        form.addRow("Host / IP:", host_row)
        form.addRow("", self.lan_results_combo)
        form.addRow("Porta SSH:", self.port_spin)
        form.addRow("Usuário:", self.username_edit)
        form.addRow("Senha:", self.password_edit)
        form.addRow("Chave SSH (Opcional):", key_row)
        form.addRow(self.ssh_tofu_checkbox)
        form.addRow("Fingerprint salva:", tofu_row)
        form.addRow("", test_row)
        layout.addWidget(conn_box)

        poll_box = QGroupBox("Intervalos de Atualização")
        poll_form = QFormLayout(poll_box)
        poll_form.setSpacing(8)

        self.refresh_spin = QSpinBox()
        self.refresh_spin.setRange(1, 3600)
        self.refresh_spin.setSuffix(" s")
        self.refresh_spin.setValue(
            int(self._config.refresh_interval) if isinstance(self._config.refresh_interval, int) else 5
        )

        self.slow_refresh_spin = QSpinBox()
        self.slow_refresh_spin.setRange(5, 3600)
        self.slow_refresh_spin.setSuffix(" s")
        self.slow_refresh_spin.setValue(
            int(self._config.slow_refresh_interval)
            if isinstance(self._config.slow_refresh_interval, int)
            else 60
        )

        poll_form.addRow("Coleta rápida (CPU/RAM/Rede/Energia):", self.refresh_spin)
        poll_form.addRow("Coleta completa (Discos/SMART/Docker):", self.slow_refresh_spin)
        layout.addWidget(poll_box)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # Page 1: Rede & IPv6 (WoL + IPv6 + Firewall)
    # ------------------------------------------------------------------ #
    def _build_network_ipv6_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 8, 8)
        layout.setSpacing(10)

        layout.addWidget(self._page_header(
            "Rede & IPv6",
            "Configurações de Wake-on-LAN para ligar a NAS pela rede e gerenciamento seguro de IPv6.",
        ))

        wol_box = QGroupBox("Wake-on-LAN (Ligar pela Rede)")
        wol_form = QFormLayout(wol_box)
        wol_form.setSpacing(8)

        self.mac_edit = QLineEdit(self._config.mac_address)
        self.mac_edit.setPlaceholderText("AA:BB:CC:DD:EE:FF")

        mac_hint = QLabel(
            "Detectado automaticamente ao conectar via SSH. Usado para enviar o pacote mágico WoL."
        )
        mac_hint.setObjectName("CardHintLabel")
        mac_hint.setWordWrap(True)

        self.wol_broadcast_edit = QLineEdit(self._config.wol_broadcast)
        self.wol_broadcast_edit.setPlaceholderText("Automático (ex: 192.168.1.255)")

        self.wol_port_spin = QSpinBox()
        self.wol_port_spin.setRange(1, 65535)
        self.wol_port_spin.setValue(
            int(self._config.wol_port) if isinstance(self._config.wol_port, int) else 9
        )

        wol_form.addRow("Endereço MAC:", self.mac_edit)
        wol_form.addRow("", mac_hint)
        wol_form.addRow("Broadcast WoL (Opcional):", self.wol_broadcast_edit)
        wol_form.addRow("Porta WoL:", self.wol_port_spin)
        layout.addWidget(wol_box)

        ipv6_box = QGroupBox("IPv6 da NAS (Conectividade && Firewall)")
        ipv6_form = QFormLayout(ipv6_box)
        ipv6_form.setSpacing(8)

        self.ipv6_status_label = QLabel("Clique em 'Verificar IPv6' para consultar o status atual na NAS.")
        self.ipv6_status_label.setWordWrap(True)
        ipv6_form.addRow("Status atual:", self.ipv6_status_label)

        self.ipv6_port_spin = QSpinBox()
        self.ipv6_port_spin.setRange(0, 65535)
        self.ipv6_port_spin.setValue(0)
        self.ipv6_port_spin.setSpecialValueText("Nenhuma (0)")
        self.ipv6_port_spin.setToolTip(
            "Porta TCP/UDP do cliente Torrent liberada no firewall IPv6 da NAS (detectada automaticamente)."
        )
        ipv6_form.addRow("Porta Torrent (IPv6):", self.ipv6_port_spin)

        self.ipv6_fw_checkbox = QCheckBox(
            "Blindar portas administrativas no IPv6 (firewall nftables)"
        )
        self.ipv6_fw_checkbox.setToolTip(
            "Bloqueia SSH, OMV e WebUIs no IPv6 público, liberando apenas a porta Torrent escolhida."
        )
        self.ipv6_fw_checkbox.setChecked(True)
        ipv6_form.addRow(self.ipv6_fw_checkbox)

        ipv6_btns = QHBoxLayout()
        self.ipv6_check_btn = QPushButton("Verificar IPv6")
        self.ipv6_check_btn.clicked.connect(self._on_check_ipv6)

        self.ipv6_enable_btn = QPushButton("Ativar IPv6 na NAS")
        self.ipv6_enable_btn.setObjectName("ActionButton")
        self.ipv6_enable_btn.clicked.connect(lambda: self._on_set_ipv6(True))

        self.ipv6_disable_btn = QPushButton("Desativar IPv6")
        self.ipv6_disable_btn.clicked.connect(lambda: self._on_set_ipv6(False))

        ipv6_btns.addWidget(self.ipv6_check_btn)
        ipv6_btns.addWidget(self.ipv6_enable_btn)
        ipv6_btns.addWidget(self.ipv6_disable_btn)
        ipv6_btns.addStretch(1)
        ipv6_form.addRow(ipv6_btns)
        layout.addWidget(ipv6_box)

        self._nas_action_buttons.extend([
            self.ipv6_check_btn,
            self.ipv6_enable_btn,
            self.ipv6_disable_btn,
        ])
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # Page 2: Energia & Automação (Tarifa + Desligamento Programado + Timer)
    # ------------------------------------------------------------------ #
    def _build_power_automation_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 8, 8)
        layout.setSpacing(10)

        layout.addWidget(self._page_header(
            "Energia & Automação",
            "Tarifa de energia, calibração do consumo em Watts e desligamento programado na própria NAS.",
        ))

        tariff_box = QGroupBox("Medição && Custo de Energia")
        t_form = QFormLayout(tariff_box)
        t_form.setSpacing(8)

        energy_row = QHBoxLayout()
        self.energy_currency_edit = QLineEdit(str(getattr(self._config, "energy_currency", "R$") or "R$"))
        self.energy_currency_edit.setMaxLength(6)
        self.energy_currency_edit.setFixedWidth(60)
        self.energy_currency_edit.setPlaceholderText("R$")

        self.energy_cost_spin = QDoubleSpinBox()
        self.energy_cost_spin.setRange(0.0, 1000.0)
        self.energy_cost_spin.setDecimals(2)
        self.energy_cost_spin.setSingleStep(0.05)
        self.energy_cost_spin.setSuffix(" /kWh")
        try:
            self.energy_cost_spin.setValue(float(getattr(self._config, "energy_cost_kwh", 0.85)))
        except (ValueError, TypeError):
            self.energy_cost_spin.setValue(0.85)
        energy_row.addWidget(self.energy_currency_edit)
        energy_row.addWidget(self.energy_cost_spin, 1)

        self.power_offset_spin = QDoubleSpinBox()
        self.power_offset_spin.setRange(-200.0, 2000.0)
        self.power_offset_spin.setDecimals(1)
        self.power_offset_spin.setSingleStep(1.0)
        self.power_offset_spin.setSuffix(" W")
        self.power_offset_spin.setToolTip(
            "Deixe 0.0 W para automático. Se medir na tomada com um wattímetro, ajuste a diferença aqui."
        )
        try:
            self.power_offset_spin.setValue(float(getattr(self._config, "power_offset_watts", 0.0)))
        except (ValueError, TypeError):
            self.power_offset_spin.setValue(0.0)

        t_form.addRow("Tarifa de energia:", energy_row)
        t_form.addRow("Calibração (offset):", self.power_offset_spin)
        layout.addWidget(tariff_box)

        sched_box = QGroupBox("Desligamento Automático / Programado (na própria NAS)")
        sched_form = QFormLayout(sched_box)
        sched_form.setSpacing(8)

        self.sched_status_label = QLabel("Clique em 'Ler da NAS' para consultar o agendamento salvo.")
        self.sched_status_label.setWordWrap(True)
        sched_form.addRow("Recorrente:", self.sched_status_label)

        self.oneshot_status_label = QLabel("—")
        self.oneshot_status_label.setWordWrap(True)
        self.oneshot_status_label.setObjectName("CardHintLabel")
        sched_form.addRow("Timer único:", self.oneshot_status_label)

        action_time_row = QHBoxLayout()
        self.sched_action_combo = QComboBox()
        self.sched_action_combo.addItem("Desligar (poweroff)", "poweroff")
        self.sched_action_combo.addItem("Reiniciar (reboot)", "reboot")

        self.sched_time_edit = QTimeEdit(QTime(2, 0))
        self.sched_time_edit.setDisplayFormat("HH:mm")
        self.sched_time_edit.setFixedWidth(92)

        action_time_row.addWidget(self.sched_action_combo, 1)
        action_time_row.addWidget(QLabel("às"))
        action_time_row.addWidget(self.sched_time_edit)
        sched_form.addRow("Ação / Horário:", action_time_row)

        days_row = QHBoxLayout()
        days_row.setSpacing(6)
        self.sched_day_checks: List[QCheckBox] = []
        for day_idx, lbl in ((0, "Dom"), (1, "Seg"), (2, "Ter"), (3, "Qua"), (4, "Qui"), (5, "Sex"), (6, "Sáb")):
            chk = QCheckBox(lbl)
            chk.setChecked(True)
            chk.setProperty("dow", day_idx)
            self.sched_day_checks.append(chk)
            days_row.addWidget(chk)
        days_row.addStretch(1)
        sched_form.addRow("Dias:", days_row)

        sched_btns = QHBoxLayout()
        self.sched_read_btn = QPushButton("Ler da NAS")
        self.sched_read_btn.clicked.connect(self._on_load_power_schedule)

        self.sched_save_btn = QPushButton("Salvar na NAS")
        self.sched_save_btn.setObjectName("ActionButton")
        self.sched_save_btn.clicked.connect(self._on_save_power_schedule)

        self.sched_remove_btn = QPushButton("Remover Agendamento")
        self.sched_remove_btn.clicked.connect(self._on_remove_power_schedule)

        sched_btns.addWidget(self.sched_read_btn)
        sched_btns.addWidget(self.sched_save_btn)
        sched_btns.addWidget(self.sched_remove_btn)
        sched_btns.addStretch(1)
        sched_form.addRow(sched_btns)

        oneshot_row = QHBoxLayout()
        self.oneshot_min_spin = QSpinBox()
        self.oneshot_min_spin.setRange(1, 1440)
        self.oneshot_min_spin.setValue(60)
        self.oneshot_min_spin.setSuffix(" min")

        self.oneshot_start_btn = QPushButton("Agendar Timer Único")
        self.oneshot_start_btn.clicked.connect(self._on_schedule_oneshot)

        self.oneshot_cancel_btn = QPushButton("Cancelar Timer")
        self.oneshot_cancel_btn.clicked.connect(self._on_cancel_oneshot)

        oneshot_row.addWidget(self.oneshot_min_spin)
        oneshot_row.addWidget(self.oneshot_start_btn)
        oneshot_row.addWidget(self.oneshot_cancel_btn)
        oneshot_row.addStretch(1)
        sched_form.addRow("Executar em:", oneshot_row)

        sched_hint = QLabel(
            "Os agendamentos rodam diretamente na NAS (/etc/cron.d/nasmonitor-power e shutdown), "
            "funcionando mesmo se este computador estiver desligado."
        )
        sched_hint.setObjectName("CardHintLabel")
        sched_hint.setWordWrap(True)
        sched_form.addRow(sched_hint)
        layout.addWidget(sched_box)

        self._nas_action_buttons.extend([
            self.sched_read_btn,
            self.sched_save_btn,
            self.sched_remove_btn,
            self.oneshot_start_btn,
            self.oneshot_cancel_btn,
        ])
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # Page 3: Serviços Web & Monitoramento (Universal)
    # ------------------------------------------------------------------ #
    def _build_services_page(self) -> QWidget:
        from config import WEB_SERVICE_PRESETS

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 8, 8)
        layout.setSpacing(10)

        layout.addWidget(self._page_header(
            i18n.tr("cfg.services"),
            "Configure livremente qualquer painel web da sua NAS (OMV, TrueNAS, Proxmox, Synology, Jellyfin, Portainer, etc.).",
        ))

        self._web_services_data: list[dict[str, str]] = [
            dict(item) for item in self._config.effective_web_services()
        ]

        web_box = QGroupBox("Atalhos Web Universais (Central de Serviços Web)")
        web_lay = QVBoxLayout(web_box)
        web_lay.setSpacing(6)

        self.web_services_list = QListWidget()
        self.web_services_list.setMaximumHeight(140)
        web_lay.addWidget(self.web_services_list)

        add_row = QHBoxLayout()
        self._preset_combo = QComboBox()
        self._preset_combo.addItem("Adicionar preset rápido...", None)
        for preset in WEB_SERVICE_PRESETS:
            self._preset_combo.addItem(f"{preset['name']} ({preset['url']})", preset)
        add_preset_btn = QPushButton("Adicionar Preset")
        add_preset_btn.clicked.connect(self._on_add_web_preset)
        add_custom_btn = QPushButton("Novo Personalizado")
        add_custom_btn.clicked.connect(self._on_add_custom_web_service)
        del_web_btn = QPushButton("Remover")
        del_web_btn.clicked.connect(self._on_remove_web_service)
        add_row.addWidget(self._preset_combo, 1)
        add_row.addWidget(add_preset_btn)
        add_row.addWidget(add_custom_btn)
        add_row.addWidget(del_web_btn)
        web_lay.addLayout(add_row)

        web_hint = QLabel(
            "Dica: use {host} na URL (ex.: http://{host}:8096) para acompanhar automaticamente o IP do perfil ativo."
        )
        web_hint.setObjectName("CardHintLabel")
        web_hint.setWordWrap(True)
        web_lay.addWidget(web_hint)
        layout.addWidget(web_box)
        self._refresh_web_services_list()

        # Compatibility fields kept silently for legacy config roundtrip
        self.omv_url_edit = QLineEdit(self._config.omv_url)
        self.adguard_url_edit = QLineEdit(self._config.adguard_url)
        self.jellyfin_url_edit = QLineEdit(self._config.jellyfin_url)
        self.qbittorrent_url_edit = QLineEdit(self._config.qbittorrent_url)
        self.portainer_url_edit = QLineEdit(self._config.portainer_url)

        box = QGroupBox("Serviços Monitorados && Torrent")
        form = QFormLayout(box)
        form.setSpacing(8)

        self.show_torrent_combo = QComboBox()
        self.show_torrent_combo.addItem("Automático (mostrar só se detectado)", "auto")
        self.show_torrent_combo.addItem("Sempre mostrar", "always")
        self.show_torrent_combo.addItem("Ocultar", "hidden")
        t_idx = self.show_torrent_combo.findData(getattr(self._config, "show_torrent_card", "auto"))
        self.show_torrent_combo.setCurrentIndex(t_idx if t_idx >= 0 else 0)

        self.torrent_service_edit = QLineEdit(self._config.torrent_service)
        self.torrent_service_edit.setPlaceholderText("auto / qbittorrent-nox / transmission-daemon / none")

        self.custom_services_edit = QLineEdit(self._config.custom_services)
        self.custom_services_edit.setPlaceholderText("Ex: ollama, syncthing, fail2ban, nextcloud")

        svc_hint = QLabel(
            "Serviços extras devem ser nomes de units (systemd/OpenRC) separados por vírgula."
        )
        svc_hint.setObjectName("CardHintLabel")
        svc_hint.setWordWrap(True)

        form.addRow("Card de Torrent:", self.show_torrent_combo)
        form.addRow("Serviço de torrent:", self.torrent_service_edit)
        form.addRow("Serviços extras:", self.custom_services_edit)
        form.addRow("", svc_hint)
        layout.addWidget(box)
        layout.addStretch(1)
        return page

    def _refresh_web_services_list(self) -> None:
        self.web_services_list.clear()
        for item in self._web_services_data:
            svc_sfx = f"  [{item['service']}]" if item.get("service") else ""
            self.web_services_list.addItem(f"{item['name']} — {item['url']}{svc_sfx}")

    def _on_add_web_preset(self) -> None:
        preset = self._preset_combo.currentData()
        if not isinstance(preset, dict):
            return
        self._web_services_data.append(dict(preset))
        self._refresh_web_services_list()

    def _on_add_custom_web_service(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "Novo Serviço Web", "Nome do serviço (ex.: Immich, Nextcloud):")
        if not ok or not name.strip():
            return
        url, ok2 = QInputDialog.getText(
            self, "URL do Serviço", "URL (use {host} para o IP da NAS):", text="http://{host}:8080"
        )
        if not ok2 or not url.strip():
            return
        self._web_services_data.append({
            "name": name.strip(),
            "url": url.strip(),
            "service": "",
            "icon": "globe",
        })
        self._refresh_web_services_list()

    def _on_remove_web_service(self) -> None:
        row = self.web_services_list.currentRow()
        if 0 <= row < len(self._web_services_data):
            self._web_services_data.pop(row)
            self._refresh_web_services_list()

    # ------------------------------------------------------------------ #
    # Page 4: Alertas Externos (Telegram, Discord, Webhook / ntfy)
    # ------------------------------------------------------------------ #
    def _build_alerts_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 8, 8)
        layout.setSpacing(10)

        layout.addWidget(self._page_header(
            "Alertas & Webhooks",
            "Personalize limites de temperatura/uso e receba avisos no celular (Telegram, Discord ou ntfy/Webhook).",
        ))

        thr_box = QGroupBox("Limiares de Alerta (Personalizáveis por NAS)")
        thr_form = QFormLayout(thr_box)
        thr_form.setSpacing(8)

        self.cpu_temp_limit_spin = QSpinBox()
        self.cpu_temp_limit_spin.setRange(40, 110)
        self.cpu_temp_limit_spin.setSuffix(" °C")
        self.cpu_temp_limit_spin.setValue(int(round(float(getattr(self._config, "alert_cpu_temp_c", 70.0) or 70.0))))

        self.disk_temp_limit_spin = QSpinBox()
        self.disk_temp_limit_spin.setRange(30, 85)
        self.disk_temp_limit_spin.setSuffix(" °C")
        self.disk_temp_limit_spin.setValue(int(round(float(getattr(self._config, "alert_disk_temp_c", 50.0) or 50.0))))

        self.ram_limit_spin = QSpinBox()
        self.ram_limit_spin.setRange(60, 99)
        self.ram_limit_spin.setSuffix(" %")
        self.ram_limit_spin.setValue(int(round(float(getattr(self._config, "alert_ram_usage_pct", 90.0) or 90.0))))

        self.disk_warn_spin = QSpinBox()
        self.disk_warn_spin.setRange(50, 98)
        self.disk_warn_spin.setSuffix(" %")
        self.disk_warn_spin.setValue(int(round(float(getattr(self._config, "alert_disk_usage_warn_pct", 85.0) or 85.0))))

        self.disk_crit_spin = QSpinBox()
        self.disk_crit_spin.setRange(60, 99)
        self.disk_crit_spin.setSuffix(" %")
        self.disk_crit_spin.setValue(int(round(float(getattr(self._config, "alert_disk_usage_crit_pct", 95.0) or 95.0))))

        thr_form.addRow("Temperatura máxima da CPU:", self.cpu_temp_limit_spin)
        thr_form.addRow("Temperatura máxima de disco (HDD/SSD):", self.disk_temp_limit_spin)
        thr_form.addRow("Uso elevado de RAM:", self.ram_limit_spin)
        thr_form.addRow("Espaço em disco (aviso):", self.disk_warn_spin)
        thr_form.addRow("Espaço em disco (crítico):", self.disk_crit_spin)
        layout.addWidget(thr_box)

        tg_box = QGroupBox("Telegram Bot")
        tg_form = QFormLayout(tg_box)
        tg_form.setSpacing(8)
        self.tg_token_edit = QLineEdit(getattr(self._config, "alert_telegram_token", ""))
        self.tg_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.tg_token_edit.setPlaceholderText("123456:ABC-DEF... (criptografado localmente)")
        self.tg_chat_edit = QLineEdit(getattr(self._config, "alert_telegram_chat_id", ""))
        self.tg_chat_edit.setPlaceholderText("Ex.: 987654321")
        tg_form.addRow("Bot Token:", self.tg_token_edit)
        tg_form.addRow("Chat ID:", self.tg_chat_edit)
        layout.addWidget(tg_box)

        wh_box = QGroupBox("Discord && Webhook / ntfy.sh")
        wh_form = QFormLayout(wh_box)
        wh_form.setSpacing(8)
        self.discord_url_edit = QLineEdit(getattr(self._config, "alert_discord_url", ""))
        self.discord_url_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.discord_url_edit.setPlaceholderText("https://discord.com/api/webhooks/...")

        self.webhook_url_edit = QLineEdit(getattr(self._config, "alert_webhook_url", ""))
        self.webhook_url_edit.setPlaceholderText("https://ntfy.sh/minha-nas ou URL Webhook JSON")

        self.alert_cooldown_spin = QSpinBox()
        self.alert_cooldown_spin.setRange(1, 1440)
        self.alert_cooldown_spin.setSuffix(" min")
        self.alert_cooldown_spin.setValue(int(getattr(self._config, "alert_cooldown_minutes", 15) or 15))

        test_row = QHBoxLayout()
        test_alert_btn = QPushButton("Enviar Alerta de Teste")
        test_alert_btn.setObjectName("ActionButton")
        test_alert_btn.clicked.connect(self._on_test_external_alert)
        self.alert_test_status = QLabel("")
        self.alert_test_status.setWordWrap(True)
        test_row.addWidget(test_alert_btn)
        test_row.addWidget(self.alert_test_status, 1)

        wh_form.addRow("Discord Webhook:", self.discord_url_edit)
        wh_form.addRow("ntfy / Webhook:", self.webhook_url_edit)
        wh_form.addRow("Intervalo anti-spam:", self.alert_cooldown_spin)
        wh_form.addRow("", test_row)
        layout.addWidget(wh_box)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # Page 5: Aparência & Idioma (4 Temas + PT/EN/ES + Bandeja + PDF)
    # ------------------------------------------------------------------ #
    def _build_appearance_general_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 8, 8)
        layout.setSpacing(10)

        layout.addWidget(self._page_header(
            "Aparência & Idioma",
            "Personalize o tema visual, idioma global (PT/EN/ES), bandeja e exportação de relatórios.",
        ))

        theme_box = QGroupBox("Tema Visual && Idioma")
        t_form = QFormLayout(theme_box)
        t_form.setSpacing(8)

        self.theme_combo = QComboBox()
        for key in resources.VALID_THEMES:
            self.theme_combo.addItem(resources.THEME_LABELS[key], key)
        cur_theme = resources.normalize_theme(self._config.theme)
        idx = self.theme_combo.findData(cur_theme)
        self.theme_combo.setCurrentIndex(idx if idx >= 0 else 0)

        self.lang_combo = QComboBox()
        for lang_code, lang_label in i18n.LANGUAGES.items():
            self.lang_combo.addItem(lang_label, lang_code)
        cur_lang = i18n.normalize_language(getattr(self._config, "language", "pt_BR"))
        l_idx = self.lang_combo.findData(cur_lang)
        self.lang_combo.setCurrentIndex(l_idx if l_idx >= 0 else 0)

        theme_hint = QLabel(
            "Escolha entre Escuro (Midnight), Cinza (Space Gray), Claro (Light) ou Umbrela "
            "(inspirado no umbrelOS com fonte Inter, ícones Phosphor e cards estilo App Store)."
        )
        theme_hint.setObjectName("CardHintLabel")
        theme_hint.setWordWrap(True)

        t_form.addRow("Tema da interface:", self.theme_combo)
        t_form.addRow("Idioma / Language:", self.lang_combo)
        t_form.addRow("", theme_hint)
        layout.addWidget(theme_box)

        pref_box = QGroupBox("Comportamento && Relatórios PDF")
        p_lay = QVBoxLayout(pref_box)
        p_lay.setSpacing(8)

        self.tray_checkbox = QCheckBox("Minimizar para a bandeja do sistema ao fechar a janela")
        self.tray_checkbox.setChecked(bool(self._config.minimize_to_tray))

        self.notifications_checkbox = QCheckBox("Ativar notificações do sistema")
        self.notifications_checkbox.setChecked(bool(self._config.notifications_enabled))

        self.pdf_auto_sections_checkbox = QCheckBox(
            "Incluir automaticamente novos módulos e métricas no relatório PDF"
        )
        self.pdf_auto_sections_checkbox.setChecked(
            bool(getattr(self._config, "pdf_auto_include_new_sections", True))
        )
        self.pdf_auto_sections_checkbox.setToolTip(
            "Quando ativado, o PDF acrescenta nativamente o Consumo de Energia, Sensores, "
            "Storage Pools, Histórico e qualquer novo recurso implementado no programa."
        )

        self.check_updates_checkbox = QCheckBox(
            "Verificar atualizações disponíveis (GitHub Releases) ao iniciar"
        )
        self.check_updates_checkbox.setChecked(
            bool(getattr(self._config, "check_updates_on_start", True))
        )

        upd_row = QHBoxLayout()
        upd_lbl = QLabel("Repositório GitHub (opcional):")
        self.github_repo_edit = QLineEdit(str(getattr(self._config, "github_update_repo", "") or ""))
        self.github_repo_edit.setPlaceholderText("Ex.: seu-usuario/nas-monitor")
        upd_row.addWidget(upd_lbl)
        upd_row.addWidget(self.github_repo_edit, 1)

        p_lay.addWidget(self.tray_checkbox)
        p_lay.addWidget(self.notifications_checkbox)
        p_lay.addWidget(self.pdf_auto_sections_checkbox)
        p_lay.addWidget(self.check_updates_checkbox)
        p_lay.addLayout(upd_row)
        layout.addWidget(pref_box)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # Navigation & Async NAS Helpers
    # ------------------------------------------------------------------ #
    def _on_section_changed(self, row: int) -> None:
        if row < 0 or row >= self.pages.count():
            return
        self.pages.setCurrentIndex(row)
        ico_color = resources.icon_color_for_theme(self._config.theme)
        for idx, (_, _, icon_name) in enumerate(self.SECTIONS):
            item = self.nav_list.item(idx)
            if item is not None:
                item.setIcon(
                    resources.theme_icon(
                        icon_name, self._config.theme, "#ffffff" if idx == row else ico_color
                    )
                )
        sec_key = self.SECTIONS[row][0]
        candidate = self.result_config()
        has_creds = bool(candidate.host and (candidate.password or candidate.ssh_key_path))
        if not has_creds:
            return
        if sec_key == "network" and not self._ipv6_loaded:
            self._ipv6_loaded = True
            self._on_check_ipv6()
        elif sec_key == "power" and not self._sched_loaded:
            self._sched_loaded = True
            self._on_load_power_schedule()

    def _set_nas_actions_busy(self, busy: bool) -> None:
        for btn in self._nas_action_buttons:
            btn.setEnabled(not busy)

    def _run_nas_task(
        self,
        fn: Callable[[Any], Any],
        status_label: QLabel,
        busy_text: str,
        on_success: Callable[[Any], None],
    ) -> None:
        candidate = self.result_config()
        valid, err_msg = validate_config(candidate)
        if not valid:
            QMessageBox.warning(self, "Configuração SSH Inválida", err_msg)
            return
        if not candidate.password and not candidate.ssh_key_path:
            status_label.setText("Informe a senha ou chave SSH em 'Conexão SSH' primeiro.")
            return
        if self._nas_worker and self._nas_worker.isRunning():
            return

        self._set_nas_actions_busy(True)
        status_label.setText(busy_text)
        status_label.setStyleSheet("color: #3ba0ff;")

        self._nas_worker = ActionWorker(candidate, fn, parent=self)

        def _ok(res: Any) -> None:
            self._set_nas_actions_busy(False)
            on_success(res)

        def _fail(err: str) -> None:
            self._set_nas_actions_busy(False)
            status_label.setText(f"Erro SSH: {err}")
            status_label.setStyleSheet("color: #ff453a; font-weight: 600;")

        self._nas_worker.result_ready.connect(_ok)
        self._nas_worker.failed.connect(_fail)
        self._nas_worker.start()

    def _apply_ipv6_status_ui(self, info: dict) -> None:
        enabled = bool(info.get("enabled", False))
        summary = str(info.get("summary") or "Status IPv6 indisponível.")
        self.ipv6_status_label.setText(("🟢 " if enabled else "⚪ ") + summary)
        self.ipv6_status_label.setStyleSheet(
            f"color: {'#30d158' if enabled else '#ff9f0a'}; font-weight: 600;"
        )
        t_port = int(info.get("torrent_port") or 0)
        if t_port > 0 and self.ipv6_port_spin.value() == 0:
            self.ipv6_port_spin.setValue(t_port)

    def _apply_schedule_ui(self, info: dict) -> None:
        enabled = bool(info.get("enabled", False))
        self.sched_status_label.setText(("🟢 " if enabled else "⚪ ") + str(info.get("summary") or "—"))
        self.sched_status_label.setStyleSheet(
            f"color: {'#30d158' if enabled else '#8e95a5'}; font-weight: 600;"
        )
        self.oneshot_status_label.setText(str(info.get("oneshot_summary") or "—"))
        if enabled:
            idx = self.sched_action_combo.findData(info.get("action", "poweroff"))
            if idx >= 0:
                self.sched_action_combo.setCurrentIndex(idx)
            self.sched_time_edit.setTime(QTime(int(info.get("hour", 2)), int(info.get("minute", 0))))
            active_days = set(info.get("days") or [0, 1, 2, 3, 4, 5, 6])
            for chk in self.sched_day_checks:
                chk.setChecked(int(chk.property("dow")) in active_days)

    def _on_check_ipv6(self) -> None:
        self._run_nas_task(
            lambda ssh: commands.check_ipv6_status(ssh),
            self.ipv6_status_label,
            "Verificando IPv6 na NAS...",
            lambda res: self._apply_ipv6_status_ui(res if isinstance(res, dict) else {}),
        )

    def _on_set_ipv6(self, enable: bool) -> None:
        port_val = self.ipv6_port_spin.value() or None
        fw = self.ipv6_fw_checkbox.isChecked()
        action_txt = "ativar" if enable else "desativar"
        extra = ""
        if enable and fw:
            extra = (
                "\n• Blindagem nftables será aplicada (portas administrativas bloqueadas no IPv6"
                + (f"; apenas porta {port_val} aberta)." if port_val else ").")
            )
        reply = QMessageBox.question(
            self,
            f"{'Ativar' if enable else 'Desativar'} IPv6 na NAS",
            f"Deseja {action_txt} o IPv6 na interface principal da NAS?{extra}\n\n"
            "O processo leva cerca de 15 a 30 segundos no OpenMediaVault.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def _work(ssh: Any) -> dict:
            ok, msg = commands.set_ipv6_on_nas(
                ssh,
                enable=enable,
                protect_firewall=fw,
                torrent_port=port_val,
            )
            st = commands.check_ipv6_status(ssh)
            return {"ok": ok, "msg": msg, "status": st}

        def _done(res: Any) -> None:
            if isinstance(res, dict):
                self._apply_ipv6_status_ui(res.get("status") or {})
                if res.get("ok"):
                    QMessageBox.information(self, "IPv6 da NAS", str(res.get("msg", "")))
                else:
                    QMessageBox.warning(self, "IPv6 da NAS", str(res.get("msg", "")))

        self._run_nas_task(
            _work,
            self.ipv6_status_label,
            f"{'Ativando' if enable else 'Desativando'} IPv6 na NAS (aguarde ~20s)...",
            _done,
        )

    def _on_load_power_schedule(self) -> None:
        self._run_nas_task(
            lambda ssh: commands.get_power_schedule(ssh),
            self.sched_status_label,
            "Lendo agendamento da NAS...",
            lambda res: self._apply_schedule_ui(res if isinstance(res, dict) else {}),
        )

    def _on_save_power_schedule(self) -> None:
        days = [int(chk.property("dow")) for chk in self.sched_day_checks if chk.isChecked()]
        if not days:
            QMessageBox.warning(self, "Agendamento", "Selecione pelo menos um dia da semana.")
            return
        t = self.sched_time_edit.time()
        action = str(self.sched_action_combo.currentData() or "poweroff")
        act_lbl = "Reiniciar" if action == "reboot" else "Desligar"
        reply = QMessageBox.question(
            self,
            "Confirmar Agendamento na NAS",
            f"Salvar na NAS: {act_lbl} automaticamente às {t.hour():02d}:{t.minute():02d}?\n\n"
            "Essa programação fica salva na própria NAS e executará mesmo com este PC desligado.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def _work(ssh: Any) -> dict:
            ok, msg = commands.set_power_schedule(
                ssh, enabled=True, hour=t.hour(), minute=t.minute(), days=days, action=action
            )
            st = commands.get_power_schedule(ssh)
            return {"ok": ok, "msg": msg, "status": st}

        def _done(res: Any) -> None:
            if isinstance(res, dict):
                self._apply_schedule_ui(res.get("status") or {})
                if res.get("ok"):
                    QMessageBox.information(self, "Agendamento Salvo", str(res.get("msg", "")))
                else:
                    QMessageBox.warning(self, "Erro no Agendamento", str(res.get("msg", "")))

        self._run_nas_task(
            _work,
            self.sched_status_label,
            "Salvando agendamento na NAS...",
            _done,
        )

    def _on_remove_power_schedule(self) -> None:
        def _work(ssh: Any) -> dict:
            ok, msg = commands.set_power_schedule(ssh, enabled=False)
            st = commands.get_power_schedule(ssh)
            return {"ok": ok, "msg": msg, "status": st}

        def _done(res: Any) -> None:
            if isinstance(res, dict):
                self._apply_schedule_ui(res.get("status") or {})
                QMessageBox.information(self, "Agendamento Removido", str(res.get("msg", "")))

        self._run_nas_task(
            _work,
            self.sched_status_label,
            "Removendo agendamento da NAS...",
            _done,
        )

    def _on_schedule_oneshot(self) -> None:
        mins = self.oneshot_min_spin.value()
        action = str(self.sched_action_combo.currentData() or "poweroff")
        act_lbl = "reiniciar" if action == "reboot" else "desligar"
        reply = QMessageBox.question(
            self,
            "Confirmar Timer Único",
            f"Agendar a NAS para {act_lbl} uma única vez daqui a {mins} minuto(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def _work(ssh: Any) -> dict:
            ok, msg = commands.schedule_oneshot_power(ssh, minutes=mins, action=action)
            st = commands.get_power_schedule(ssh)
            return {"ok": ok, "msg": msg, "status": st}

        def _done(res: Any) -> None:
            if isinstance(res, dict):
                self._apply_schedule_ui(res.get("status") or {})
                QMessageBox.information(self, "Timer Agendado", str(res.get("msg", "")))

        self._run_nas_task(
            _work,
            self.oneshot_status_label,
            f"Agendando timer de {mins} min na NAS...",
            _done,
        )

    def _on_cancel_oneshot(self) -> None:
        def _work(ssh: Any) -> dict:
            ok, msg = commands.cancel_oneshot_power(ssh)
            st = commands.get_power_schedule(ssh)
            return {"ok": ok, "msg": msg, "status": st}

        def _done(res: Any) -> None:
            if isinstance(res, dict):
                self._apply_schedule_ui(res.get("status") or {})
                QMessageBox.information(self, "Timer Cancelado", str(res.get("msg", "")))

        self._run_nas_task(
            _work,
            self.oneshot_status_label,
            "Cancelando timer pendente na NAS...",
            _done,
        )

    def _browse_ssh_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Chave Privada SSH",
            "",
            "Todos os arquivos (*)",
        )
        if path:
            self.ssh_key_edit.setText(path)

    def _on_test_connection(self) -> None:
        candidate = self.result_config()
        valid, error_msg = validate_config(candidate)
        if not valid:
            self.test_status_label.setText(error_msg)
            self.test_status_label.setStyleSheet("color: #ff453a; font-weight: 600;")
            return

        if self._test_worker and self._test_worker.isRunning():
            return

        self.test_btn.setEnabled(False)
        self.test_status_label.setText("Testando conexão SSH...")
        self.test_status_label.setStyleSheet("color: #3ba0ff;")

        self._test_worker = ConnectionTestWorker(candidate, parent=self)
        self._test_worker.completed.connect(self._on_test_finished)
        self._test_worker.start()

    def _on_test_finished(self, ok: bool, msg: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_status_label.setText(msg)
        color = resources.semantic_color("ok" if ok else "danger", self._config.theme)
        self.test_status_label.setStyleSheet(f"color: {color}; font-weight: 600;")

    def _on_scan_lan(self) -> None:
        if self._scan_worker and self._scan_worker.isRunning():
            return
        self.scan_lan_btn.setEnabled(False)
        self.test_status_label.setText("🔍 Procurando servidores NAS / SSH na rede local...")
        self.test_status_label.setStyleSheet("")
        self._scan_worker = NetworkDiscoveryWorker(ssh_port=self.port_spin.value(), parent=self)
        self._scan_worker.finished_scan.connect(self._on_scan_lan_finished)
        self._scan_worker.start()

    def _on_scan_lan_finished(self, devices: list) -> None:
        self.scan_lan_btn.setEnabled(True)
        self.lan_results_combo.blockSignals(True)
        self.lan_results_combo.clear()
        if not devices:
            self.lan_results_combo.hide()
            self.test_status_label.setText("Nenhuma NAS com SSH encontrada na rede local.")
            self.test_status_label.setStyleSheet(
                f"color: {resources.semantic_color('warning', self._config.theme)}; font-weight: 600;"
            )
            self.lan_results_combo.blockSignals(False)
            return
        self.lan_results_combo.addItem(f"NAS encontradas ({len(devices)}) — clique para usar...", "")
        for dev in devices:
            self.lan_results_combo.addItem(dev.display_label, dev.ip)
        self.lan_results_combo.show()
        self.lan_results_combo.blockSignals(False)
        if len(devices) == 1:
            self.lan_results_combo.setCurrentIndex(1)
        self.test_status_label.setText(f"✅ {len(devices)} dispositivo(s) SSH encontrado(s) na rede local.")
        self.test_status_label.setStyleSheet(
            f"color: {resources.semantic_color('ok', self._config.theme)}; font-weight: 600;"
        )

    def _on_lan_device_selected(self, index: int) -> None:
        if index <= 0:
            return
        ip = str(self.lan_results_combo.itemData(index) or "").strip()
        if ip:
            self.host_edit.setText(ip)

    # ------------------------------------------------------------------ #
    # Multi-NAS Profile, SSH TOFU & External Alert Handlers
    # ------------------------------------------------------------------ #
    def _reload_profile_selector(self) -> None:
        self._config.ensure_profiles_synced()
        self.profile_selector.blockSignals(True)
        self.profile_selector.clear()
        sel_idx = 0
        for idx, prof in enumerate(self._config.profiles):
            if not isinstance(prof, dict):
                continue
            pid = str(prof.get("id", ""))
            pname = str(prof.get("name") or prof.get("host") or "NAS")
            self.profile_selector.addItem(f"{pname} ({prof.get('host', '')})", pid)
            if pid == self._config.active_profile_id:
                sel_idx = idx
        self.profile_selector.setCurrentIndex(sel_idx)
        self.profile_selector.blockSignals(False)
        if hasattr(self, "delete_prof_btn"):
            self.delete_prof_btn.setEnabled(len(self._config.profiles) > 1)

    def _sync_fields_into_config(self) -> None:
        self._config = self.result_config()

    def _populate_profile_fields(self) -> None:
        self.profile_name_edit.setText(self._config.profile_name)
        self.host_edit.setText(self._config.host)
        self.port_spin.setValue(int(self._config.port or 22))
        self.username_edit.setText(self._config.username)
        self.password_edit.setText(self._config.password)
        self.ssh_key_edit.setText(self._config.ssh_key_path)
        self.ssh_tofu_checkbox.setChecked(bool(self._config.ssh_strict_host_key))
        if hasattr(self, "delete_prof_btn"):
            self.delete_prof_btn.setEnabled(len(self._config.profiles) > 1)
        fp_txt = ssh_client.get_saved_host_fingerprint(self._config.host, self._config.port) or "Ainda não registrada"
        self.host_fp_label.setText(fp_txt)
        self.mac_edit.setText(self._config.mac_address)
        self.wol_broadcast_edit.setText(self._config.wol_broadcast)
        self.wol_port_spin.setValue(int(self._config.wol_port or 9))
        self.omv_url_edit.setText(self._config.omv_url)
        self.adguard_url_edit.setText(self._config.adguard_url)
        self.jellyfin_url_edit.setText(self._config.jellyfin_url)
        self.qbittorrent_url_edit.setText(self._config.qbittorrent_url)
        self.portainer_url_edit.setText(self._config.portainer_url)
        self.custom_services_edit.setText(self._config.custom_services)
        self.torrent_service_edit.setText(self._config.torrent_service)
        self.energy_cost_spin.setValue(float(self._config.energy_cost_kwh or 0.85))
        self.energy_currency_edit.setText(self._config.energy_currency or "R$")
        self.power_offset_spin.setValue(float(self._config.power_offset_watts or 0.0))
        self.cpu_temp_limit_spin.setValue(int(round(float(getattr(self._config, "alert_cpu_temp_c", 70.0) or 70.0))))
        self.disk_temp_limit_spin.setValue(int(round(float(getattr(self._config, "alert_disk_temp_c", 50.0) or 50.0))))
        self.ram_limit_spin.setValue(int(round(float(getattr(self._config, "alert_ram_usage_pct", 90.0) or 90.0))))
        self.disk_warn_spin.setValue(int(round(float(getattr(self._config, "alert_disk_usage_warn_pct", 85.0) or 85.0))))
        self.disk_crit_spin.setValue(int(round(float(getattr(self._config, "alert_disk_usage_crit_pct", 95.0) or 95.0))))

    def _on_profile_changed(self, index: int) -> None:
        if index < 0:
            return
        pid = self.profile_selector.itemData(index)
        if not pid or pid == self._config.active_profile_id:
            return
        self._sync_fields_into_config()
        if self._config.switch_profile(str(pid)):
            self._populate_profile_fields()

    def _on_add_profile(self) -> None:
        name, ok = QInputDialog.getText(self, "Novo Perfil de NAS", "Nome do servidor (ex.: Raspberry Pi, NAS Backup):")
        if not ok or not name.strip():
            return
        host, ok2 = QInputDialog.getText(self, "Novo Perfil de NAS", "IP ou Hostname SSH:", text="192.168.1.101")
        if not ok2 or not host.strip():
            return
        self._sync_fields_into_config()
        self._config.add_profile(name.strip(), host.strip())
        self._reload_profile_selector()
        self._populate_profile_fields()

    def _on_delete_profile(self) -> None:
        if len(self._config.profiles) <= 1:
            QMessageBox.information(self, "Perfis", "É necessário manter pelo menos 1 perfil cadastrado.")
            return
        reply = QMessageBox.question(
            self,
            "Remover Perfil",
            f"Deseja remover o perfil '{self._config.profile_name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._config.delete_profile(self._config.active_profile_id)
        self._reload_profile_selector()
        self._populate_profile_fields()

    def _on_reset_host_key(self) -> None:
        host = self.host_edit.text().strip()
        port = self.port_spin.value()
        removed = ssh_client.reset_saved_host_key(host, port)
        self.host_fp_label.setText(
            "Chave removida — será revalidada na próxima conexão."
            if removed
            else "Nenhuma chave salva para este host."
        )

    def _on_test_external_alert(self) -> None:
        candidate = self.result_config()
        if not alerts_notifier.ExternalAlertDispatcher.has_any_channel(candidate):
            self.alert_test_status.setText("Configure ao menos um canal (Telegram, Discord ou Webhook/ntfy).")
            self.alert_test_status.setStyleSheet("color: #f5a623;")
            return
        results = alerts_notifier.send_alert_sync(
            candidate,
            f"Teste - {candidate.profile_name} ({candidate.host})",
            f"Notificação de teste enviada com sucesso pelo {paths.APP_NAME} v{paths.APP_VERSION}!",
        )
        summary = " · ".join(
            f"{chan}: {'✅ OK' if ok else f'❌ {info}'}" for chan, ok, info in results
        )
        all_ok = all(ok for _, ok, _ in results)
        tone = "ok" if all_ok else "danger"
        col = resources.semantic_color(tone, candidate.theme)
        self.alert_test_status.setText(summary)
        self.alert_test_status.setStyleSheet(f"color: {col}; font-weight: 600;")

    def _on_accept(self) -> None:
        """Validate dialog field inputs before accepting and closing."""
        candidate = self.result_config()
        valid, error_msg = validate_config(candidate)
        if not valid:
            logger.warning("Tentativa de salvar configurações inválidas: %s", error_msg)
            QMessageBox.warning(self, "Configuração Inválida", error_msg)
            return

        logger.info("Configurações validadas com sucesso no diálogo.")
        self.accept()

    def result_config(self) -> AppConfig:
        """Build and return an :class:`AppConfig` from the current field values."""
        raw_mac = self.mac_edit.text().strip()
        normalized_mac = normalize_mac(raw_mac)
        selected_theme = str(self.theme_combo.currentData() or resources.DARK_THEME)
        selected_lang = str(self.lang_combo.currentData() or i18n.DEFAULT_LANGUAGE)

        cfg = AppConfig(
            profile_name=self.profile_name_edit.text().strip() or self.host_edit.text().strip() or "NAS Principal",
            active_profile_id=self._config.active_profile_id or "default",
            profiles=copy.deepcopy(self._config.profiles),
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            username=self.username_edit.text().strip(),
            password=self.password_edit.text(),
            ssh_key_path=self.ssh_key_edit.text().strip(),
            ssh_strict_host_key=self.ssh_tofu_checkbox.isChecked(),
            refresh_interval=self.refresh_spin.value(),
            slow_refresh_interval=self.slow_refresh_spin.value(),
            mac_address=normalized_mac,
            wol_broadcast=self.wol_broadcast_edit.text().strip(),
            wol_port=self.wol_port_spin.value(),
            omv_url=self.omv_url_edit.text().strip(),
            adguard_url=self.adguard_url_edit.text().strip(),
            jellyfin_url=self.jellyfin_url_edit.text().strip(),
            qbittorrent_url=self.qbittorrent_url_edit.text().strip(),
            portainer_url=self.portainer_url_edit.text().strip(),
            web_services=copy.deepcopy(self._web_services_data),
            custom_services=self.custom_services_edit.text().strip(),
            theme=resources.normalize_theme(selected_theme),
            language=i18n.normalize_language(selected_lang),
            torrent_service=self.torrent_service_edit.text().strip() or "auto",
            show_torrent_card=str(self.show_torrent_combo.currentData() or "auto"),
            minimize_to_tray=self.tray_checkbox.isChecked(),
            notifications_enabled=self.notifications_checkbox.isChecked(),
            energy_cost_kwh=round(self.energy_cost_spin.value(), 2),
            energy_currency=self.energy_currency_edit.text().strip() or "R$",
            power_offset_watts=round(self.power_offset_spin.value(), 1),
            pdf_auto_include_new_sections=self.pdf_auto_sections_checkbox.isChecked(),
            alert_telegram_token=self.tg_token_edit.text().strip(),
            alert_telegram_chat_id=self.tg_chat_edit.text().strip(),
            alert_discord_url=self.discord_url_edit.text().strip(),
            alert_webhook_url=self.webhook_url_edit.text().strip(),
            alert_cooldown_minutes=self.alert_cooldown_spin.value(),
            alert_cpu_temp_c=float(self.cpu_temp_limit_spin.value()),
            alert_disk_temp_c=float(self.disk_temp_limit_spin.value()),
            alert_ram_usage_pct=float(self.ram_limit_spin.value()),
            alert_disk_usage_warn_pct=float(self.disk_warn_spin.value()),
            alert_disk_usage_crit_pct=float(max(self.disk_crit_spin.value(), self.disk_warn_spin.value())),
            check_updates_on_start=self.check_updates_checkbox.isChecked(),
            github_update_repo=self.github_repo_edit.text().strip(),
            snippets=copy.deepcopy(self._config.snippets),
        )
        cfg.ensure_profiles_synced()
        return cfg

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._nas_worker and self._nas_worker.isRunning():
            self._nas_worker.stop()
        if self._scan_worker and self._scan_worker.isRunning():
            self._scan_worker.cancel()
            self._scan_worker.quit()
            self._scan_worker.wait(1500)
        super().closeEvent(event)
