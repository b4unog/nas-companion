"""
dashboard.py
============

The main dashboard widget: a responsive grid of theme-aware cards
(:class:`QGroupBox`) showing the NAS Control Panel (Wake-on-LAN, Reboot,
Shutdown, WoL Diagnostics), Network Web Services (OMV, AdGuard Home,
Jellyfin, Portainer), System, CPU, RAM, Network, Services, Torrent, RAID,
Filesystem, Docker containers (with Start/Stop/Restart), and Disks/SMART.
"""

from __future__ import annotations

from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Tuple, Union

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import alerts_engine
import commands
from config import AppConfig
from formatting import format_bytes as human_bytes
from history_ui import HistoryDashboardWidget, StoragePoolsCard
import i18n
import paths
import resources


def human_bytes(value: Optional[Union[float, int, str]]) -> str:
    """Format a byte count as a human readable string (KB/MB/GB/TB)."""
    if value is None or value == "" or value == "-":
        return "—"
    try:
        val = float(value)
    except (ValueError, TypeError):
        return "—"
    if val == 0:
        return "0 B"
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(val) < step:
            return f"{val:.1f} {unit}"
        val /= step
    return f"{val:.1f} EB"


def safe_str(value: Optional[Union[str, int, float]], suffix: str = "", default: str = "—") -> str:
    """Return string representation or fallback '—' when value is missing."""
    if value is None or value == "" or value == "-":
        return default
    s = str(value).strip()
    if not s or s.lower() in ("none", "null", "unknown"):
        return default
    return f"{s}{suffix}"


def _repolish(widget: QWidget) -> None:
    """Re-apply QSS styling after dynamic objectName/property changes."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _pct_bar(value: float) -> QProgressBar:
    """Create a theme-aware progress bar for percentages."""
    bar = QProgressBar()
    bar.setRange(0, 100)
    clamped = max(0.0, min(100.0, float(value or 0)))
    bar.setValue(int(clamped))
    bar.setTextVisible(True)
    bar.setFormat(f"{clamped:.1f}%")
    bar.setAlignment(Qt.AlignCenter)
    bar.setMinimumWidth(145)
    _apply_bar_severity(bar, clamped)
    return bar


def _apply_bar_severity(bar: QProgressBar, value: float) -> None:
    """Set dynamic QSS severity property without hardcoding theme colors."""
    if value >= 90:
        severity = "danger"
    elif value >= 70:
        severity = "warning"
    else:
        severity = "ok"

    if bar.property("severity") != severity:
        bar.setProperty("severity", severity)
        _repolish(bar)


class _Card(QFrame):
    """Base class for macOS-style elevated dashboard cards styled via global QSS."""

    def __init__(self, title: str, icon_symbol: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MacCard")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)

        clean_title = title.replace("&&", "&")
        header_text = f"{icon_symbol}  {clean_title}" if icon_symbol else clean_title
        self._title_label = QLabel(header_text)
        self._title_label.setObjectName("MacCardTitle")
        outer.addWidget(self._title_label)

        sep = QFrame()
        sep.setObjectName("CardSeparator")
        sep.setFrameShape(QFrame.HLine)
        outer.addWidget(sep)

        self._rows_layout = QVBoxLayout()
        self._rows_layout.setSpacing(6)
        self._rows_layout.setContentsMargins(0, 2, 0, 0)
        outer.addLayout(self._rows_layout, 1)

    def _add_row(self, label: str, value_widget: QWidget) -> QLabel:
        row = QHBoxLayout()
        row.setContentsMargins(0, 1, 0, 1)
        lbl = QLabel(label)
        lbl.setObjectName("CardRowLabel")
        row.addWidget(lbl)
        row.addStretch(1)
        row.addWidget(value_widget)
        self._rows_layout.addLayout(row)
        return lbl

    @staticmethod
    def _value_label(text: str = "—") -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("CardValueLabel")
        return lbl


class ControlPanelCard(_Card):
    """Hero server identity card with contextual non-destructive quick actions (SMB, SSH, WoL when offline).

    Destructive power actions (Reboot / Shutdown) live in the global top-bar Power menu
    following Apple HIG & ISO 9241-110 error-prevention guidelines.
    """

    wol_requested = Signal()
    reboot_requested = Signal()
    shutdown_requested = Signal()
    wol_check_requested = Signal()
    smb_share_requested = Signal(str)
    terminal_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Servidor NAS", "🖥️", parent)
        self.setObjectName("ControlPanelCard")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)

        self._connected = False
        self._host = "—"
        self._mac = ""
        self._os_summary = "Linux / NAS"
        self._compact = False
        self._smb_shares: List[str] = []
        self._theme = resources.DARK_THEME

        self._container_grid = QGridLayout()
        self._container_grid.setHorizontalSpacing(16)
        self._container_grid.setVerticalSpacing(10)

        # Left: Identity & status
        self._info_widget = QWidget()
        self._info_widget.setObjectName("TransparentBox")
        info_col = QVBoxLayout(self._info_widget)
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(4)

        title_line = QHBoxLayout()
        title_line.setSpacing(10)
        self.server_title = QLabel("Servidor NAS")
        self.server_title.setObjectName("HeroTitle")
        self.status_badge = QLabel("● Offline")
        self.status_badge.setObjectName("BadgeOffline")
        self.priv_badge = QLabel("")
        self.priv_badge.setObjectName("CardHintLabel")
        self.priv_badge.hide()
        title_line.addWidget(self.server_title)
        title_line.addWidget(self.status_badge)
        title_line.addWidget(self.priv_badge)
        title_line.addStretch(1)

        self.subtitle_label = QLabel("—")
        self.subtitle_label.setObjectName("HeroSubtitle")
        self.subtitle_label.setWordWrap(True)

        info_col.addLayout(title_line)
        info_col.addWidget(self.subtitle_label)

        # Right (or bottom when compact): Contextual non-destructive quick actions
        self._btn_widget = QWidget()
        self._btn_widget.setObjectName("TransparentBox")
        btn_row = QHBoxLayout(self._btn_widget)
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(8)

        # Shown prominently ONLY when the NAS is offline
        self.wol_btn = QPushButton(i18n.tr("act.wol"))
        self.wol_btn.setObjectName("WolButton")
        self.wol_btn.setIcon(resources.icon(resources.ICON_BOLT, "#ffffff"))
        self.wol_btn.setToolTip("Envia pacote mágico Wake-on-LAN pela rede local para ligar a NAS")
        self.wol_btn.clicked.connect(self.wol_requested.emit)

        self.smb_btn = QPushButton(i18n.tr("act.smb_shares"))
        self.smb_btn.setObjectName("ActionButton")
        self.smb_btn.setIcon(resources.icon(resources.ICON_FOLDER))
        self.smb_btn.setToolTip("Abrir compartilhamentos SMB da NAS no gerenciador de arquivos")
        self.smb_btn.setEnabled(False)
        self.smb_btn.clicked.connect(self._on_smb_clicked)

        self.ssh_btn = QPushButton(i18n.tr("nav.terminal"))
        self.ssh_btn.setIcon(resources.icon(resources.ICON_TERMINAL))
        self.ssh_btn.setToolTip("Abrir sessão SSH interativa no terminal nativo")
        self.ssh_btn.setEnabled(False)
        self.ssh_btn.clicked.connect(self.terminal_requested.emit)

        btn_row.addWidget(self.wol_btn)
        btn_row.addWidget(self.smb_btn)
        btn_row.addWidget(self.ssh_btn)

        self._container_grid.addWidget(self._info_widget, 0, 0)
        self._container_grid.addWidget(self._btn_widget, 0, 1, Qt.AlignRight | Qt.AlignVCenter)
        self._container_grid.setColumnStretch(0, 1)
        self._rows_layout.addLayout(self._container_grid)

    def set_compact(self, compact: bool) -> None:
        """Stack action buttons below server info on narrow screens."""
        if compact == self._compact:
            return
        self._compact = compact
        self._container_grid.removeWidget(self._info_widget)
        self._container_grid.removeWidget(self._btn_widget)
        if compact:
            self._container_grid.addWidget(self._info_widget, 0, 0)
            self._container_grid.addWidget(self._btn_widget, 1, 0, Qt.AlignLeft)
        else:
            self._container_grid.addWidget(self._info_widget, 0, 0)
            self._container_grid.addWidget(self._btn_widget, 0, 1, Qt.AlignRight | Qt.AlignVCenter)

    def apply_config(self, config: AppConfig) -> None:
        self._host = config.host or "—"
        self._mac = config.mac_address or ""
        self._refresh_subtitle()

    def set_theme(self, theme: str) -> None:
        norm = resources.normalize_theme(theme)
        self._theme = norm
        ico_color = resources.icon_color_for_theme(norm)
        accent = resources.UMBREL_ACCENT_LIGHT if norm == resources.UMBRELLA_THEME else resources.ACCENT_COLOR
        self.wol_btn.setIcon(resources.theme_icon(resources.ICON_BOLT, norm, "#ffffff"))
        self.smb_btn.setIcon(resources.theme_icon(resources.ICON_FOLDER, norm, accent))
        self.ssh_btn.setIcon(resources.theme_icon(resources.ICON_TERMINAL, norm, ico_color))

    def _on_smb_clicked(self) -> None:
        if not self._smb_shares:
            self.smb_share_requested.emit("")
            return
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        root_act = menu.addAction(i18n.tr("act.open_smb_root"))
        root_act.triggered.connect(lambda _c=False: self.smb_share_requested.emit(""))
        menu.addSeparator()
        for share in self._smb_shares:
            act = menu.addAction(f"📁  {share}")
            act.triggered.connect(lambda _c=False, s=share: self.smb_share_requested.emit(s))
        menu.exec(self.smb_btn.mapToGlobal(self.smb_btn.rect().bottomLeft()))

    def apply_language(self) -> None:
        self.wol_btn.setText(i18n.tr("act.wol"))
        self.smb_btn.setText(i18n.tr("act.smb_shares"))
        self.ssh_btn.setText(i18n.tr("nav.terminal"))
        if self.priv_badge.isVisible():
            self.priv_badge.setText(i18n.tr("priv.limited"))
            self.priv_badge.setToolTip(i18n.tr("priv.limited_tip"))

    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        if connected:
            self.status_badge.setText("● Online")
            self.status_badge.setObjectName("BadgeOnline")
        else:
            self.status_badge.setText("● Offline")
            self.status_badge.setObjectName("BadgeOffline")
            self.priv_badge.hide()
        _repolish(self.status_badge)

        # Contextual visibility: show Wake-on-LAN hero button only when NAS is offline
        self.wol_btn.setVisible(not connected)
        self.smb_btn.setEnabled(connected)
        self.ssh_btn.setEnabled(connected)

    def update_data(self, system: Dict, network: Dict) -> None:
        hostname = safe_str(system.get("hostname"), default="Servidor NAS")
        self.server_title.setText(hostname)

        priv = str(system.get("privilege_mode", "") or "").lower()
        if priv == "limited":
            self.priv_badge.setText(i18n.tr("priv.limited"))
            self.priv_badge.setToolTip(i18n.tr("priv.limited_tip"))
            self.priv_badge.setStyleSheet(
                f"color: {resources.semantic_color('warning', self._theme)}; font-weight: 600;"
            )
            self.priv_badge.show()
        elif priv in ("root", "sudo"):
            self.priv_badge.hide()

        shares = system.get("smb_shares")
        if isinstance(shares, list) and shares:
            self._smb_shares = [str(s) for s in shares if str(s).strip()]

        platform = safe_str(system.get("platform_name"), default="")
        omv = safe_str(system.get("omv_full_name"), default="")
        deb_ver = safe_str(system.get("debian_version"), default="")
        os_name = safe_str(system.get("os_name"), default="Linux")
        if omv and omv != "—":
            self._os_summary = f"{omv} · Debian {deb_ver}" if (deb_ver and deb_ver != "—") else f"{omv} · {os_name}"
        elif platform and platform != "—" and platform != os_name:
            self._os_summary = f"{platform} · {os_name}"
        else:
            self._os_summary = os_name

        net_mac = safe_str(network.get("mac_address") or network.get("mac"), default="")
        if net_mac and net_mac != "—":
            self._mac = net_mac

        self._refresh_subtitle()

    def _refresh_subtitle(self) -> None:
        mac_part = f"MAC: {self._mac}" if self._mac else "MAC: não configurado (detecta ao conectar)"
        self.subtitle_label.setText(f"{self._host}  ·  {self._os_summary}  ·  {mac_part}")


class WebServicesCard(_Card):
    """Quick-access hub for NAS web applications (OMV, AdGuard Home, Jellyfin, qBittorrent, Portainer)."""

    open_url_requested = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Central de Serviços Web", "🚀", parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self._grid = QGridLayout()
        self._grid.setSpacing(10)
        self._rows_layout.addLayout(self._grid)
        self._buttons: List[QPushButton] = []
        self._service_entries: List[Tuple[str, str, Optional[str], QPushButton]] = []
        self._service_icon_specs: List[Tuple[QPushButton, str, str, str, str]] = []
        self._max_cols = 4
        self._theme: str = resources.DARK_THEME

    def set_columns(self, max_cols: int) -> None:
        """Reflow service shortcut buttons to fit the current window width."""
        clamped = max(1, int(max_cols))
        if clamped == self._max_cols:
            return
        self._max_cols = clamped
        self._reflow_buttons()

    def _reflow_buttons(self) -> None:
        for btn in self._buttons:
            self._grid.removeWidget(btn)
        cols = min(self._max_cols, max(1, len(self._buttons)))
        for idx, btn in enumerate(self._buttons):
            r = idx // cols
            c = idx % cols
            self._grid.addWidget(btn, r, c)
        for c in range(max(5, cols)):
            self._grid.setColumnStretch(c, 1 if c < cols else 0)

    def apply_config(self, config: AppConfig) -> None:
        for btn in self._buttons:
            self._grid.removeWidget(btn)
            btn.deleteLater()
        self._buttons.clear()
        self._service_entries.clear()
        self._service_icon_specs.clear()
        if hasattr(self, "_empty_hint") and self._empty_hint is not None:
            self._grid.removeWidget(self._empty_hint)
            self._empty_hint.deleteLater()
            self._empty_hint = None

        icon_styles = {
            "globe": (resources.ICON_GLOBE, resources.ACCENT_COLOR, "#2563eb", "#38bdf8"),
            "server": (resources.ICON_SYSTEM, resources.ACCENT_COLOR, "#2563eb", "#60a5fa"),
            "shield": (resources.ICON_SHIELD, resources.GREEN, "#059669", "#34d399"),
            "play": (resources.ICON_FILM, "#a78bfa", "#6d28d9", "#a855f7"),
            "download": (resources.ICON_TORRENT, "#38bdf8", "#0284c7", "#38bdf8"),
            "docker": (resources.ICON_DOCKER, resources.BLUE, "#4f46e5", "#7c7aff"),
            "folder": (resources.ICON_FOLDER, "#f59e0b", "#d97706", "#fbbf24"),
            "sliders": (resources.ICON_SLIDERS, "#10b981", "#047857", "#34d399"),
            "home": (resources.ICON_HOME, "#38bdf8", "#0369a1", "#38bdf8"),
        }

        web_items = config.effective_web_services()
        if not web_items:
            self._empty_hint = QLabel(i18n.tr("card.web_services.empty"))
            self._empty_hint.setObjectName("CardHintLabel")
            self._empty_hint.setWordWrap(True)
            self._grid.addWidget(self._empty_hint, 0, 0)
            return

        for item in web_items:
            label = item["name"]
            url = item["url"]
            svc_key = item.get("service") or None
            ico_name, color, g1, g2 = icon_styles.get(item.get("icon", "globe"), icon_styles["globe"])

            btn = QPushButton(f"  {label}\n  {url}")
            btn.setObjectName("ServiceLinkButton")
            btn.setToolTip(f"{label} ({url})")
            btn.clicked.connect(lambda _checked=False, target=url: self.open_url_requested.emit(target))
            self._buttons.append(btn)
            self._service_entries.append((label, url, svc_key, btn))
            self._service_icon_specs.append((btn, ico_name, color, g1, g2))

        self.set_theme(self._theme)
        self._reflow_buttons()

    def set_theme(self, theme: str) -> None:
        self._theme = resources.normalize_theme(theme)
        is_umbrella = self._theme == resources.UMBRELLA_THEME
        for btn, ico_name, color, g1, g2 in self._service_icon_specs:
            if is_umbrella:
                btn.setIcon(resources.umbrel_tile_icon(ico_name, g1, g2, size=32))
                btn.setIconSize(QSize(32, 32))
            else:
                btn.setIcon(resources.theme_icon(ico_name, self._theme, color))
                btn.setIconSize(QSize(18, 18))

    def update_service_states(self, services: Dict[str, bool]) -> None:
        """Show live ● Ativo / ● Inativo status right on each service button."""
        for label, url, svc_key, btn in self._service_entries:
            if svc_key is None or svc_key not in services:
                btn.setText(f"  {label}\n  {url}")
                continue
            badge = "🟢 Ativo" if services[svc_key] else "⚪ Inativo"
            btn.setText(f"  {label} ({badge})\n  {url}")

    def set_offline(self) -> None:
        """Clear live 'Ativo' badges when the NAS is offline."""
        for label, url, svc_key, btn in self._service_entries:
            if svc_key is None:
                btn.setText(f"  {label}\n  {url}")
            else:
                btn.setText(f"  {label} (🔴 Offline)\n  {url}")


class StatusCard(_Card):
    """Card 1: Sistema (hostname, kernel, uptime, status e load average)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Sistema", "⚙️", parent)
        self.os_value = self._value_label()
        self.hostname_value = self._value_label()
        self.kernel_value = self._value_label()
        self.uptime_value = self._value_label()
        self.load_value = self._value_label()
        self.board_value = self._value_label()
        self.last_update_value = self._value_label()

        self._add_row("Hostname:", self.hostname_value)
        self._add_row("Sistema:", self.os_value)
        self._add_row("Kernel:", self.kernel_value)
        self._add_row("Placa-Mãe:", self.board_value)
        self._add_row("Tempo ligado:", self.uptime_value)
        self._add_row("Load Average:", self.load_value)
        self._add_row("Última atualização:", self.last_update_value)

        hint = QLabel("Carga média dos últimos 1, 5, 15 min.")
        hint.setObjectName("CardHintLabel")
        hint.setAlignment(Qt.AlignRight)
        self._rows_layout.addWidget(hint)

    def set_connected(self, connected: bool) -> None:
        if not connected:
            self.uptime_value.setText("Offline")
            self.uptime_value.setStyleSheet("color: #ff5c5c; font-weight: 700; background: transparent;")
            self.load_value.setText("—")

    def update_data(self, system: Dict) -> None:
        self.hostname_value.setText(safe_str(system.get("hostname")))
        self.os_value.setText(safe_str(system.get("os_name")))
        self.kernel_value.setText(safe_str(system.get("kernel")))
        self.uptime_value.setText(safe_str(system.get("uptime_human")))
        self.uptime_value.setStyleSheet("")

        vendor = safe_str(system.get("motherboard_vendor") or system.get("manufacturer"), default="")
        board = safe_str(system.get("motherboard_model"), default="")
        if vendor != "—" and board != "—" and vendor and board:
            self.board_value.setText(f"{vendor} {board}")
        elif board and board != "—":
            self.board_value.setText(board)
        elif vendor and vendor != "—":
            self.board_value.setText(vendor)
        else:
            self.board_value.setText("—")

        load_1 = safe_str(system.get("load_1"))
        load_5 = safe_str(system.get("load_5"))
        load_15 = safe_str(system.get("load_15"))
        if load_1 != "—" and load_5 != "—" and load_15 != "—":
            self.load_value.setText(f"{load_1}  |  {load_5}  |  {load_15}")
        else:
            self.load_value.setText(safe_str(system.get("load_average")))

    def set_last_update(self, text: str) -> None:
        self.last_update_value.setText(safe_str(text))


class TemperatureGraph(QWidget):
    """Theme-aware line chart for CPU temperature history with dynamic scale and no overlap."""

    def __init__(self, max_points: int = 60, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history: Deque[float] = deque(maxlen=max_points)
        self._theme = "dark"
        self.setMinimumHeight(86)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_theme(self, theme: str) -> None:
        self._theme = "light" if theme == "light" else "dark"
        self.update()

    def add_value(self, value: float) -> None:
        self._history.append(value)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        if self._theme == "light":
            bg = QColor("#eef2f7")
            border = QColor("#d5dce6")
            grid_color = QColor("#dce2ec")
            muted = QColor("#64748b")
            line_color = QColor("#0071e3")
            fill_color = QColor(0, 113, 227, 34)
        elif self._theme == "umbrella":
            bg = QColor("#101325")
            border = QColor("#2a2f52")
            grid_color = QColor("#1e2340")
            muted = QColor("#8f95ba")
            line_color = QColor("#7b79ff")
            fill_color = QColor(83, 81, 243, 55)
        elif self._theme == "gray":
            bg = QColor("#2a2e36")
            border = QColor("#454b58")
            grid_color = QColor("#393e4a")
            muted = QColor("#a2a8b6")
            line_color = QColor("#4da3ff")
            fill_color = QColor(77, 163, 255, 42)
        else:
            bg = QColor("#14171d")
            border = QColor("#282e3a")
            grid_color = QColor("#222733")
            muted = QColor("#7b8494")
            line_color = QColor("#3ba0ff")
            fill_color = QColor(59, 160, 255, 38)

        outer = self.rect()
        painter.fillRect(outer, bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(outer.adjusted(0, 0, -1, -1), 6, 6)

        small_font = QFont(self.font())
        small_font.setPointSize(8)
        painter.setFont(small_font)

        if len(self._history) < 2:
            painter.setPen(muted)
            painter.drawText(outer.adjusted(8, 4, -8, -4), Qt.AlignCenter, "Coletando histórico térmico...")
            return

        lo_val = min(self._history)
        hi_val = max(self._history)
        min_temp = max(0.0, float(int((lo_val - 6.0) // 5) * 5))
        max_temp = float(int(((hi_val + 6.0) + 4) // 5) * 5)
        if max_temp - min_temp < 15.0:
            max_temp = min_temp + 15.0
        span = max(max_temp - min_temp, 1.0)

        # Reserved header strip (top 18px) so text NEVER overlaps the curve
        header_rect = outer.adjusted(8, 3, -8, -(outer.height() - 19))
        painter.setPen(muted)
        painter.drawText(header_rect, Qt.AlignLeft | Qt.AlignVCenter, "Histórico térmico")
        painter.drawText(
            header_rect,
            Qt.AlignRight | Qt.AlignVCenter,
            f"Mín {lo_val:.0f}°  ·  Máx {hi_val:.0f}°",
        )

        # Plot area with left axis padding
        plot = outer.adjusted(36, 22, -10, -8)
        if plot.width() <= 4 or plot.height() <= 4:
            return

        # Horizontal reference gridlines (top, mid, bottom)
        grid_pen = QPen(grid_color, 1, Qt.DashLine)
        for frac, temp_lbl in ((0.0, max_temp), (0.5, (min_temp + max_temp) / 2.0), (1.0, min_temp)):
            y = plot.top() + frac * plot.height()
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(muted)
            painter.drawText(
                4,
                int(y - 6),
                28,
                12,
                Qt.AlignRight | Qt.AlignVCenter,
                f"{temp_lbl:.0f}°",
            )

        step_x = plot.width() / max(len(self._history) - 1, 1)
        points: List[QPointF] = []
        for i, temp in enumerate(self._history):
            x = plot.left() + i * step_x
            y = plot.bottom() - ((temp - min_temp) / span) * plot.height()
            points.append(QPointF(x, y))

        # Translucent area fill below curve
        area = QPainterPath()
        area.moveTo(points[0].x(), plot.bottom())
        for pt in points:
            area.lineTo(pt)
        area.lineTo(points[-1].x(), plot.bottom())
        area.closeSubpath()
        painter.fillPath(area, QBrush(fill_color))

        # Smooth polyline
        curve_path = QPainterPath()
        curve_path.moveTo(points[0])
        for pt in points[1:]:
            curve_path.lineTo(pt)
        pen = QPen(line_color, 2)
        painter.setPen(pen)
        painter.drawPath(curve_path)

        # Highlight dot on latest reading
        last_temp = self._history[-1]
        dot_color = QColor("#1fa964" if last_temp < 60 else ("#f0a020" if last_temp < 75 else "#e0393e"))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(dot_color))
        painter.drawEllipse(points[-1], 3.5, 3.5)


class CPUCard(_Card):
    """Card 2: CPU (uso, temperatura, frequência, núcleos, threads e modelo)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("CPU", "💻", parent)
        self.usage_bar = _pct_bar(0)
        self.temp_value = self._value_label()
        self.freq_value = self._value_label()
        self.cores_value = self._value_label()
        self.threads_value = self._value_label()
        self.model_value = self._value_label()

        self._add_row("Uso:", self.usage_bar)
        self._add_row("Temperatura:", self.temp_value)
        self._add_row("Frequência:", self.freq_value)
        self._add_row("Núcleos:", self.cores_value)
        self._add_row("Threads:", self.threads_value)
        self._add_row("Modelo:", self.model_value)

    def set_theme(self, theme: str) -> None:
        pass

    def set_offline(self) -> None:
        """Reset live CPU usage, temperature, and frequency while preserving static CPU model/cores."""
        self.usage_bar.setValue(0)
        self.usage_bar.setFormat("Offline")
        _apply_bar_severity(self.usage_bar, 0.0)
        self.temp_value.setText("—")
        self.temp_value.setStyleSheet("")
        self.freq_value.setText("—")

    def update_data(self, cpu: Dict) -> None:
        usage = float(cpu.get("usage_percent", 0.0) or 0.0)
        self.usage_bar.setValue(int(usage))
        self.usage_bar.setFormat(f"{usage:.1f}%")
        _apply_bar_severity(self.usage_bar, usage)

        temp = float(cpu.get("temperature_c", 0.0) or 0.0)
        if temp > 0:
            self.temp_value.setText(f"{temp:.1f} °C")
            color = "#3ddc84" if temp < 60 else ("#f5a623" if temp < 75 else "#ff5c5c")
            self.temp_value.setStyleSheet(f"font-weight: 700; color: {color}; background: transparent;")
        else:
            self.temp_value.setText("—")
            self.temp_value.setStyleSheet("")

        freq = cpu.get("frequency_mhz") or cpu.get("freq")
        self.freq_value.setText(f"{freq} MHz" if freq else "—")

        cores = cpu.get("cores") or cpu.get("cores_physical")
        threads = cpu.get("threads") or cpu.get("cores_logical") or cores
        self.cores_value.setText(safe_str(cores))
        self.threads_value.setText(safe_str(threads))
        self.model_value.setText(safe_str(cpu.get("model")))


class RAMCard(_Card):
    """Card 3: Memória (RAM total, utilizada, livre, cache, buffers, swap)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Memória", "🧠", parent)
        self.usage_bar = _pct_bar(0)
        self.total_value = self._value_label()
        self.used_value = self._value_label()
        self.free_value = self._value_label()
        self.cache_value = self._value_label()
        self.buffers_value = self._value_label()
        self.swap_total_value = self._value_label()
        self.swap_used_value = self._value_label()

        self._add_row("Uso RAM:", self.usage_bar)
        self._add_row("RAM Total:", self.total_value)
        self._add_row("RAM Utilizada:", self.used_value)
        self._add_row("RAM Livre:", self.free_value)
        self._add_row("Cache:", self.cache_value)
        self._add_row("Buffers:", self.buffers_value)
        self._add_row("Swap Total:", self.swap_total_value)
        self._add_row("Swap Utilizada:", self.swap_used_value)

    def set_offline(self) -> None:
        """Clear volatile memory usage metrics while keeping installed RAM/Swap totals."""
        self.usage_bar.setValue(0)
        self.usage_bar.setFormat("Offline")
        _apply_bar_severity(self.usage_bar, 0.0)
        self.used_value.setText("—")
        self.free_value.setText("—")
        self.cache_value.setText("—")
        self.buffers_value.setText("—")
        self.swap_used_value.setText("—")

    def update_data(self, ram: Dict) -> None:
        percent = float(ram.get("percent", 0.0) or 0.0)
        self.usage_bar.setValue(int(percent))
        self.usage_bar.setFormat(f"{percent:.1f}%")
        _apply_bar_severity(self.usage_bar, percent)

        self.total_value.setText(human_bytes(ram.get("total_bytes")))
        self.used_value.setText(human_bytes(ram.get("used_bytes")))
        self.free_value.setText(human_bytes(ram.get("free_bytes")))
        self.cache_value.setText(human_bytes(ram.get("cached_bytes")))
        self.buffers_value.setText(human_bytes(ram.get("buffers_bytes")))
        self.swap_total_value.setText(human_bytes(ram.get("swap_total_bytes")))
        self.swap_used_value.setText(human_bytes(ram.get("swap_used_bytes")))


class NetworkCard(_Card):
    """Card exclusivo de Rede (download MB/s, upload MB/s, IP, MAC, link e interface)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Rede", "🌐", parent)
        self.download_value = self._value_label()
        self.download_value.setStyleSheet("font-weight: 700; color: #3ddc84; font-size: 13px; background: transparent;")
        self.upload_value = self._value_label()
        self.upload_value.setStyleSheet("font-weight: 700; color: #3ba0ff; font-size: 13px; background: transparent;")

        self.ip_value = self._value_label()
        self.mac_value = self._value_label()
        self.speed_value = self._value_label()
        self.interface_value = self._value_label()
        self.session_total_value = self._value_label()

        self._add_row("⬇ Download:", self.download_value)
        self._add_row("⬆ Upload:", self.upload_value)
        self._add_row("Total (sessão):", self.session_total_value)
        self._add_row("Endereço IP:", self.ip_value)
        self._add_row("MAC Address:", self.mac_value)
        self._add_row("Velocidade Link:", self.speed_value)
        self._add_row("Interface:", self.interface_value)

    def set_offline(self) -> None:
        """Zero live throughput and link speed while keeping IP/MAC/interface visible for WoL."""
        self.download_value.setText("0 B/s")
        self.download_value.setStyleSheet("font-weight: 600; color: #7b8494; font-size: 13px; background: transparent;")
        self.upload_value.setText("0 B/s")
        self.upload_value.setStyleSheet("font-weight: 600; color: #7b8494; font-size: 13px; background: transparent;")
        self.session_total_value.setText("—")
        self.speed_value.setText("Offline")
        self.speed_value.setStyleSheet("color: #ff5c5c; font-weight: 600; background: transparent;")

    def update_data(self, network: Dict) -> None:
        down_text = network.get("download_human")
        if not down_text:
            down_bps = network.get("download_bps")
            if down_bps is None:
                down_mbs = float(network.get("download_mbs", network.get("download_mbps", 0.0)) or 0.0)
                down_bps = down_mbs * 1024.0 * 1024.0
            down_text = f"{human_bytes(down_bps)}/s"

        up_text = network.get("upload_human")
        if not up_text:
            up_bps = network.get("upload_bps")
            if up_bps is None:
                up_mbs = float(network.get("upload_mbs", network.get("upload_mbps", 0.0)) or 0.0)
                up_bps = up_mbs * 1024.0 * 1024.0
            up_text = f"{human_bytes(up_bps)}/s"

        self.download_value.setText(str(down_text))
        self.download_value.setStyleSheet("font-weight: 700; color: #3ddc84; font-size: 13px; background: transparent;")
        self.upload_value.setText(str(up_text))
        self.upload_value.setStyleSheet("font-weight: 700; color: #3ba0ff; font-size: 13px; background: transparent;")

        rx_txt = network.get("rx_human") or human_bytes(network.get("rx_bytes"))
        tx_txt = network.get("tx_human") or human_bytes(network.get("tx_bytes"))
        if rx_txt != "—" or tx_txt != "—":
            self.session_total_value.setText(f"⬇ {rx_txt}  |  ⬆ {tx_txt}")
        else:
            self.session_total_value.setText("—")

        self.ip_value.setText(safe_str(network.get("ip")))
        self.mac_value.setText(safe_str(network.get("mac_address") or network.get("mac")))
        speed = network.get("speed_mbps", 0) or 0
        self.speed_value.setText(f"{speed} Mbps" if speed > 0 else "—")
        self.speed_value.setStyleSheet("")
        self.interface_value.setText(safe_str(network.get("interface")))

    def set_last_update(self, text: str) -> None:
        pass


class DisksCard(_Card):
    """Card Discos: exibição de TODOS os HDs/SSDs com diagnóstico SMART e detalhes."""

    disk_details_requested = Signal(dict)

    COLUMNS = [
        "Saúde",
        "Disco",
        "Uso / Capacidade",
        "Temp.",
        "Vida Estimada",
        "Ações",
    ]

    _STATUS_ICON = {"green": "🟢", "yellow": "🟠", "red": "🔴"}

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Discos && SMART", "💾", parent)
        self._disks_cache: List[Dict] = []
        self._online: bool = False
        self._theme: str = resources.DARK_THEME

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(64)
        for col in range(len(self.COLUMNS)):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)  # Disco (device + model + type)
        header.setSectionResizeMode(2, QHeaderView.Stretch)  # Uso / Capacidade
        header.setSectionResizeMode(5, QHeaderView.Fixed)    # Ações
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.table.setMinimumHeight(160)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)
        self._apply_action_column_width()
        self._rows_layout.addWidget(self.table)

    def set_theme(self, theme: str) -> None:
        self._theme = resources.normalize_theme(theme)
        if self._disks_cache and self._online:
            self.update_data(self._disks_cache)

    def _apply_action_column_width(self) -> int:
        """Compute DPI-safe width for the 'Detalhes' action button column."""
        fm = self.table.fontMetrics()
        btn_min_w = max(96, fm.horizontalAdvance(i18n.tr("act.details")) + 36)
        col_w = max(btn_min_w + 18, fm.horizontalAdvance("Ações") + 32)
        self.table.setColumnWidth(5, col_w)
        return btn_min_w

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        if not self._online:
            return
        if 0 <= row < len(self._disks_cache):
            self.disk_details_requested.emit(self._disks_cache[row])

    def set_offline(self) -> None:
        """Mark live disk telemetry (status, temp, lifespan) as offline and disable SSH actions."""
        self._online = False
        muted = QColor(resources.semantic_color("muted", self._theme))
        for row in range(self.table.rowCount()):
            if not self._disks_cache:
                break
            st_item = self.table.item(row, 0)
            if st_item is not None:
                st_item.setText("⚪ Offline")
                st_item.setForeground(muted)
            temp_item = self.table.item(row, 3)
            if temp_item is not None:
                temp_item.setText("—")
                temp_item.setForeground(muted)
            life_item = self.table.item(row, 4)
            if life_item is not None:
                life_item.setText("—")
                life_item.setForeground(muted)
            cell = self.table.cellWidget(row, 5)
            if cell is not None:
                for btn in cell.findChildren(QPushButton):
                    btn.setEnabled(False)
                    btn.setToolTip("Indisponível enquanto a NAS estiver offline.")

    def update_data(self, disks: List[Dict]) -> None:
        self._online = True
        self._disks_cache = list(disks or [])
        self.table.clearSpans()
        if not disks:
            self.table.clearContents()
            self.table.setRowCount(1)
            item = QTableWidgetItem("Nenhum disco detectado")
            item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(0, 0, item)
            self.table.setSpan(0, 0, 1, len(self.COLUMNS))
            return

        self.table.clearContents()
        self.table.setRowCount(len(disks))
        c_ok = resources.semantic_color("ok", self._theme)
        c_warn = resources.semantic_color("warning", self._theme)
        c_err = resources.semantic_color("danger", self._theme)
        c_info = resources.semantic_color("info", self._theme)
        c_muted = resources.semantic_color("muted", self._theme)
        status_palette = {"green": c_ok, "yellow": c_warn, "red": c_err}

        for row, disk in enumerate(disks):
            size = disk.get("size_bytes", 0) or 0
            used = disk.get("used_bytes", 0) or 0

            if size > 0 and used > 0:
                percent = (used / size) * 100
                usage_str = f"{human_bytes(used)} / {human_bytes(size)} ({percent:.1f}%)"
            elif size > 0:
                usage_str = f"{human_bytes(size)} ({safe_str(disk.get('mount_status'), default='—')})"
            else:
                usage_str = "—"

            temp = disk.get("temperature_c", 0) or 0
            temp_text = f"{temp} °C" if temp > 0 else "—"

            life_info = (
                {
                    "age_human": disk.get("age_human", "—"),
                    "remaining_short": disk.get("estimated_life_short", "—"),
                    "remaining_human": disk.get("estimated_life_human", "—"),
                    "life_level": disk.get("estimated_life_level", "muted"),
                }
                if "estimated_life_short" in disk
                else commands.estimate_disk_lifespan(disk, disk_type=safe_str(disk.get("type"), default="HDD"))
            )
            life_text = safe_str(life_info.get("remaining_short"), default="—")
            life_color = {
                "green": c_ok,
                "yellow": c_warn,
                "red": c_err,
                "muted": c_muted,
            }.get(str(life_info.get("life_level", "muted")), c_muted)

            status_level = disk.get("status_level", "green")
            status_label = safe_str(
                disk.get("status_smart"),
                default=self._STATUS_ICON.get(status_level, "🟢"),
            )
            status_reason = safe_str(disk.get("status_reason"), default="")
            device_str = safe_str(disk.get("device"))
            model_str = safe_str(disk.get("model"))
            disk_type = safe_str(disk.get("type"), default="HDD")
            disk_col_text = f"{device_str} · {model_str} [{disk_type}]"

            tooltip_lines = [
                f"{device_str} — {model_str} ({disk_type})",
                f"Status: {status_label} · SMART: {safe_str(disk.get('health'))}",
                f"Tempo de uso: {safe_str(life_info.get('age_human'))} ({disk.get('power_on_hours', 0)} h)",
                f"Vida útil estimada: {safe_str(life_info.get('remaining_human'))}",
            ]
            if status_reason != "—":
                tooltip_lines.append(f"Motivo: {status_reason}")
            tooltip_lines.append(
                f"Realocados: {disk.get('reallocated_sectors', 0)} · "
                f"Pendentes: {disk.get('pending_sectors', 0)} · "
                f"Erros ATA: {disk.get('ata_error_count', 0)} · "
                f"CRC: {disk.get('udma_crc_errors', 0)} · "
                f"I/O Kernel: {disk.get('kernel_io_errors', 0)}"
            )
            silent_bits = []
            if disk.get("reported_uncorrect", 0):
                silent_bits.append(f"Rep.Uncorr={disk['reported_uncorrect']}")
            if disk.get("command_timeout", 0):
                silent_bits.append(f"Timeout={disk['command_timeout']}")
            if disk.get("spin_retry_count", 0):
                silent_bits.append(f"SpinRetry={disk['spin_retry_count']}")
            if disk.get("end_to_end_error", 0):
                silent_bits.append(f"End2End={disk['end_to_end_error']}")
            if disk.get("multi_zone_errors", 0):
                silent_bits.append(f"MultiZone={disk['multi_zone_errors']}")
            if silent_bits:
                tooltip_lines.append("Erros silenciosos SMART: " + " · ".join(silent_bits))
            tooltip_lines.append(f"Vida SSD: {safe_str(disk.get('ssd_life_remaining'))}")
            tooltip_lines.append("Clique em 'Detalhes' (ou duplo clique) para ver o SMART completo.")
            row_tooltip = "\n".join(tooltip_lines)

            temp_color = c_err if temp >= 50 else (c_warn if temp >= 45 else (c_ok if temp > 0 else None))
            values: List[Tuple[str, Optional[str]]] = [
                (status_label, status_palette.get(status_level, c_info)),
                (disk_col_text, None),
                (usage_str, None),
                (temp_text, temp_color),
                (life_text, life_color),
            ]

            for col, (text, color_hex) in enumerate(values):
                item = QTableWidgetItem(str(text))
                item.setTextAlignment(Qt.AlignVCenter | Qt.AlignLeft if col == 1 else Qt.AlignCenter)
                item.setToolTip(row_tooltip)
                if color_hex:
                    item.setForeground(QColor(color_hex))
                self.table.setItem(row, col, item)

            # Action cell: Detalhes / Verificar SMART (DPI-aware sizing)
            btn_min_w = self._apply_action_column_width()
            action_cell = QWidget()
            action_cell.setObjectName("TransparentBox")
            action_layout = QHBoxLayout(action_cell)
            action_layout.setContentsMargins(6, 3, 6, 3)
            action_layout.setAlignment(Qt.AlignCenter)
            details_btn = QPushButton(i18n.tr("act.details"))
            details_btn.setObjectName("SmallActionBtn")
            details_btn.setMinimumWidth(btn_min_w)
            details_btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
            details_btn.setToolTip(
                f"Abrir diagnóstico SMART, manutenção e configuração de {device_str}"
            )
            disk_copy = dict(disk)
            details_btn.clicked.connect(
                lambda _c=False, d_obj=disk_copy: self.disk_details_requested.emit(d_obj)
            )
            action_layout.addWidget(details_btn)
            self.table.setCellWidget(row, 5, action_cell)
            row_h = max(40, details_btn.sizeHint().height() + 12)
            self.table.setRowHeight(row, row_h)

        self.table.resizeColumnToContents(0)
        self.table.setColumnWidth(0, self.table.columnWidth(0) + 16)


class DockerCard(_Card):
    """Card Docker: lista containers e permite Iniciar / Parar / Reiniciar / Ver Logs via SSH."""

    container_action_requested = Signal(str, str)  # (container_id, action)
    container_logs_requested = Signal(str, str)    # (container_id, display_name)

    COLUMNS = ["Container", "Estado", "Imagem", "CPU", "RAM", "Ações"]

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Docker Containers", "🐳", parent)

        self.summary_label = QLabel("Aguardando dados do Docker...")
        self.summary_label.setObjectName("CardHintLabel")
        self._rows_layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(150)
        self._rows_layout.addWidget(self.table)

    def set_offline(self) -> None:
        """Clear live container states and disable actions while the NAS is offline."""
        if not self.isVisible():
            return
        self.summary_label.setText("NAS offline — containers inacessíveis")
        muted = QColor("#7b8494")
        for row in range(self.table.rowCount()):
            st_item = self.table.item(row, 1)
            if st_item is not None:
                st_item.setText("● Offline")
                st_item.setForeground(muted)
            for col in (3, 4):
                it = self.table.item(row, col)
                if it is not None:
                    it.setText("—")
            cell = self.table.cellWidget(row, 5)
            if cell is not None:
                for btn in cell.findChildren(QPushButton):
                    btn.setEnabled(False)

    def update_data(self, docker: Dict) -> None:
        if not docker or not docker.get("installed", False):
            self.summary_label.setText("Docker não instalado nesta NAS.")
            self.table.clearContents()
            self.table.setRowCount(0)
            return

        self.setVisible(True)

        running = docker.get("running_containers", 0)
        stopped = docker.get("stopped_containers", 0)
        total = docker.get("total_containers", 0)
        self.summary_label.setText(f"{running} em execução  ·  {stopped} parados  ·  {total} no total")

        containers = docker.get("containers", [])
        self.table.clearContents()
        self.table.setRowCount(len(containers))

        for row, container in enumerate(containers):
            cid = str(container.get("id", ""))
            name = safe_str(container.get("name"))
            status = safe_str(container.get("status"))
            image = safe_str(container.get("image"))
            cpu = safe_str(container.get("cpu"))
            ram = safe_str(container.get("ram"))
            is_running = bool(container.get("running", False))

            items = [
                (name, None),
                (f"● {status}", "#1fa964" if is_running else "#e0393e"),
                (image, None),
                (cpu, None),
                (ram, None),
            ]
            for col, (text, color_hex) in enumerate(items):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                if color_hex:
                    item.setForeground(QColor(color_hex))
                self.table.setItem(row, col, item)

            # Action buttons cell
            action_cell = QWidget()
            action_cell.setObjectName("TransparentBox")
            action_layout = QHBoxLayout(action_cell)
            action_layout.setContentsMargins(4, 2, 4, 2)
            action_layout.setSpacing(4)

            if is_running:
                stop_btn = QPushButton("Parar")
                stop_btn.setObjectName("SmallActionBtn")
                stop_btn.clicked.connect(
                    lambda _c=False, c_id=cid: self.container_action_requested.emit(c_id, "stop")
                )
                restart_btn = QPushButton("Reiniciar")
                restart_btn.setObjectName("SmallActionBtn")
                restart_btn.clicked.connect(
                    lambda _c=False, c_id=cid: self.container_action_requested.emit(c_id, "restart")
                )
                action_layout.addWidget(stop_btn)
                action_layout.addWidget(restart_btn)
            else:
                start_btn = QPushButton("Iniciar")
                start_btn.setObjectName("SmallActionBtn")
                start_btn.clicked.connect(
                    lambda _c=False, c_id=cid: self.container_action_requested.emit(c_id, "start")
                )
                action_layout.addWidget(start_btn)

            logs_btn = QPushButton("Logs")
            logs_btn.setObjectName("SmallActionBtn")
            logs_btn.clicked.connect(
                lambda _c=False, c_id=cid, c_nm=name: self.container_logs_requested.emit(c_id, c_nm)
            )
            action_layout.addWidget(logs_btn)

            self.table.setCellWidget(row, 5, action_cell)
            self.table.setRowHeight(row, 38)


class FilesystemCard(_Card):
    """Card Filesystem: informações de montagem, capacidade e utilização."""

    COLUMNS = ["Filesystem", "Tipo", "Capacidade", "Usado", "Livre", "Uso"]

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Filesystem", "📂", parent)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(140)
        self._rows_layout.addWidget(self.table)

    def update_data(self, filesystems: List[Dict]) -> None:
        self.table.clearSpans()
        if not filesystems:
            self.table.clearContents()
            self.table.setRowCount(1)
            item = QTableWidgetItem("Nenhum sistema de arquivos detectado")
            item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(0, 0, item)
            self.table.setSpan(0, 0, 1, self.table.columnCount())
            return

        self.table.clearContents()
        self.table.setRowCount(len(filesystems))

        for row, fs in enumerate(filesystems):
            fs_name = safe_str(fs.get("mount") or fs.get("filesystem"))
            fs_type = safe_str(fs.get("type"))
            size = fs.get("size_bytes", 0) or 0
            used = fs.get("used_bytes", 0) or 0
            free = fs.get("free_bytes", 0) or 0
            pct = float(fs.get("percent", 0.0) or 0.0)

            items = [
                fs_name,
                fs_type,
                human_bytes(size),
                human_bytes(used),
                human_bytes(free),
                f"{pct:.1f}%",
            ]

            for col, text in enumerate(items):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)

                if col == 5:
                    if pct >= 90:
                        item.setForeground(QColor("#e0393e"))
                    elif pct >= 70:
                        item.setForeground(QColor("#f0a020"))
                    else:
                        item.setForeground(QColor("#1fa964"))

                self.table.setItem(row, col, item)


class RAIDCard(_Card):
    """Card RAID: exibição das propriedades do arranjo RAID ou indicação de ausência."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("RAID", "🛡️", parent)
        self.status_value = self._value_label()
        self.type_value = self._value_label()
        self.disks_count_value = self._value_label()
        self.health_value = self._value_label()
        self.sync_value = self._value_label()

        self._add_row("Estado:", self.status_value)
        self._add_row("Tipo:", self.type_value)
        self._add_row("Quantidade de discos:", self.disks_count_value)
        self._add_row("Saúde:", self.health_value)
        self._add_row("Sincronização:", self.sync_value)

    def update_data(self, raid: Dict) -> None:
        if not raid or not raid.get("configured", False):
            self.status_value.setText("Sem RAID configurado")
            self.status_value.setStyleSheet("color: #7b8494; font-style: italic; background: transparent;")
            self.type_value.setText("—")
            self.disks_count_value.setText("—")
            self.health_value.setText("—")
            self.sync_value.setText("—")
            return

        self.status_value.setText(safe_str(raid.get("status")))
        self.status_value.setStyleSheet("font-weight: 700; color: #1fa964; background: transparent;")
        self.type_value.setText(safe_str(raid.get("level") or raid.get("type")))
        self.disks_count_value.setText(safe_str(raid.get("devices_count") or raid.get("disks")))
        self.health_value.setText(safe_str(raid.get("health")))

        sync = raid.get("sync_percent")
        if sync is not None:
            self.sync_value.setText(f"{sync:.1f}%")
        else:
            self.sync_value.setText("100% (Sincronizado)")


class TorrentCard(_Card):
    """Card Torrent: serviço, status, downloads/uploads ativos e velocidade."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Torrent", "📥", parent)
        self.service_value = self._value_label()
        self.status_value = self._value_label()
        self.active_down_value = self._value_label()
        self.active_up_value = self._value_label()
        self.speed_value = self._value_label()
        self.session_total_value = self._value_label()

        self._add_row("Serviço:", self.service_value)
        self._add_row("Status:", self.status_value)
        self._add_row("Downloads ativos:", self.active_down_value)
        self._add_row("Uploads ativos:", self.active_up_value)
        self._add_row("Velocidade:", self.speed_value)
        self._add_row("Total (sessão):", self.session_total_value)

    def set_offline(self) -> None:
        """Reset live torrent activity when the NAS is offline."""
        self.status_value.setText("Offline")
        self.status_value.setStyleSheet("color: #7b8494; font-weight: 700; background: transparent;")
        self.active_down_value.setText("0")
        self.active_up_value.setText("0")
        self.speed_value.setText("—")
        self.session_total_value.setText("—")

    def update_data(self, torrent: Dict) -> None:
        if not torrent:
            self.service_value.setText("—")
            self.status_value.setText("Inativo")
            self.status_value.setStyleSheet("color: #e0393e; font-weight: 700; background: transparent;")
            self.active_down_value.setText("0")
            self.active_up_value.setText("0")
            self.speed_value.setText("0 B/s")
            self.session_total_value.setText("—")
            return

        self.service_value.setText(safe_str(torrent.get("service"), default="Torrent"))
        status = torrent.get("status", "Inativo")
        self.status_value.setText(safe_str(status))

        if str(status).lower() in ("ativo", "running", "online", "ok"):
            self.status_value.setStyleSheet("color: #1fa964; font-weight: 700; background: transparent;")
        else:
            self.status_value.setStyleSheet("color: #e0393e; font-weight: 700; background: transparent;")

        self.active_down_value.setText(safe_str(torrent.get("active_downloads"), default="0"))
        self.active_up_value.setText(safe_str(torrent.get("active_uploads"), default="0"))

        down_speed = torrent.get("download_speed_human") or "0 B/s"
        up_speed = torrent.get("upload_speed_human") or "0 B/s"
        self.speed_value.setText(f"⬇ {down_speed}  |  ⬆ {up_speed}")

        sess_down = torrent.get("session_download_human")
        sess_up = torrent.get("session_upload_human")
        if sess_down and sess_up and (sess_down != "—" or sess_up != "—"):
            self.session_total_value.setText(f"⬇ {sess_down}  |  ⬆ {sess_up}")
        else:
            self.session_total_value.setText("—")


class ServicesCard(_Card):
    """Card Serviços: status real e controle (Iniciar/Parar/Reiniciar/Logs) de serviços systemd."""

    service_action_requested = Signal(str, str)  # (service_name, action)
    service_logs_requested = Signal(str)         # (service_name)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Serviços Systemd", "🧩", parent)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Serviço", "Status", "Ações"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        fm = self.table.fontMetrics()
        min_actions_w = max(256, fm.horizontalAdvance("Reiniciar  Parar  Logs") + 84)
        self.table.setColumnWidth(2, min_actions_w)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(180)
        self._rows_layout.addWidget(self.table)

    def set_offline(self) -> None:
        """Mark all listed systemd services as offline and disable action buttons."""
        muted = QColor("#7b8494")
        for row in range(self.table.rowCount()):
            st_item = self.table.item(row, 1)
            if st_item is not None:
                st_item.setText("● Offline")
                st_item.setForeground(muted)
            cell = self.table.cellWidget(row, 2)
            if cell is not None:
                for btn in cell.findChildren(QPushButton):
                    btn.setEnabled(False)

    def update_data(self, services: Dict[str, bool]) -> None:
        ordered = sorted(services.items(), key=lambda kv: (not kv[1], kv[0].lower()))
        self.table.clearContents()
        self.table.setRowCount(len(ordered))

        for row, (name, is_active) in enumerate(ordered):
            name_item = QTableWidgetItem(name)
            name_item.setTextAlignment(Qt.AlignVCenter | Qt.AlignLeft)

            status_item = QTableWidgetItem("● Ativo" if is_active else "● Inativo")
            status_item.setTextAlignment(Qt.AlignCenter)
            status_item.setForeground(QColor("#1fa964" if is_active else "#e0393e"))

            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, status_item)

            action_cell = QWidget()
            action_cell.setObjectName("TransparentBox")
            act_lay = QHBoxLayout(action_cell)
            act_lay.setContentsMargins(6, 2, 6, 2)
            act_lay.setSpacing(4)

            if is_active:
                restart_btn = QPushButton("Reiniciar")
                restart_btn.setObjectName("SmallActionBtn")
                restart_btn.setMinimumWidth(82)
                restart_btn.clicked.connect(
                    lambda _c=False, s=name: self.service_action_requested.emit(s, "restart")
                )
                stop_btn = QPushButton("Parar")
                stop_btn.setObjectName("SmallActionBtn")
                stop_btn.setMinimumWidth(62)
                stop_btn.clicked.connect(
                    lambda _c=False, s=name: self.service_action_requested.emit(s, "stop")
                )
                act_lay.addWidget(restart_btn)
                act_lay.addWidget(stop_btn)
            else:
                start_btn = QPushButton("Iniciar")
                start_btn.setObjectName("SmallActionBtn")
                start_btn.setMinimumWidth(72)
                start_btn.clicked.connect(
                    lambda _c=False, s=name: self.service_action_requested.emit(s, "start")
                )
                act_lay.addWidget(start_btn)

            logs_btn = QPushButton("Logs")
            logs_btn.setObjectName("SmallActionBtn")
            logs_btn.setMinimumWidth(58)
            logs_btn.clicked.connect(
                lambda _c=False, s=name: self.service_logs_requested.emit(s)
            )
            act_lay.addWidget(logs_btn)

            self.table.setCellWidget(row, 2, action_cell)
            self.table.setRowHeight(row, 40)


class PowerCard(_Card):
    """Card Energia: exibe potência real (se o hardware tiver medidor) ou consumo aproximado."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Energia", "⚡", parent)
        self._cost_kwh: float = 0.85
        self._currency: str = "R$"
        self._offset_watts: float = 0.0
        self._last_power: Dict = {}
        self._offline: bool = True

        self.watts_value = self._value_label()
        self.watts_value.setStyleSheet(
            "font-weight: 700; color: #3ddc84; font-size: 14px; background: transparent;"
        )
        self.source_value = self._value_label()
        self.breakdown_value = self._value_label()
        self.daily_value = self._value_label()
        self.monthly_value = self._value_label()
        self.cost_value = self._value_label()

        self._add_row("Potência Atual:", self.watts_value)
        self._add_row("Origem:", self.source_value)
        self._add_row("Detalhamento:", self.breakdown_value)
        self._add_row("Consumo Diário:", self.daily_value)
        self._add_row("Consumo Mensal:", self.monthly_value)
        self._add_row("Custo Estimado:", self.cost_value)

        self.hint_label = QLabel("Aguardando leitura de energia...")
        self.hint_label.setObjectName("CardHintLabel")
        self.hint_label.setWordWrap(True)
        self.hint_label.setAlignment(Qt.AlignRight)
        self._rows_layout.addWidget(self.hint_label)

    def apply_config(self, config: AppConfig) -> None:
        try:
            self._cost_kwh = max(0.0, float(getattr(config, "energy_cost_kwh", 0.85)))
        except (ValueError, TypeError):
            self._cost_kwh = 0.85
        cur = str(getattr(config, "energy_currency", "R$") or "R$").strip()
        self._currency = cur[:6] or "R$"
        try:
            self._offset_watts = float(getattr(config, "power_offset_watts", 0.0))
        except (ValueError, TypeError):
            self._offset_watts = 0.0
        if self._last_power and not self._offline:
            self.update_data(self._last_power)

    def set_offline(self) -> None:
        """Show zero active draw and clear projections while the NAS is offline."""
        self._offline = True
        self.watts_value.setText("0.0 W")
        self.watts_value.setStyleSheet(
            "font-weight: 700; color: #7b8494; font-size: 14px; background: transparent;"
        )
        self.source_value.setText("⚪ NAS Offline")
        self.source_value.setStyleSheet("font-weight: 600; color: #7b8494; background: transparent;")
        self.breakdown_value.setText("Desligado / Standby WoL")
        self.daily_value.setText("—")
        self.monthly_value.setText("—")
        self.cost_value.setText("—")
        self.hint_label.setText("NAS offline — aguardando conexão para medir/estimar consumo.")

    def update_data(self, power: Dict) -> None:
        if not power:
            return
        self._offline = False
        self._last_power = dict(power)

        mode = str(power.get("mode", "estimated"))
        raw_total = float(power.get("total_watts", 0.0) or 0.0)
        total_w = max(1.0, round(raw_total + self._offset_watts, 1))
        cpu_w = float(power.get("cpu_watts", 0.0) or 0.0)
        disks_w = float(power.get("disks_watts", 0.0) or 0.0)
        base_w = float(power.get("base_watts", 0.0) or 0.0)

        daily_kwh = (total_w * 24.0) / 1000.0
        monthly_kwh = (total_w * 24.0 * 30.0) / 1000.0
        monthly_cost = monthly_kwh * self._cost_kwh

        # Power display & badge according to whether hardware has a real sensor
        if mode == "measured":
            watts_txt = f"{total_w:.1f} W"
            watts_color = "#3ddc84"
            src_txt = f"🟢 {safe_str(power.get('source_label'), default='Sensor Real')}"
            src_color = "#3ddc84"
            self.hint_label.setText("Leitura direta do sensor de potência do hardware.")
        elif mode == "hybrid":
            watts_txt = f"~{total_w:.1f} W"
            watts_color = "#3ba0ff"
            src_txt = f"🔵 {safe_str(power.get('source_label'), default='Sensor CPU + Est.')}"
            src_color = "#3ba0ff"
            self.hint_label.setText("CPU medida por sensor; discos e base estimados.")
        else:
            watts_txt = f"~{total_w:.1f} W"
            watts_color = "#f5a623"
            src_txt = "⚡ Consumo aproximado"
            src_color = "#f5a623"
            self.hint_label.setText(
                "Hardware sem medidor de energia — valor estimado (ajustável em Configurações)."
            )

        if self._offset_watts != 0.0:
            sign = "+" if self._offset_watts > 0 else ""
            self.hint_label.setText(f"{self.hint_label.text()} (ajuste {sign}{self._offset_watts:.1f} W)")

        self.watts_value.setText(watts_txt)
        self.watts_value.setStyleSheet(
            f"font-weight: 700; color: {watts_color}; font-size: 14px; background: transparent;"
        )
        self.source_value.setText(src_txt)
        self.source_value.setStyleSheet(f"font-weight: 600; color: {src_color}; background: transparent;")

        if mode == "measured":
            if cpu_w > 0:
                self.breakdown_value.setText(f"Total medido · CPU {cpu_w:.1f} W")
            else:
                self.breakdown_value.setText(f"Sensor: {safe_str(power.get('sensor_name'))}")
        else:
            self.breakdown_value.setText(
                f"CPU {cpu_w:.1f} W · Discos {disks_w:.1f} W · Base {base_w:.1f} W"
            )

        self.daily_value.setText(f"{daily_kwh:.2f} kWh/dia")
        self.monthly_value.setText(f"{monthly_kwh:.1f} kWh/mês (24/7)")

        cost_str = f"{monthly_cost:.2f}".replace(".", ",")
        rate_str = f"{self._cost_kwh:.2f}".replace(".", ",")
        self.cost_value.setText(f"{self._currency} {cost_str}/mês  ({self._currency} {rate_str}/kWh)")


class AlertsBar(QWidget):
    """Banner visual não bloqueante para exibição de alertas críticos."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout()
        self._layout.setContentsMargins(0, 0, 0, 6)
        self._layout.setSpacing(4)
        self.setLayout(self._layout)
        self._labels: List[QLabel] = []
        self.setVisible(False)

    def set_alerts(self, alerts: List[str]) -> None:
        for lbl in self._labels:
            self._layout.removeWidget(lbl)
            lbl.deleteLater()
        self._labels.clear()

        if not alerts:
            self.setVisible(False)
            return

        self.setVisible(True)
        for text in alerts:
            lbl = QLabel(f"⚠️  {text}")
            lbl.setObjectName("AlertBanner")
            lbl.setWordWrap(True)
            self._layout.addWidget(lbl)
            self._labels.append(lbl)


class Dashboard(QWidget):
    """Container principal estilo macOS / Umbrela com seletor Multi-NAS, 5 páginas e atalhos."""

    alerts_changed = Signal(list)
    open_settings_section_requested = Signal(str)
    profile_selected = Signal(str)
    add_profile_requested = Signal()
    terminal_requested = Signal()
    snippets_requested = Signal()
    configure_connection_requested = Signal()
    retry_connection_requested = Signal()
    about_requested = Signal()

    CPU_TEMP_ALERT_C = 70.0
    DISK_TEMP_ALERT_C = 50.0
    RAM_USAGE_ALERT_PCT = 90.0
    DISK_USAGE_WARN_PCT = 85.0
    DISK_USAGE_CRIT_PCT = 95.0

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._active_alerts: List[str] = []
        self._current_cols: int = 0
        self._theme: str = resources.DARK_THEME
        self._nav_buttons: List[Tuple[QPushButton, str, str]] = []
        self._shortcut_buttons: List[Tuple[QPushButton, str, str]] = []
        self._page_headers: List[Tuple[QLabel, QLabel, str, str]] = []

        root_layout = QHBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Cards (all preserved so external callers & tests remain 100% compatible)
        self.alerts_bar = AlertsBar()
        self.alerts_bar.setVisible(False)
        self.control_panel = ControlPanelCard()
        self.web_services_card = WebServicesCard()
        self.status_card = StatusCard()
        self.cpu_card = CPUCard()
        self.ram_card = RAMCard()
        self.disks_card = DisksCard()
        self.storage_pools_card = StoragePoolsCard()
        self.network_card = NetworkCard()
        self.power_card = PowerCard()
        self.services_card = ServicesCard()
        self.filesystem_card = FilesystemCard()
        self.raid_card = RAIDCard()
        self.torrent_card = TorrentCard()
        self.docker_card = DockerCard()
        self.history_widget = HistoryDashboardWidget()

        # Left macOS / Umbrela Sidebar
        self._sidebar = self._build_sidebar()
        root_layout.addWidget(self._sidebar)

        # Right column: Connection error/setup banner + Stacked Pages
        right_col = QWidget(self)
        right_col.setObjectName("TransparentBox")
        right_layout = QVBoxLayout(right_col)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self._conn_banner = QFrame(right_col)
        self._conn_banner.setObjectName("ConnectionErrorBanner")
        cb_lay = QHBoxLayout(self._conn_banner)
        cb_lay.setContentsMargins(14, 10, 12, 10)
        cb_lay.setSpacing(10)

        self._conn_banner_label = QLabel("")
        self._conn_banner_label.setWordWrap(True)
        self._conn_banner_fix_btn = QPushButton("Configurar / Corrigir")
        self._conn_banner_fix_btn.setObjectName("ActionButton")
        self._conn_banner_fix_btn.clicked.connect(self.configure_connection_requested.emit)
        self._conn_banner_retry_btn = QPushButton("Tentar Novamente")
        self._conn_banner_retry_btn.clicked.connect(self.retry_connection_requested.emit)
        self._conn_banner_close_btn = QPushButton("×")
        self._conn_banner_close_btn.setFixedSize(26, 26)
        self._conn_banner_close_btn.setToolTip("Ocultar aviso")
        self._conn_banner_close_btn.clicked.connect(self._conn_banner.hide)

        cb_lay.addWidget(self._conn_banner_label, 1)
        cb_lay.addWidget(self._conn_banner_fix_btn)
        cb_lay.addWidget(self._conn_banner_retry_btn)
        cb_lay.addWidget(self._conn_banner_close_btn)
        self._conn_banner.hide()
        right_layout.addWidget(self._conn_banner)

        # Right Stacked Pages (each inside its own smooth QScrollArea)
        self._pages = QStackedWidget()
        self._pages.setObjectName("MainPages")

        self._overview_grid: QGridLayout
        self._storage_grid: QGridLayout
        self._network_grid: QGridLayout
        self._services_grid: QGridLayout
        self._history_grid: QGridLayout

        self._pages.addWidget(self._build_overview_page())
        self._pages.addWidget(self._build_storage_page())
        self._pages.addWidget(self._build_network_page())
        self._pages.addWidget(self._build_services_page())
        self._pages.addWidget(self._build_history_page())

        right_layout.addWidget(self._pages, 1)
        root_layout.addWidget(right_col, 1)

        self._select_page(0)
        self._relayout(2)

    # ------------------------------------------------------------------ #
    # Sidebar & Page Builders
    # ------------------------------------------------------------------ #
    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame(self)
        sidebar.setObjectName("NavSidebar")
        sidebar.setFixedWidth(214)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(10, 12, 10, 12)
        layout.setSpacing(4)

        # Multi-NAS Profile Switcher
        self._sec_srv = QLabel(i18n.tr("nav.servers"))
        self._sec_srv.setObjectName("SidebarSectionLabel")
        layout.addWidget(self._sec_srv)

        prof_row = QHBoxLayout()
        prof_row.setSpacing(4)
        self.profile_combo = QComboBox()
        self.profile_combo.setToolTip("Alternar entre servidores / NAS cadastrados")
        self.profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)

        self.add_profile_btn = QPushButton("+")
        self.add_profile_btn.setFixedSize(30, 28)
        self.add_profile_btn.setStyleSheet("padding: 0px; font-weight: 700; font-size: 15px;")
        self.add_profile_btn.setToolTip("Adicionar nova NAS / servidor")
        self.add_profile_btn.clicked.connect(self.add_profile_requested.emit)
        prof_row.addWidget(self.profile_combo, 1)
        prof_row.addWidget(self.add_profile_btn)
        layout.addLayout(prof_row)

        layout.addSpacing(6)
        self._sec_mon = QLabel(i18n.tr("nav.monitoring"))
        self._sec_mon.setObjectName("SidebarSectionLabel")
        layout.addWidget(self._sec_mon)

        nav_specs = [
            ("nav.overview", resources.ICON_HOME, 0),
            ("nav.storage", resources.ICON_DISK, 1),
            ("nav.network", resources.ICON_NETWORK, 2),
            ("nav.services", resources.ICON_CUBE, 3),
            ("nav.history", resources.ICON_CLOCK, 4),
        ]
        for tr_key, icon_name, page_idx in nav_specs:
            btn = QPushButton(f"  {i18n.tr(tr_key)}")
            btn.setObjectName("NavItem")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setIcon(resources.theme_icon(icon_name, self._theme, resources.icon_color_for_theme(self._theme)))
            btn.clicked.connect(lambda _c=False, idx=page_idx: self._select_page(idx))
            layout.addWidget(btn)
            self._nav_buttons.append((btn, icon_name, tr_key))

        layout.addSpacing(10)
        self._sec_cfg = QLabel(i18n.tr("nav.shortcuts"))
        self._sec_cfg.setObjectName("SidebarSectionLabel")
        layout.addWidget(self._sec_cfg)

        shortcuts: List[Tuple[str, str, Callable[[], None]]] = [
            ("nav.terminal", resources.ICON_TERMINAL, self.terminal_requested.emit),
            ("nav.snippets", resources.ICON_CODE, self.snippets_requested.emit),
        ]
        for tr_key, icon_name, cb in shortcuts:
            btn = QPushButton(f"  {i18n.tr(tr_key)}")
            btn.setObjectName("NavItem")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setIcon(resources.theme_icon(icon_name, self._theme, resources.icon_color_for_theme(self._theme)))
            btn.clicked.connect(lambda _c=False, fn=cb: fn())
            layout.addWidget(btn)
            self._shortcut_buttons.append((btn, icon_name, tr_key))

        layout.addStretch(1)

        self.about_btn = QPushButton(f"  {i18n.tr('nav.about')}")
        self.about_btn.setObjectName("NavItem")
        self.about_btn.setCursor(Qt.PointingHandCursor)
        self.about_btn.setIcon(
            resources.theme_icon(resources.ICON_INFO, self._theme, resources.icon_color_for_theme(self._theme))
        )
        self.about_btn.setToolTip("Sobre o NAS Companion — recursos, novidades, licença e atualizações")
        self.about_btn.clicked.connect(self.about_requested.emit)
        layout.addWidget(self.about_btn)

        self._sidebar_footer = QLabel(f"{paths.APP_NAME} v{paths.APP_VERSION}")
        self._sidebar_footer.setObjectName("SidebarFooter")
        layout.addWidget(self._sidebar_footer)
        return sidebar

    def _on_profile_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        pid = self.profile_combo.itemData(index)
        if isinstance(pid, str) and pid:
            self.profile_selected.emit(pid)

    def _wrap_page(self, title_key: str, sub_key: str) -> Tuple[QScrollArea, QGridLayout]:
        scroll = QScrollArea()
        scroll.setObjectName("DashboardScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        container = QWidget()
        container.setObjectName("DashboardContainer")
        outer = QVBoxLayout(container)
        outer.setContentsMargins(18, 16, 18, 18)
        outer.setSpacing(12)

        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        lbl_title = QLabel(i18n.tr(title_key))
        lbl_title.setObjectName("PageHeaderTitle")
        lbl_sub = QLabel(i18n.tr(sub_key))
        lbl_sub.setObjectName("PageHeaderSubtitle")
        lbl_sub.setWordWrap(True)
        hdr.addWidget(lbl_title)
        hdr.addWidget(lbl_sub)
        outer.addLayout(hdr)
        self._page_headers.append((lbl_title, lbl_sub, title_key, sub_key))

        grid = QGridLayout()
        grid.setSpacing(14)
        grid.setContentsMargins(0, 4, 0, 0)
        outer.addLayout(grid)
        outer.addStretch(1)

        scroll.setWidget(container)
        return scroll, grid

    def _build_overview_page(self) -> QScrollArea:
        scroll, self._overview_grid = self._wrap_page("page.overview.title", "page.overview.sub")
        return scroll

    def _build_storage_page(self) -> QScrollArea:
        scroll, self._storage_grid = self._wrap_page("page.storage.title", "page.storage.sub")
        return scroll

    def _build_network_page(self) -> QScrollArea:
        scroll, self._network_grid = self._wrap_page("page.network.title", "page.network.sub")
        # Quick contextual actions bar for Network/IPv6/WoL
        self._net_actions_card = _Card("Ações Rápidas de Rede", "🛠️")
        self._net_actions_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        row = QHBoxLayout()
        row.setSpacing(10)
        self._wol_diag_btn = QPushButton("Verificar / Ativar Wake-on-LAN")
        self._wol_diag_btn.setIcon(resources.theme_icon(resources.ICON_BOLT, self._theme, resources.GREEN))
        self._wol_diag_btn.clicked.connect(self.control_panel.wol_check_requested.emit)

        self._ipv6_btn = QPushButton("Gerenciar IPv6 && Firewall da NAS")
        self._ipv6_btn.setObjectName("ActionButton")
        self._ipv6_btn.setIcon(resources.theme_icon(resources.ICON_GLOBE, self._theme, resources.ACCENT_COLOR))
        self._ipv6_btn.clicked.connect(lambda: self.open_settings_section_requested.emit("network"))

        row.addWidget(self._wol_diag_btn)
        row.addWidget(self._ipv6_btn)
        row.addStretch(1)
        self._net_actions_card._rows_layout.addLayout(row)
        return scroll

    def _build_services_page(self) -> QScrollArea:
        scroll, self._services_grid = self._wrap_page("page.services.title", "page.services.sub")
        return scroll

    def _build_history_page(self) -> QScrollArea:
        scroll, self._history_grid = self._wrap_page("page.history.title", "page.history.sub")
        self._history_grid.addWidget(self.history_widget, 0, 0, 1, 2)
        return scroll

    def apply_language(self) -> None:
        """Refresh translated sidebar items and page headers cleanly."""
        self._sec_srv.setText(i18n.tr("nav.servers"))
        self._sec_mon.setText(i18n.tr("nav.monitoring"))
        self._sec_cfg.setText(i18n.tr("nav.shortcuts"))
        for btn, _ico, tr_key in self._nav_buttons:
            btn.setText(f"  {i18n.tr(tr_key)}")
        for btn, _ico, tr_key in self._shortcut_buttons:
            btn.setText(f"  {i18n.tr(tr_key)}")
        for lbl_t, lbl_s, tk, sk in self._page_headers:
            lbl_t.setText(i18n.tr(tk))
            lbl_s.setText(i18n.tr(sk))
        if hasattr(self, "about_btn"):
            self.about_btn.setText(f"  {i18n.tr('nav.about')}")
        self.control_panel.apply_language()

    def _select_page(self, index: int) -> None:
        self._pages.setCurrentIndex(index)
        ico_color = resources.icon_color_for_theme(self._theme)
        for idx, (btn, icon_name, _key) in enumerate(self._nav_buttons):
            is_active = idx == index
            btn.setProperty("active", is_active)
            btn.setIcon(resources.theme_icon(icon_name, self._theme, "#ffffff" if is_active else ico_color))
            _repolish(btn)

    def _relayout(self, cols: int) -> None:
        """Reflow each page cleanly into 2 columns (normal/wide) or 1 column (narrow screens)."""
        if cols == self._current_cols:
            return
        self._current_cols = cols

        # Clear all page grids before re-adding
        for grid, widgets in (
            (self._overview_grid, [self.control_panel, self.web_services_card, self.status_card, self.cpu_card, self.ram_card, self.power_card]),
            (self._storage_grid, [self.disks_card, self.filesystem_card, self.storage_pools_card, self.raid_card]),
            (self._network_grid, [self.network_card, self.torrent_card, self._net_actions_card]),
            (self._services_grid, [self.services_card, self.docker_card]),
        ):
            for w in widgets:
                grid.removeWidget(w)

        if cols >= 2:
            self.control_panel.set_compact(self.width() < 1020)
            self.web_services_card.set_columns(4 if self.width() >= 1060 else 2)

            # Page 0: Overview (2x2 balanced metric grid under Control Panel & Web Services)
            self._overview_grid.addWidget(self.control_panel, 0, 0, 1, 2)
            self._overview_grid.addWidget(self.web_services_card, 1, 0, 1, 2)
            self._overview_grid.addWidget(self.status_card, 2, 0)
            self._overview_grid.addWidget(self.cpu_card, 2, 1)
            self._overview_grid.addWidget(self.ram_card, 3, 0)
            self._overview_grid.addWidget(self.power_card, 3, 1)

            # Page 1: Storage (Disks + Filesystem + ZFS/Btrfs Pools + RAID)
            self._storage_grid.addWidget(self.disks_card, 0, 0, 1, 2)
            self._storage_grid.addWidget(self.filesystem_card, 1, 0, 1, 2)
            self._storage_grid.addWidget(self.storage_pools_card, 2, 0, 1, 2)
            self._storage_grid.addWidget(self.raid_card, 3, 0, 1, 2)

            # Page 2: Network & Torrent (side-by-side + quick actions bar)
            self._network_grid.addWidget(self.network_card, 0, 0)
            self._network_grid.addWidget(self.torrent_card, 0, 1)
            self._network_grid.addWidget(self._net_actions_card, 1, 0, 1, 2)

            # Page 3: Services & Docker
            self._services_grid.addWidget(self.services_card, 0, 0, 1, 2)
            self._services_grid.addWidget(self.docker_card, 1, 0, 1, 2)

            for g in (self._overview_grid, self._storage_grid, self._network_grid, self._services_grid):
                g.setColumnStretch(0, 1)
                g.setColumnStretch(1, 1)
        else:
            self.control_panel.set_compact(True)
            self.web_services_card.set_columns(1)

            for idx, w in enumerate((self.control_panel, self.web_services_card, self.status_card, self.cpu_card, self.ram_card, self.power_card)):
                self._overview_grid.addWidget(w, idx, 0)
            for idx, w in enumerate((self.disks_card, self.filesystem_card, self.storage_pools_card, self.raid_card)):
                self._storage_grid.addWidget(w, idx, 0)
            for idx, w in enumerate((self.network_card, self.torrent_card, self._net_actions_card)):
                self._network_grid.addWidget(w, idx, 0)
            for idx, w in enumerate((self.services_card, self.docker_card)):
                self._services_grid.addWidget(w, idx, 0)

            for g in (self._overview_grid, self._storage_grid, self._network_grid, self._services_grid):
                g.setColumnStretch(0, 1)
                g.setColumnStretch(1, 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w = self.width()
        self._sidebar.setFixedWidth(186 if w < 900 else 214)
        if w >= 880:
            self._relayout(2)
            self.control_panel.set_compact(w < 1020)
            self.web_services_card.set_columns(4 if w >= 1060 else 2)
        else:
            self._relayout(1)

    def active_alerts(self) -> List[str]:
        return list(self._active_alerts)

    def show_connection_error(self, message: str, *, missing_setup: bool = False) -> None:
        """Display a prominent, actionable connection/setup error banner at the top."""
        text = (message or "").strip()
        if not text:
            self._conn_banner.hide()
            return
        prefix = i18n.tr("banner.missing_prefix") if missing_setup else i18n.tr("banner.error_prefix")
        self._conn_banner_label.setText(f"{prefix}{text}")
        self._conn_banner_fix_btn.setText(
            i18n.tr("act.configure_nas") if missing_setup else i18n.tr("act.fix_settings")
        )
        self._conn_banner_retry_btn.setText(i18n.tr("act.retry"))
        self._conn_banner_retry_btn.setVisible(not missing_setup)
        self._conn_banner.show()

    def clear_connection_error(self) -> None:
        """Hide the connection error banner once the NAS is connected."""
        self._conn_banner.hide()

    def apply_config(self, config: AppConfig) -> None:
        config.ensure_profiles_synced()
        self.CPU_TEMP_ALERT_C = float(getattr(config, "alert_cpu_temp_c", 70.0) or 70.0)
        self.DISK_TEMP_ALERT_C = float(getattr(config, "alert_disk_temp_c", 50.0) or 50.0)
        self.RAM_USAGE_ALERT_PCT = float(getattr(config, "alert_ram_usage_pct", 90.0) or 90.0)
        self.DISK_USAGE_WARN_PCT = float(getattr(config, "alert_disk_usage_warn_pct", 85.0) or 85.0)
        self.DISK_USAGE_CRIT_PCT = float(getattr(config, "alert_disk_usage_crit_pct", 95.0) or 95.0)
        self._show_torrent_mode = str(getattr(config, "show_torrent_card", "auto") or "auto").lower()
        if self._show_torrent_mode == "hidden":
            self.torrent_card.setVisible(False)
        elif self._show_torrent_mode == "always":
            self.torrent_card.setVisible(True)
        self.control_panel.apply_config(config)
        self.web_services_card.apply_config(config)
        self.power_card.apply_config(config)

        # Populate sidebar Multi-NAS profile switcher without triggering spurious switches
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        selected_idx = 0
        for idx, prof in enumerate(config.profiles):
            pid = str(prof.get("id", "default"))
            label = str(prof.get("name") or prof.get("host") or "NAS")
            self.profile_combo.addItem(label, pid)
            if pid == config.active_profile_id:
                selected_idx = idx
        self.profile_combo.setCurrentIndex(selected_idx)
        self.profile_combo.blockSignals(False)

    def set_theme(self, theme: str) -> None:
        self._theme = resources.normalize_theme(theme)
        self.control_panel.set_theme(self._theme)
        self.web_services_card.set_theme(self._theme)
        self.cpu_card.set_theme(self._theme)
        self.disks_card.set_theme(self._theme)
        self.history_widget.set_theme(self._theme)

        ico_color = resources.icon_color_for_theme(self._theme)
        is_umbrella = self._theme == resources.UMBRELLA_THEME
        nav_sz = QSize(18, 18) if is_umbrella else QSize(16, 16)
        active_idx = self._pages.currentIndex()
        for idx, (btn, icon_name, _key) in enumerate(self._nav_buttons):
            btn.setIcon(resources.theme_icon(icon_name, self._theme, "#ffffff" if idx == active_idx else ico_color))
            btn.setIconSize(nav_sz)
        for btn, icon_name, _key in self._shortcut_buttons:
            btn.setIcon(resources.theme_icon(icon_name, self._theme, ico_color))
            btn.setIconSize(nav_sz)
        if hasattr(self, "about_btn"):
            self.about_btn.setIcon(resources.theme_icon(resources.ICON_INFO, self._theme, ico_color))
            self.about_btn.setIconSize(nav_sz)

        accent = resources.UMBREL_ACCENT_LIGHT if is_umbrella else resources.ACCENT_COLOR
        if hasattr(self, "_wol_diag_btn"):
            self._wol_diag_btn.setIcon(resources.theme_icon(resources.ICON_BOLT, self._theme, resources.GREEN))
        if hasattr(self, "_ipv6_btn"):
            self._ipv6_btn.setIcon(resources.theme_icon(resources.ICON_GLOBE, self._theme, accent))
        if hasattr(self, "_sidebar_footer"):
            if is_umbrella:
                self._sidebar_footer.setText(f"☂ Umbrela · v{paths.APP_VERSION}")
            else:
                self._sidebar_footer.setText(f"{paths.APP_NAME} v{paths.APP_VERSION}")

    def set_connected(self, connected: bool) -> None:
        self.control_panel.set_connected(connected)
        self.status_card.set_connected(connected)
        if not connected:
            self.web_services_card.set_offline()
            self.cpu_card.set_offline()
            self.ram_card.set_offline()
            self.network_card.set_offline()
            self.power_card.set_offline()
            self.torrent_card.set_offline()
            self.services_card.set_offline()
            self.docker_card.set_offline()
            self.disks_card.set_offline()
            if self._active_alerts:
                self._active_alerts = []
                self.alerts_changed.emit([])

    def set_last_update(self, text: str) -> None:
        self.status_card.set_last_update(text)
        self.network_card.set_last_update(text)

    def update_data(self, snapshot: Dict) -> None:
        """Roteia os dados do snapshot para cada card do dashboard sem falhas."""
        if not isinstance(snapshot, dict):
            return

        if "system" in snapshot or "network" in snapshot:
            self.control_panel.update_data(snapshot.get("system", {}), snapshot.get("network", {}))

        if "system" in snapshot:
            self.status_card.update_data(snapshot.get("system", {}))

        if "cpu" in snapshot:
            self.cpu_card.update_data(snapshot.get("cpu", {}))

        if "ram" in snapshot:
            self.ram_card.update_data(snapshot.get("ram", {}))

        if "disks" in snapshot:
            self.disks_card.update_data(snapshot.get("disks", []))

        if "storage_pools" in snapshot:
            self.storage_pools_card.update_data(snapshot.get("storage_pools"))

        if "network" in snapshot:
            self.network_card.update_data(snapshot.get("network", {}))

        if "power" in snapshot:
            self.power_card.update_data(snapshot.get("power", {}))

        if "services" in snapshot:
            svc_map = snapshot.get("services", {})
            self.services_card.update_data(svc_map)
            self.web_services_card.update_service_states(svc_map)

        if "docker" in snapshot:
            self.docker_card.update_data(snapshot.get("docker", {}))

        fs_data = snapshot.get("filesystem") or snapshot.get("filesystems") or []
        self.filesystem_card.update_data(fs_data)

        if "raid" in snapshot:
            self.raid_card.update_data(snapshot.get("raid", {}))

        if "torrent" in snapshot:
            t_data = snapshot.get("torrent", {})
            self.torrent_card.update_data(t_data)
            mode = str(getattr(self, "_show_torrent_mode", "auto") or "auto").lower()
            if mode == "hidden":
                self.torrent_card.setVisible(False)
            elif mode == "always":
                self.torrent_card.setVisible(True)
            else:
                has_client = str(t_data.get("service", "Torrent")) != "Torrent" or str(t_data.get("status", "")).lower() == "ativo"
                self.torrent_card.setVisible(has_client)

        if "last_update" in snapshot:
            self.set_last_update(snapshot["last_update"])

        alerts = self._compute_alerts(snapshot)
        if alerts != self._active_alerts:
            self._active_alerts = alerts
            self.alerts_changed.emit(list(alerts))

    def _compute_alerts(self, snapshot: Dict) -> List[str]:
        """Delega cálculo de alertas para o motor puro ``alerts_engine.compute_alerts``."""
        return alerts_engine.compute_alerts(
            snapshot,
            cpu_temp_limit=self.CPU_TEMP_ALERT_C,
            disk_temp_limit=self.DISK_TEMP_ALERT_C,
            ram_usage_limit=self.RAM_USAGE_ALERT_PCT,
            disk_usage_warn_pct=self.DISK_USAGE_WARN_PCT,
            disk_usage_crit_pct=self.DISK_USAGE_CRIT_PCT,
        )
