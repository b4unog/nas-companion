"""
disk_detail.py
==============

Modal dialog displaying detailed SMART health diagnostics, safe filesystem
maintenance (fragmentation check/defrag, SSD TRIM, boot-time fsck scheduling),
and HD power/performance configuration (``hdparm``) for a single NAS disk.

Organized in 3 tabs so any user can inspect health, maintain partitions safely,
and tune mechanical HDD settings across different NAS machines and screen sizes.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import commands
import resources
from config import AppConfig
from dashboard import human_bytes, safe_str
from workers import ActionWorker

logger = logging.getLogger("nasmonitor.disk_detail")


# Spindown (-S) presets: (display label, hdparm -S integer value or None)
_SPINDOWN_PRESETS = [
    ("Não alterar", None),
    ("Desativado — nunca desligar motor (0)", 0),
    ("5 minutos (60)", 60),
    ("10 minutos (120)", 120),
    ("15 minutos (180)", 180),
    ("20 minutos (240)", 240),
    ("30 minutos (241)", 241),
    ("60 minutos (242)", 242),
]

# APM (-B) presets: (display label, hdparm -B integer value or None)
_APM_PRESETS = [
    ("Não alterar", None),
    ("254 — Máximo desempenho (sem economia)", 254),
    ("192 — Equilibrado", 192),
    ("127 — Economia de energia (permite standby)", 127),
]

# Write Cache (-W) presets: (display label, bool or None)
_WRITE_CACHE_PRESETS = [
    ("Não alterar", None),
    ("Ativado — melhor desempenho (padrão)", True),
    ("Desativado — maior segurança contra queda de energia", False),
]


class DiskDetailDialog(QDialog):
    """Deep SMART inspector, maintenance, and hdparm dialog for a NAS disk."""

    def __init__(
        self,
        config: AppConfig,
        disk: Dict[str, Any],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._disk = disk
        self._device = str(disk.get("device", "")).strip()
        self._partition = str(disk.get("partition", "")).strip()
        self._mount = str(disk.get("mount", "")).strip()
        self._fs_type = str(disk.get("filesystem", "")).strip().lower()
        self._disk_type = str(disk.get("type", "HDD")).strip().upper()
        self._is_ssd = self._disk_type == "SSD"
        self._is_mounted = bool(self._mount and self._mount != "—")
        self._has_partition = bool(self._partition and self._partition != "—" and self._partition.startswith("/dev/"))
        self._is_ext_fs = self._fs_type in ("ext2", "ext3", "ext4")
        self._is_ext4 = self._fs_type == "ext4"

        self._worker: Optional[ActionWorker] = None
        self._hdparm_loaded = False
        self._action_buttons: List[QPushButton] = []

        model = safe_str(disk.get("model"), default="Disco")
        self.setWindowTitle(f"Disco {self._device} — {model}")

        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(880, max(600, int(avail.width() * 0.80)))
            h = min(700, max(480, int(avail.height() * 0.84)))
            self.resize(w, h)
            self.setMinimumSize(min(560, w), min(440, h))
        else:
            self.resize(840, 660)
            self.setMinimumSize(580, 460)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # 1. Highlighted dismissible status banner (reappears next time dialog opens)
        self.status_banner = self._build_status_banner()
        root.addWidget(self.status_banner)

        # 2. Three organized tabs
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_smart_tab(), "Resumo && SMART")
        self.tabs.addTab(self._build_maintenance_tab(), "Manutenção && Erros")
        self.tabs.addTab(self._build_hdparm_tab(), "Configuração do HD")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        # 3. Footer row
        footer = QHBoxLayout()
        self.global_status = QLabel("Pronto.")
        self.global_status.setObjectName("CardHintLabel")
        close_btn = QPushButton("Fechar")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(self.global_status, 1)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        # Auto-load complete SMART report on open
        self._load_full_smart()

    # ------------------------------------------------------------------ #
    # UI Builders
    # ------------------------------------------------------------------ #
    def _build_status_banner(self) -> QFrame:
        level = str(self._disk.get("status_level", "green"))
        status_label = safe_str(self._disk.get("status_smart"), default="—")
        reason = safe_str(
            self._disk.get("status_reason"),
            default="Clique em 'Atualizar SMART completo' para consultar o relatório detalhado.",
        )

        is_light = resources.normalize_theme(self._config.theme) == resources.LIGHT_THEME
        if is_light:
            if level == "red":
                bg, fg, border, hover_bg = "#fff0f0", "#a61b1b", "#ff453a", "rgba(255, 69, 58, 0.16)"
            elif level == "yellow":
                bg, fg, border, hover_bg = "#fff7e8", "#8f4d00", "#ff9f0a", "rgba(255, 159, 10, 0.16)"
            else:
                bg, fg, border, hover_bg = "#ecfdf3", "#156f3d", "#30d158", "rgba(48, 209, 88, 0.16)"
        else:
            if level == "red":
                bg, fg, border, hover_bg = "#351b1e", "#ffd5d5", "#ff5c5c", "rgba(255, 92, 92, 0.25)"
            elif level == "yellow":
                bg, fg, border, hover_bg = "#362714", "#ffe5ba", "#f5a623", "rgba(245, 166, 35, 0.25)"
            else:
                bg, fg, border, hover_bg = "#163322", "#d6ffe6", "#3ddc84", "rgba(61, 220, 132, 0.25)"

        frame = QFrame(self)
        frame.setObjectName("DiskStatusBanner")
        frame.setStyleSheet(
            f"QFrame#DiskStatusBanner {{ background-color: {bg}; border: 1px solid {border}; "
            f"border-radius: 6px; }}"
        )

        row = QHBoxLayout(frame)
        row.setContentsMargins(10, 8, 8, 8)
        row.setSpacing(8)

        text_lbl = QLabel(f"<b>{status_label}</b><br>{reason}")
        text_lbl.setWordWrap(True)
        text_lbl.setTextFormat(Qt.RichText)
        text_lbl.setStyleSheet(f"color: {fg}; background: transparent; border: none;")

        self.dismiss_banner_btn = QPushButton("✕")
        self.dismiss_banner_btn.setFixedSize(24, 24)
        self.dismiss_banner_btn.setCursor(Qt.PointingHandCursor)
        self.dismiss_banner_btn.setToolTip("Ocultar este aviso (volta a aparecer ao reabrir a janela)")
        self.dismiss_banner_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {fg}; border: none; "
            f"border-radius: 4px; font-weight: 700; font-size: 13px; padding: 0; }}"
            f"QPushButton:hover {{ background-color: {hover_bg}; }}"
        )
        self.dismiss_banner_btn.clicked.connect(frame.hide)

        row.addWidget(text_lbl, 1)
        row.addWidget(self.dismiss_banner_btn, 0, Qt.AlignTop)
        return frame

    def _build_smart_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(10)

        info_box = QGroupBox("Resumo do Disco && Atributos SMART")
        grid = QGridLayout(info_box)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)

        disk = self._disk
        size = disk.get("size_bytes", 0) or 0
        used = disk.get("used_bytes", 0) or 0
        cap_text = human_bytes(size)
        if size > 0 and used > 0:
            cap_text += f"  ({human_bytes(used)} usado — {(used / size) * 100:.1f}%)"

        temp = disk.get("temperature_c", 0) or 0
        temp_text = f"{temp} °C" if temp > 0 else "—"
        hours = disk.get("power_on_hours", 0) or 0
        life_info = (
            {
                "age_human": disk.get("age_human", "—"),
                "remaining_human": disk.get("estimated_life_human", "—"),
                "life_level": disk.get("estimated_life_level", "muted"),
                "confidence_note": disk.get("estimated_life_note", ""),
            }
            if "estimated_life_human" in disk
            else commands.estimate_disk_lifespan(disk, disk_type=safe_str(disk.get("type"), default="HDD"))
        )
        age_str = safe_str(life_info.get("age_human"))
        hours_fmt = f"{hours:,}".replace(",", ".")
        hours_text = f"{age_str} ({hours_fmt} h)" if hours > 0 else "—"
        est_life_text = safe_str(life_info.get("remaining_human"))

        ata_errs = int(disk.get("ata_error_count", 0) or 0)
        crc_errs = int(disk.get("udma_crc_errors", 0) or 0)
        ata_crc_text = f"{ata_errs}{' (Device Fault)' if disk.get('smart_device_fault') else ''}  /  {crc_errs}"
        kio_errs = int(disk.get("kernel_io_errors", 0) or 0)
        kio_summary = str(disk.get("kernel_io_summary", "") or "").strip()
        kio_text = f"{kio_errs} ({kio_summary})" if kio_errs > 0 and kio_summary else str(kio_errs)

        silent_items = []
        if disk.get("reported_uncorrect", 0):
            silent_items.append(f"Rep.Uncorr: {disk['reported_uncorrect']}")
        if disk.get("command_timeout", 0):
            silent_items.append(f"Timeout: {disk['command_timeout']}")
        if disk.get("spin_retry_count", 0):
            silent_items.append(f"SpinRetry: {disk['spin_retry_count']}")
        if disk.get("calibration_retry_count", 0):
            silent_items.append(f"CalibRetry: {disk['calibration_retry_count']}")
        if disk.get("end_to_end_error", 0):
            silent_items.append(f"End2End: {disk['end_to_end_error']}")
        if disk.get("multi_zone_errors", 0):
            silent_items.append(f"MultiZone: {disk['multi_zone_errors']}")
        if disk.get("reallocated_event_count", 0):
            silent_items.append(f"ReallocEvt: {disk['reallocated_event_count']}")
        if (disk.get("load_cycle_count", 0) or 0) >= commands.LOAD_CYCLE_WARNING_THRESHOLD:
            silent_items.append(f"LoadCycles: {disk['load_cycle_count']:,}".replace(",", "."))
        if disk.get("nvme_critical_warning", 0):
            silent_items.append(f"NVMeCrit: 0x{int(disk['nvme_critical_warning']):02x}")
        if disk.get("smart_failing_attrs"):
            silent_items.append(", ".join(disk["smart_failing_attrs"][:2]))
        silent_text = " · ".join(silent_items) if silent_items else "Nenhum detectado"

        mount_label = safe_str(disk.get("mount"))
        if disk.get("mount_readonly"):
            mount_label += " (somente-leitura)"

        fields = [
            ("Dispositivo / Partição:", f"{safe_str(disk.get('device'))}  ·  {safe_str(disk.get('partition'))}", "Saúde SMART:", safe_str(disk.get("health"))),
            ("Modelo:", safe_str(disk.get("model")), "Temperatura:", temp_text),
            ("Número de Série:", safe_str(disk.get("serial")), "Tempo de Uso (Idade):", hours_text),
            ("Firmware / Tipo:", f"{safe_str(disk.get('firmware'))}  ·  {safe_str(disk.get('type'))}", "Vida Útil Estimada:", est_life_text),
            ("Interface / Filesystem:", f"{safe_str(disk.get('transport'))}  ·  {safe_str(disk.get('filesystem'))}", "Ciclos de Energia:", safe_str(disk.get("power_cycle_count"))),
            ("Montagem:", mount_label, "Vida Útil SSD / Realocados:", f"{safe_str(disk.get('ssd_life_remaining'))}  ·  {disk.get('reallocated_sectors', 0)}"),
            ("Capacidade:", cap_text, "Pendentes / Incorrigíveis:", f"{disk.get('pending_sectors', 0)}  /  {disk.get('offline_uncorrectable', 0)}"),
            ("Erros I/O Kernel (dmesg):", kio_text, "Erros ATA (SMART) / CRC:", ata_crc_text),
            ("Erros Silenciosos (SMART):", silent_text, "Desligamentos Abruptos:", str(disk.get("unsafe_shutdown_count", 0))),
        ]

        theme_norm = resources.normalize_theme(self._config.theme)
        life_color_hex = {
            "green": resources.semantic_color("ok", theme_norm),
            "yellow": resources.semantic_color("warning", theme_norm),
            "red": resources.semantic_color("danger", theme_norm),
        }.get(str(life_info.get("life_level", "")), "")

        for r, (k1, v1, k2, v2) in enumerate(fields):
            lk1 = QLabel(k1)
            lk1.setObjectName("CardRowLabel")
            lv1 = QLabel(v1)
            lv1.setObjectName("CardValueLabel")
            lv1.setWordWrap(True)
            lv1.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if k1 == "Erros Silenciosos (SMART):" and silent_items:
                warn_hex = resources.semantic_color("warning", theme_norm)
                lv1.setStyleSheet(f"color: {warn_hex}; font-weight: 600;")

            lk2 = QLabel(k2)
            lk2.setObjectName("CardRowLabel")
            lv2 = QLabel(v2)
            lv2.setObjectName("CardValueLabel")
            lv2.setWordWrap(True)
            lv2.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if k2 == "Vida Útil Estimada:":
                if life_color_hex:
                    lv2.setStyleSheet(f"color: {life_color_hex}; font-weight: 600;")
                if life_info.get("confidence_note"):
                    lv2.setToolTip(str(life_info["confidence_note"]))

            grid.addWidget(lk1, r, 0)
            grid.addWidget(lv1, r, 1)
            grid.addWidget(lk2, r, 2)
            grid.addWidget(lv2, r, 3)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout.addWidget(info_box)

        raw_box = QGroupBox("Relatório Técnico Completo (smartctl -a)")
        raw_layout = QVBoxLayout(raw_box)

        self.smart_hint = QLabel("Carregando relatório completo da NAS via SSH...")
        self.smart_hint.setObjectName("CardHintLabel")
        raw_layout.addWidget(self.smart_hint)

        self.raw_text = QPlainTextEdit()
        self.raw_text.setReadOnly(True)
        self.raw_text.setFont(resources.font_mono())
        self.raw_text.setPlaceholderText("Saída completa do smartctl -a aparecerá aqui...")
        raw_layout.addWidget(self.raw_text, 1)
        layout.addWidget(raw_box, 1)

        btn_row = QHBoxLayout()
        self.refresh_btn = QPushButton("Atualizar SMART completo")
        self.refresh_btn.setIcon(resources.theme_icon(resources.ICON_REFRESH, self._config.theme))
        self.refresh_btn.clicked.connect(self._load_full_smart)

        self.short_test_btn = QPushButton("Teste Rápido (Short ~2 min)")
        self.short_test_btn.setObjectName("ActionButton")
        self.short_test_btn.setIcon(resources.icon(resources.ICON_WRENCH, resources.ACCENT_COLOR))
        self.short_test_btn.setToolTip(
            "Executa um autoteste não-destrutivo rápido do próprio disco (smartctl -t short)."
        )
        self.short_test_btn.clicked.connect(self._start_short_test)

        self.long_test_btn = QPushButton("Teste Completo (Long)")
        self.long_test_btn.setIcon(resources.icon(resources.ICON_SHIELD, resources.ACCENT_COLOR))
        self.long_test_btn.setToolTip(
            "Executa uma varredura completa de superfície não-destrutiva no disco (smartctl -t long)."
        )
        self.long_test_btn.clicked.connect(self._start_long_test)

        self._action_buttons.extend([self.refresh_btn, self.short_test_btn, self.long_test_btn])
        btn_row.addWidget(self.refresh_btn)
        btn_row.addWidget(self.short_test_btn)
        btn_row.addWidget(self.long_test_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        return tab

    def _build_maintenance_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(10)

        # Target partition & safety overview
        info_box = QGroupBox("Partição e Segurança da Manutenção")
        info_layout = QVBoxLayout(info_box)

        meta = QLabel(
            f"<b>Dispositivo:</b> {safe_str(self._device)} &nbsp;·&nbsp; "
            f"<b>Tipo:</b> {safe_str(self._disk_type)} &nbsp;·&nbsp; "
            f"<b>Partição:</b> {safe_str(self._partition)} &nbsp;·&nbsp; "
            f"<b>Filesystem:</b> {safe_str(self._disk.get('filesystem'))} &nbsp;·&nbsp; "
            f"<b>Montagem:</b> {safe_str(self._mount)}"
        )
        meta.setWordWrap(True)
        meta.setTextFormat(Qt.RichText)
        info_layout.addWidget(meta)

        if self._is_ssd:
            safety_msg = (
                "ℹ️ <b>SSD detectado:</b> SSDs <u>nunca</u> devem ser desfragmentados (isso causa desgaste "
                "desnecessário das células flash sem ganho de velocidade). Para otimização de SSD, utilize o "
                "comando <b>TRIM (fstrim)</b>."
            )
        else:
            safety_msg = (
                "ℹ️ <b>HDD mecânico detectado:</b> Em sistemas ext4, você pode analisar a fragmentação "
                "somente-leitura (<code>e4defrag -c</code>) e desfragmentar online com segurança. "
                "A correção de erros (<code>fsck</code>) é sempre agendada para o próximo boot, nunca sobre "
                "partição montada em uso."
            )
        safety_lbl = QLabel(safety_msg)
        safety_lbl.setWordWrap(True)
        safety_lbl.setTextFormat(Qt.RichText)
        safety_lbl.setObjectName("CardHintLabel")
        info_layout.addWidget(safety_lbl)
        layout.addWidget(info_box)

        # Actions group
        act_box = QGroupBox("Ações de Manutenção && Correção de Erros")
        act_grid = QGridLayout(act_box)
        act_grid.setSpacing(8)

        self.fs_health_btn = QPushButton("Verificar Saúde do Filesystem (tune2fs)")
        self.fs_health_btn.setIcon(resources.icon(resources.ICON_DISK, resources.ACCENT_COLOR))
        self.fs_health_btn.clicked.connect(self._check_fs_health)
        if not (self._has_partition and (self._is_ext_fs or self._fs_type in ("", "—"))):
            self.fs_health_btn.setEnabled(False)
            self.fs_health_btn.setToolTip("Disponível para partições ext2/ext3/ext4 montadas.")
        else:
            self.fs_health_btn.setToolTip(
                f"Consulta estado de integridade, última checagem e contadores de {self._partition} (somente leitura)."
            )

        self.fsck_boot_btn = QPushButton("Agendar Correção de Erros (fsck) no Próximo Boot")
        self.fsck_boot_btn.setObjectName("ActionButton")
        self.fsck_boot_btn.setIcon(resources.icon(resources.ICON_SHIELD, resources.WARNING))
        self.fsck_boot_btn.clicked.connect(self._schedule_fsck_boot)
        if not (self._has_partition and self._is_ext_fs):
            self.fsck_boot_btn.setEnabled(False)
            self.fsck_boot_btn.setToolTip("Disponível para partições ext2/ext3/ext4.")
        else:
            self.fsck_boot_btn.setToolTip(
                f"Agenda verificação e reparo seguro de {self._partition} antes da montagem no próximo boot."
            )

        act_grid.addWidget(self.fs_health_btn, 0, 0)
        act_grid.addWidget(self.fsck_boot_btn, 0, 1)
        self._action_buttons.extend([self.fs_health_btn, self.fsck_boot_btn])

        if self._is_ssd:
            self.trim_btn = QPushButton("Executar TRIM no SSD (fstrim -v)")
            self.trim_btn.setObjectName("ActionButton")
            self.trim_btn.setIcon(resources.icon(resources.ICON_BOLT, resources.GREEN))
            self.trim_btn.clicked.connect(self._run_ssd_trim)
            if not self._is_mounted:
                self.trim_btn.setEnabled(False)
                self.trim_btn.setToolTip("O disco precisa estar montado para executar TRIM.")
            else:
                self.trim_btn.setToolTip(
                    f"Libera blocos não utilizados no SSD montado em {self._mount} mantendo o desempenho ideal."
                )
            act_grid.addWidget(self.trim_btn, 1, 0, 1, 2)
            self._action_buttons.append(self.trim_btn)
        else:
            self.frag_check_btn = QPushButton("Analisar Fragmentação (e4defrag -c)")
            self.frag_check_btn.setIcon(resources.icon(resources.ICON_WRENCH, resources.ACCENT_COLOR))
            self.frag_check_btn.clicked.connect(self._check_fragmentation)

            self.defrag_btn = QPushButton("Desfragmentar Agora (e4defrag)")
            self.defrag_btn.setObjectName("ActionButton")
            self.defrag_btn.setIcon(resources.icon(resources.ICON_PLAY, resources.GREEN))
            self.defrag_btn.clicked.connect(self._run_defragment)

            if not (self._is_mounted and self._is_ext4):
                reason_tip = "Disponível apenas para discos HDD montados em ext4."
                self.frag_check_btn.setEnabled(False)
                self.frag_check_btn.setToolTip(reason_tip)
                self.defrag_btn.setEnabled(False)
                self.defrag_btn.setToolTip(reason_tip)
            else:
                self.frag_check_btn.setToolTip(
                    f"Analisa o nível de fragmentação de {self._mount} sem alterar nenhum arquivo."
                )
                self.defrag_btn.setToolTip(
                    f"Desfragmenta arquivos fragmentados em {self._mount} de forma segura e online."
                )

            act_grid.addWidget(self.frag_check_btn, 1, 0)
            act_grid.addWidget(self.defrag_btn, 1, 1)
            self._action_buttons.extend([self.frag_check_btn, self.defrag_btn])

        layout.addWidget(act_box)

        # Output log
        out_box = QGroupBox("Resultado da Manutenção")
        out_layout = QVBoxLayout(out_box)
        self.maint_hint = QLabel("Selecione uma ação acima para inspecionar ou manter o disco.")
        self.maint_hint.setObjectName("CardHintLabel")
        out_layout.addWidget(self.maint_hint)

        self.maint_output = QPlainTextEdit()
        self.maint_output.setReadOnly(True)
        self.maint_output.setFont(resources.font_mono())
        self.maint_output.setPlaceholderText("A saída dos comandos de manutenção aparecerá aqui...")
        out_layout.addWidget(self.maint_output, 1)
        layout.addWidget(out_box, 1)

        return tab

    def _build_hdparm_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(10)

        if self._is_ssd:
            ssd_note = QLabel(
                "ℹ️ <b>SSD detectado:</b> Controles mecânicos de rotação (Spindown/Standby) e APM não se "
                "aplicam a SSDs e foram desativados por segurança. Você ainda pode consultar o estado atual "
                "e configurar o <b>Cache de Escrita (Write Cache)</b>."
            )
            ssd_note.setObjectName("InfoBanner")
            ssd_note.setWordWrap(True)
            ssd_note.setTextFormat(Qt.RichText)
            layout.addWidget(ssd_note)

        cfg_box = QGroupBox("Configurações de Energia e Desempenho (hdparm)")
        form = QFormLayout(cfg_box)
        form.setSpacing(8)

        self.spindown_combo = QComboBox()
        for label, val in _SPINDOWN_PRESETS:
            self.spindown_combo.addItem(label, val)
        if self._is_ssd:
            self.spindown_combo.setEnabled(False)
        form.addRow("Standby / Spindown (-S):", self.spindown_combo)

        self.apm_combo = QComboBox()
        for label, val in _APM_PRESETS:
            self.apm_combo.addItem(label, val)
        if self._is_ssd:
            self.apm_combo.setEnabled(False)
        form.addRow("Gerenciamento de Energia APM (-B):", self.apm_combo)

        self.wcache_combo = QComboBox()
        for label, val in _WRITE_CACHE_PRESETS:
            self.wcache_combo.addItem(label, val)
        form.addRow("Cache de Escrita (-W):", self.wcache_combo)

        self.persist_chk = QCheckBox("Persistir após reinício da NAS (/etc/hdparm.conf)")
        self.persist_chk.setChecked(True)
        form.addRow("", self.persist_chk)

        btn_row = QHBoxLayout()
        self.hdparm_read_btn = QPushButton("Ler Configuração Atual")
        self.hdparm_read_btn.setIcon(resources.theme_icon(resources.ICON_REFRESH, self._config.theme))
        self.hdparm_read_btn.clicked.connect(self._load_hdparm_info)

        self.hdparm_apply_btn = QPushButton("Aplicar Configurações")
        self.hdparm_apply_btn.setObjectName("ActionButton")
        self.hdparm_apply_btn.setIcon(resources.icon(resources.ICON_SETTINGS, resources.ACCENT_COLOR))
        self.hdparm_apply_btn.clicked.connect(self._apply_hdparm)

        self.standby_now_btn = QPushButton("Colocar HD em Standby Agora")
        self.standby_now_btn.setIcon(resources.icon(resources.ICON_POWER, resources.WARNING))
        self.standby_now_btn.clicked.connect(self._put_standby_now)
        if self._is_ssd:
            self.standby_now_btn.setEnabled(False)
            self.standby_now_btn.setToolTip("Standby mecânico não se aplica a SSDs.")
        else:
            self.standby_now_btn.setToolTip(
                f"Envia hdparm -y para colocar {self._device} em repouso imediatamente (acorda ao acessar arquivos)."
            )

        self._action_buttons.extend([self.hdparm_read_btn, self.hdparm_apply_btn, self.standby_now_btn])
        btn_row.addWidget(self.hdparm_read_btn)
        btn_row.addWidget(self.hdparm_apply_btn)
        btn_row.addWidget(self.standby_now_btn)
        btn_row.addStretch(1)
        form.addRow(btn_row)
        layout.addWidget(cfg_box)

        out_box = QGroupBox("Estado Atual && Retorno do hdparm")
        out_layout = QVBoxLayout(out_box)
        self.hdparm_hint = QLabel("Clique em 'Ler Configuração Atual' para consultar este disco.")
        self.hdparm_hint.setObjectName("CardHintLabel")
        out_layout.addWidget(self.hdparm_hint)

        self.hdparm_output = QPlainTextEdit()
        self.hdparm_output.setReadOnly(True)
        self.hdparm_output.setFont(resources.font_mono())
        self.hdparm_output.setPlaceholderText("Estado atual (active/standby, write-caching, APM) aparecerá aqui...")
        out_layout.addWidget(self.hdparm_output, 1)
        layout.addWidget(out_box, 1)

        return tab

    # ------------------------------------------------------------------ #
    # Shared Async Worker Helper
    # ------------------------------------------------------------------ #
    def _set_busy(self, busy: bool, message: str, hint_label: Optional[QLabel] = None) -> None:
        self.global_status.setText(message)
        if hint_label is not None:
            hint_label.setText(message)

        for btn in self._action_buttons:
            if busy:
                btn.setProperty("_was_enabled", btn.isEnabled())
                btn.setEnabled(False)
            else:
                was = btn.property("_was_enabled")
                if was is not None:
                    btn.setEnabled(bool(was))

    def _run_worker(
        self,
        fn: Callable[[Any], Any],
        busy_msg: str,
        hint_label: QLabel,
        on_success: Callable[[Any], None],
    ) -> None:
        if self._worker and self._worker.isRunning():
            QMessageBox.information(
                self,
                "Operação em andamento",
                "Aguarde a conclusão da operação atual antes de iniciar outra.",
            )
            return

        self._set_busy(True, busy_msg, hint_label)
        self._worker = ActionWorker(self._config, fn, parent=self)

        def _handle_ok(res: Any) -> None:
            self._set_busy(False, "Concluído.", hint_label)
            on_success(res)

        def _handle_err(err: str) -> None:
            self._set_busy(False, f"Erro: {err}", hint_label)

        self._worker.result_ready.connect(_handle_ok)
        self._worker.failed.connect(_handle_err)
        self._worker.start()

    def _on_tab_changed(self, index: int) -> None:
        # Auto-load hdparm status the first time user opens Tab 3 (when idle)
        if index == 2 and not self._hdparm_loaded and not (self._worker and self._worker.isRunning()):
            self._hdparm_loaded = True
            self._load_hdparm_info()

    # ------------------------------------------------------------------ #
    # Tab 1: SMART actions
    # ------------------------------------------------------------------ #
    def _load_full_smart(self) -> None:
        if not self._device:
            self.smart_hint.setText("Dispositivo inválido.")
            return

        def _done(text: Any) -> None:
            content = str(text or "").strip()
            self.raw_text.setPlainText(content or "Nenhuma saída retornada pelo smartctl.")
            self.smart_hint.setText(f"Relatório completo carregado para {self._device}.")

        self._run_worker(
            lambda ssh: commands.get_disk_full_smart(ssh, self._device),
            f"Lendo smartctl -a {self._device} na NAS...",
            self.smart_hint,
            _done,
        )

    def _start_short_test(self) -> None:
        if not self._device:
            return
        reply = QMessageBox.question(
            self,
            "Autoteste SMART Rápido",
            f"Deseja iniciar um autoteste SMART rápido (não-destrutivo, ~2 minutos) em {self._device}?\n\n"
            "O teste roda no próprio disco em segundo plano. Após ~2 minutos, clique em "
            "'Atualizar SMART completo' para ver o resultado na seção Self-test log.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            msg = str(text or "Autoteste SMART rápido iniciado.")
            self.smart_hint.setText("Autoteste rápido iniciado no disco. Atualize o SMART em ~2 minutos.")
            QMessageBox.information(self, "Autoteste SMART Iniciado", msg)

        self._run_worker(
            lambda ssh: commands.run_disk_smart_short_test(ssh, self._device),
            f"Iniciando smartctl -t short em {self._device}...",
            self.smart_hint,
            _done,
        )

    def _start_long_test(self) -> None:
        if not self._device:
            return
        reply = QMessageBox.question(
            self,
            "Autoteste SMART Completo (Long)",
            f"Deseja iniciar o autoteste SMART completo (extended/long) em {self._device}?\n\n"
            "• É 100% não-destrutivo e roda em segundo plano no próprio disco.\n"
            "• Em HDs grandes (ex.: 3 TB), pode levar várias horas para concluir.\n"
            "• Você pode acompanhar o progresso clicando em 'Atualizar SMART completo'.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            msg = str(text or "Autoteste SMART completo iniciado.")
            self.smart_hint.setText("Autoteste completo (long) iniciado no disco.")
            QMessageBox.information(self, "Autoteste SMART Completo Iniciado", msg)

        self._run_worker(
            lambda ssh: commands.run_disk_smart_long_test(ssh, self._device),
            f"Iniciando smartctl -t long em {self._device}...",
            self.smart_hint,
            _done,
        )

    # ------------------------------------------------------------------ #
    # Tab 2: Maintenance & Error Correction actions
    # ------------------------------------------------------------------ #
    def _check_fs_health(self) -> None:
        if not self._has_partition:
            return

        def _done(text: Any) -> None:
            self.maint_output.setPlainText(str(text or "").strip())
            self.maint_hint.setText(f"Saúde do filesystem consultada para {self._partition}.")

        self._run_worker(
            lambda ssh: commands.get_disk_fs_health(ssh, self._partition),
            f"Consultando tune2fs -l {self._partition}...",
            self.maint_hint,
            _done,
        )

    def _check_fragmentation(self) -> None:
        if not self._is_mounted:
            return

        def _done(text: Any) -> None:
            self.maint_output.setPlainText(str(text or "").strip())
            self.maint_hint.setText(f"Análise de fragmentação concluída em {self._mount}.")

        self._run_worker(
            lambda ssh: commands.check_disk_fragmentation(ssh, self._mount),
            f"Analisando fragmentação de {self._mount} (pode levar alguns instantes)...",
            self.maint_hint,
            _done,
        )

    def _run_defragment(self) -> None:
        if not self._is_mounted:
            return
        reply = QMessageBox.question(
            self,
            "Confirmar Desfragmentação Online",
            f"Deseja executar a desfragmentação online (e4defrag) em {self._mount}?\n\n"
            "• É uma operação segura para ext4 em HDDs mecânicos.\n"
            "• Pode levar vários minutos dependendo da quantidade de arquivos e atividade no disco.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            self.maint_output.setPlainText(str(text or "").strip())
            self.maint_hint.setText(f"Desfragmentação concluída em {self._mount}.")

        self._run_worker(
            lambda ssh: commands.defragment_disk(ssh, self._mount),
            f"Desfragmentando {self._mount} (aguarde)...",
            self.maint_hint,
            _done,
        )

    def _run_ssd_trim(self) -> None:
        if not self._is_mounted:
            return
        reply = QMessageBox.question(
            self,
            "Executar TRIM no SSD",
            f"Deseja executar fstrim em {self._mount}?\n\n"
            "Isso otimiza os blocos livres do SSD de forma rápida e segura.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            self.maint_output.setPlainText(str(text or "").strip())
            self.maint_hint.setText(f"TRIM concluído em {self._mount}.")

        self._run_worker(
            lambda ssh: commands.trim_ssd(ssh, self._mount),
            f"Executando fstrim -v {self._mount}...",
            self.maint_hint,
            _done,
        )

    def _schedule_fsck_boot(self) -> None:
        if not self._has_partition:
            return
        reply = QMessageBox.question(
            self,
            "Agendar Correção de Erros (fsck) no Próximo Boot",
            f"Deseja agendar uma verificação e correção de erros (fsck) para {self._partition} "
            f"no próximo reinício da NAS?\n\n"
            "• A partição NÃO será desmontada agora (seus arquivos e torrents continuam funcionando).\n"
            "• Quando a NAS for reiniciada, o Linux verificará e corrigirá erros automaticamente "
            "antes de montar o disco, e depois restaurará o contador normal.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            msg = str(text or "").strip()
            self.maint_output.setPlainText(msg)
            self.maint_hint.setText(f"fsck agendado para {self._partition} no próximo boot.")
            QMessageBox.information(self, "Verificação Agendada", msg)

        self._run_worker(
            lambda ssh: commands.schedule_fsck_on_boot(ssh, self._partition),
            f"Agendando fsck no próximo boot para {self._partition}...",
            self.maint_hint,
            _done,
        )

    # ------------------------------------------------------------------ #
    # Tab 3: HD Configuration (hdparm) actions
    # ------------------------------------------------------------------ #
    def _load_hdparm_info(self) -> None:
        if not self._device:
            return

        def _done(text: Any) -> None:
            self.hdparm_output.setPlainText(str(text or "").strip())
            self.hdparm_hint.setText(f"Configuração atual lida para {self._device}.")

        self._run_worker(
            lambda ssh: commands.get_hdparm_info(ssh, self._device),
            f"Consultando hdparm em {self._device}...",
            self.hdparm_hint,
            _done,
        )

    def _apply_hdparm(self) -> None:
        if not self._device:
            return
        spindown = None if self._is_ssd else self.spindown_combo.currentData()
        apm = None if self._is_ssd else self.apm_combo.currentData()
        wcache = self.wcache_combo.currentData()
        persist = self.persist_chk.isChecked()

        if spindown is None and apm is None and wcache is None:
            QMessageBox.information(
                self,
                "Nenhuma alteração selecionada",
                "Selecione ao menos uma opção (Standby, APM ou Cache de Escrita) diferente de 'Não alterar'.",
            )
            return

        summary_lines = [f"Aplicar as seguintes configurações em {self._device}:"]
        if spindown is not None:
            summary_lines.append(f"• Standby (-S): {self.spindown_combo.currentText()}")
        if apm is not None:
            summary_lines.append(f"• APM (-B): {self.apm_combo.currentText()}")
        if wcache is not None:
            summary_lines.append(f"• Cache de Escrita (-W): {self.wcache_combo.currentText()}")
        summary_lines.append(
            f"• Persistir em /etc/hdparm.conf: {'Sim' if persist else 'Não (apenas sessão atual)'}"
        )

        reply = QMessageBox.question(
            self,
            "Confirmar Configuração do HD",
            "\n".join(summary_lines),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            self.hdparm_output.setPlainText(str(text or "").strip())
            self.hdparm_hint.setText(f"Configurações hdparm aplicadas em {self._device}.")

        self._run_worker(
            lambda ssh: commands.apply_hdparm_settings(
                ssh,
                self._device,
                spindown=spindown,
                apm=apm,
                write_cache=wcache,
                persist=persist,
            ),
            f"Aplicando configurações hdparm em {self._device}...",
            self.hdparm_hint,
            _done,
        )

    def _put_standby_now(self) -> None:
        if not self._device or self._is_ssd:
            return
        reply = QMessageBox.question(
            self,
            "Colocar HD em Standby",
            f"Deseja colocar {self._device} em modo standby agora (hdparm -y)?\n\n"
            "O motor do HD irá parar para economizar energia e voltará a girar automaticamente "
            "assim que algum serviço (ex.: SMB, Jellyfin ou Torrent) ler ou gravar nele.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        def _done(text: Any) -> None:
            self.hdparm_output.setPlainText(str(text or "").strip())
            self.hdparm_hint.setText(f"Comando de standby enviado para {self._device}.")

        self._run_worker(
            lambda ssh: commands.put_disk_standby(ssh, self._device),
            f"Enviando hdparm -y para {self._device}...",
            self.hdparm_hint,
            _done,
        )

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker and self._worker.isRunning():
            self._worker.stop()
        super().closeEvent(event)
