"""
history_ui.py
=============

Modular UI widgets for NAS Monitor v3.0.0:

* :class:`MetricSeriesChart` — Theme-aware time-series area chart (all 4 themes).
* :class:`HistoryDashboardWidget` — Persistent SQLite history page (1h / 24h / 7d / 30d)
  with CPU, Temperature, RAM, Power charts and Scrutiny-style SMART trend table.
* :class:`StoragePoolsCard` — ZFS & Btrfs pool status card for the Storage page.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import resources


def _human_bytes_short(num: float) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} PB"


class MetricSeriesChart(QWidget):
    """Smooth painted time-series chart with auto-scaled Y-axis and min/avg/max header."""

    def __init__(
        self,
        title: str,
        unit: str,
        accent_hex: str = "#3ba0ff",
        fixed_max: Optional[float] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._unit = unit
        self._accent = QColor(accent_hex)
        self._fixed_max = fixed_max
        self._theme = resources.DARK_THEME
        self._points: List[tuple[float, float]] = []
        self.setMinimumHeight(156)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_theme(self, theme: str) -> None:
        self._theme = resources.normalize_theme(theme)
        self.update()

    def set_series(self, points: List[tuple[float, float]]) -> None:
        self._points = list(points)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        if self._theme == "light":
            bg, border, grid_c, title_c, muted = (
                QColor("#ffffff"), QColor("#dfe3ec"), QColor("#edf0f6"), QColor("#1d1d1f"), QColor("#6e6e73")
            )
        elif self._theme == "umbrella":
            bg, border, grid_c, title_c, muted = (
                QColor("#14172b"), QColor("#2a2f52"), QColor("#1e2340"), QColor("#f4f5ff"), QColor("#8f95ba")
            )
        elif self._theme == "gray":
            bg, border, grid_c, title_c, muted = (
                QColor("#323640"), QColor("#494e5b"), QColor("#3e4350"), QColor("#f0f2f6"), QColor("#a6acb9")
            )
        else:
            bg, border, grid_c, title_c, muted = (
                QColor("#1a1d26"), QColor("#2a2e3a"), QColor("#232734"), QColor("#eef1f6"), QColor("#8e95a5")
            )

        outer = self.rect()
        path_bg = QPainterPath()
        path_bg.addRoundedRect(0.5, 0.5, outer.width() - 1, outer.height() - 1, 12, 12)
        painter.fillPath(path_bg, bg)
        painter.setPen(QPen(border, 1))
        painter.drawPath(path_bg)

        title_font = QFont(self.font())
        title_font.setPointSize(9)
        title_font.setBold(True)
        small_font = QFont(self.font())
        small_font.setPointSize(8)

        painter.setFont(title_font)
        painter.setPen(title_c)
        painter.drawText(outer.adjusted(12, 8, -12, -(outer.height() - 26)), Qt.AlignLeft | Qt.AlignVCenter, self._title)

        vals = [v for _, v in self._points]
        if len(vals) < 2:
            painter.setFont(small_font)
            painter.setPen(muted)
            painter.drawText(
                outer.adjusted(12, 26, -12, -10),
                Qt.AlignCenter,
                "Aguardando mais amostras no histórico SQLite...",
            )
            return

        lo_v, hi_v = min(vals), max(vals)
        avg_v = sum(vals) / len(vals)
        painter.setFont(small_font)
        painter.setPen(muted)
        painter.drawText(
            outer.adjusted(12, 8, -12, -(outer.height() - 26)),
            Qt.AlignRight | Qt.AlignVCenter,
            f"Méd {avg_v:.1f}{self._unit}  ·  Máx {hi_v:.1f}{self._unit}",
        )

        if self._fixed_max is not None:
            y_min, y_max = 0.0, float(self._fixed_max)
        else:
            pad = max(3.0, (hi_v - lo_v) * 0.2)
            y_min = max(0.0, lo_v - pad)
            y_max = hi_v + pad
            if y_max - y_min < 5.0:
                y_max = y_min + 5.0
        span = max(y_max - y_min, 1.0)

        plot = outer.adjusted(44, 30, -14, -22)
        if plot.width() <= 8 or plot.height() <= 8:
            return

        grid_pen = QPen(grid_c, 1, Qt.DashLine)
        for frac, y_lbl in ((0.0, y_max), (0.5, (y_min + y_max) / 2.0), (1.0, y_min)):
            y = plot.top() + frac * plot.height()
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(muted)
            painter.drawText(4, int(y - 7), 36, 14, Qt.AlignRight | Qt.AlignVCenter, f"{y_lbl:.0f}{self._unit}")

        t0 = self._points[0][0]
        t1 = self._points[-1][0]
        t_span = max(t1 - t0, 1.0)

        pts: List[QPointF] = []
        for ts, val in self._points:
            x = plot.left() + ((ts - t0) / t_span) * plot.width()
            clamped = max(y_min, min(y_max, val))
            y = plot.bottom() - ((clamped - y_min) / span) * plot.height()
            pts.append(QPointF(x, y))

        fill_c = QColor(self._accent)
        fill_c.setAlpha(48 if self._theme != "light" else 34)
        area = QPainterPath()
        area.moveTo(pts[0].x(), plot.bottom())
        for pt in pts:
            area.lineTo(pt)
        area.lineTo(pts[-1].x(), plot.bottom())
        area.closeSubpath()
        painter.fillPath(area, QBrush(fill_c))

        curve = QPainterPath()
        curve.moveTo(pts[0])
        for pt in pts[1:]:
            curve.lineTo(pt)
        painter.setPen(QPen(self._accent, 2.0))
        painter.drawPath(curve)

        # Latest point dot
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(self._accent))
        painter.drawEllipse(pts[-1], 3.2, 3.2)

        # Start / End timestamp footer
        fmt = "%H:%M" if (t1 - t0) <= 86400 else "%d/%m %H:%M"
        s_lbl = datetime.fromtimestamp(t0).strftime(fmt)
        e_lbl = datetime.fromtimestamp(t1).strftime(fmt)
        painter.setPen(muted)
        painter.drawText(plot.left(), plot.bottom() + 4, 110, 14, Qt.AlignLeft, s_lbl)
        painter.drawText(plot.right() - 110, plot.bottom() + 4, 110, 14, Qt.AlignRight, e_lbl)


class HistoryDashboardWidget(QWidget):
    """Full interactive SQLite history page with range pills, 4 charts, and SMART trend table."""

    range_changed = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._range_key = "24h"
        self._theme = resources.DARK_THEME
        self._range_buttons: Dict[str, QPushButton] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Range selector toolbar card
        bar = QFrame()
        bar.setObjectName("MacCard")
        bar_lay = QHBoxLayout(bar)
        bar_lay.setContentsMargins(14, 10, 14, 10)
        bar_lay.setSpacing(8)

        lbl = QLabel("Período:")
        lbl.setObjectName("CardRowLabel")
        bar_lay.addWidget(lbl)

        for key, label in (("1h", "1 hora"), ("24h", "24 horas"), ("7d", "7 dias"), ("30d", "30 dias")):
            btn = QPushButton(label)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self._select_range(k))
            bar_lay.addWidget(btn)
            self._range_buttons[key] = btn

        bar_lay.addStretch(1)
        self.samples_label = QLabel("0 amostras registradas")
        self.samples_label.setObjectName("CardHintLabel")
        bar_lay.addWidget(self.samples_label)
        root.addWidget(bar)

        # 2x2 Charts Grid
        charts_grid = QGridLayout()
        charts_grid.setSpacing(12)
        self.cpu_chart = MetricSeriesChart("Uso de CPU", "%", "#5351f3", fixed_max=100.0)
        self.temp_chart = MetricSeriesChart("Temperatura da CPU", "°C", "#f5a623")
        self.ram_chart = MetricSeriesChart("Memória RAM", "%", "#10b981", fixed_max=100.0)
        self.power_chart = MetricSeriesChart("Consumo de Energia", " W", "#38bdf8")

        charts_grid.addWidget(self.cpu_chart, 0, 0)
        charts_grid.addWidget(self.temp_chart, 0, 1)
        charts_grid.addWidget(self.ram_chart, 1, 0)
        charts_grid.addWidget(self.power_chart, 1, 1)
        root.addLayout(charts_grid)

        # Scrutiny-style SMART Trends Card
        trends_card = QFrame()
        trends_card.setObjectName("MacCard")
        t_lay = QVBoxLayout(trends_card)
        t_lay.setContentsMargins(14, 12, 14, 12)
        t_lay.setSpacing(8)

        t_hdr = QLabel("🔬 Tendências SMART dos Discos (últimos 7 dias)")
        t_hdr.setObjectName("MacCardTitle")
        t_lay.addWidget(t_hdr)

        sep = QFrame()
        sep.setObjectName("CardSeparator")
        t_lay.addWidget(sep)

        self.trends_table = QTableWidget(0, 6)
        self.trends_table.setHorizontalHeaderLabels(
            ["Disco", "Amostras", "Temp. Média", "Temp. Máx.", "Setores Realoc. (Δ)", "Tendência"]
        )
        self.trends_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.trends_table.verticalHeader().setVisible(False)
        self.trends_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.trends_table.setSelectionMode(QTableWidget.NoSelection)
        self.trends_table.setAlternatingRowColors(True)
        self.trends_table.setMinimumHeight(130)
        t_lay.addWidget(self.trends_table)

        root.addWidget(trends_card)
        self._select_range("24h", emit=False)

    def current_range(self) -> str:
        return self._range_key

    def _select_range(self, key: str, emit: bool = True) -> None:
        self._range_key = key
        for k, btn in self._range_buttons.items():
            btn.setObjectName("ActionButton" if k == key else "")
            st = btn.style()
            if st is not None:
                st.unpolish(btn)
                st.polish(btn)
        if emit:
            self.range_changed.emit(key)

    def set_theme(self, theme: str) -> None:
        self._theme = resources.normalize_theme(theme)
        for chart in (self.cpu_chart, self.temp_chart, self.ram_chart, self.power_chart):
            chart.set_theme(self._theme)

    def update_history(
        self,
        series: List[Dict[str, float]],
        trends: List[Dict[str, Any]],
    ) -> None:
        self.samples_label.setText(f"{len(series)} amostras ({self._range_key})")
        self.cpu_chart.set_series([(p["ts"], p["cpu_pct"]) for p in series])
        self.temp_chart.set_series([(p["ts"], p["cpu_temp"]) for p in series if p["cpu_temp"] > 0])
        self.ram_chart.set_series([(p["ts"], p["ram_pct"]) for p in series])
        self.power_chart.set_series([(p["ts"], p["power_watts"]) for p in series if p["power_watts"] > 0])

        self.trends_table.clearContents()
        if not trends:
            self.trends_table.setRowCount(1)
            empty = QTableWidgetItem("Aguardando histórico SMART (coletado automaticamente em segundo plano).")
            empty.setTextAlignment(Qt.AlignCenter)
            self.trends_table.setItem(0, 0, empty)
            self.trends_table.setSpan(0, 0, 1, 6)
            return

        self.trends_table.clearSpans()
        self.trends_table.setRowCount(len(trends))
        for row, tr_item in enumerate(trends):
            dev = str(tr_item.get("device", "—"))
            samples = str(tr_item.get("samples", 0))
            avg_t = f"{tr_item.get('avg_temp_c', 0):.1f} °C" if tr_item.get("avg_temp_c") else "—"
            max_t = f"{tr_item.get('max_temp_c', 0):.0f} °C" if tr_item.get("max_temp_c") else "—"
            realloc_now = int(tr_item.get("reallocated_now", 0))
            realloc_delta = int(tr_item.get("reallocated_delta", 0))
            delta_txt = f"{realloc_now} (+{realloc_delta})" if realloc_delta > 0 else f"{realloc_now} (estável)"

            degrading = bool(tr_item.get("degrading", False))
            trend_txt = "🔴 Degradação detectada" if degrading else "🟢 Estável"
            trend_color = "#ff5c5c" if degrading else "#1fa964"

            vals = [dev, samples, avg_t, max_t, delta_txt, trend_txt]
            for col, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setTextAlignment(Qt.AlignCenter)
                if col == 5:
                    it.setForeground(QColor(trend_color))
                elif col == 4 and realloc_delta > 0:
                    it.setForeground(QColor("#ff5c5c"))
                self.trends_table.setItem(row, col, it)


class StoragePoolsCard(QFrame):
    """ZFS & Btrfs storage pools card for the Storage page."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MacCard")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)

        hdr = QLabel("🗄️ Pools ZFS / Btrfs")
        hdr.setObjectName("MacCardTitle")
        outer.addWidget(hdr)

        sep = QFrame()
        sep.setObjectName("CardSeparator")
        outer.addWidget(sep)

        self.hint_label = QLabel("Nenhum pool ZFS ou volume Btrfs detectado nesta NAS.")
        self.hint_label.setObjectName("CardHintLabel")
        outer.addWidget(self.hint_label)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Pool / Volume", "Tipo", "Capacidade", "Usado", "Saúde"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setVisible(False)
        outer.addWidget(self.table)

    def update_data(self, pools_data: Any) -> None:
        rows: List[tuple[str, str, str, str, str]] = []
        if isinstance(pools_data, list):
            for p in pools_data:
                if not isinstance(p, dict):
                    continue
                size_b = int(p.get("size_bytes") or 0)
                used_b = int(p.get("used_bytes") or 0)
                used_pct = float(p.get("used_percent") or 0.0)
                cap_str = _human_bytes_short(size_b) if size_b > 0 else "—"
                if size_b > 0:
                    used_str = f"{_human_bytes_short(used_b)} ({used_pct:.1f}%)"
                else:
                    used_str = str(p.get("detail") or "—")
                rows.append(
                    (
                        str(p.get("name", "—")),
                        str(p.get("engine", "Pool")),
                        cap_str,
                        used_str,
                        str(p.get("health", "UNKNOWN")),
                    )
                )
        elif isinstance(pools_data, dict):
            for z in pools_data.get("zfs") or []:
                rows.append(
                    (
                        str(z.get("name", "—")),
                        "ZFS",
                        _human_bytes_short(z.get("size_bytes", 0)),
                        f"{_human_bytes_short(z.get('used_bytes', 0))} ({float(z.get('percent', 0)):.1f}%)",
                        str(z.get("health", "UNKNOWN")),
                    )
                )
            for b in pools_data.get("btrfs") or []:
                rows.append(
                    (
                        str(b.get("name", "btrfs")),
                        f"Btrfs ({b.get('devices', 1)} disc.)",
                        "—",
                        str(b.get("used_text", "—")),
                        str(b.get("health", "ONLINE")),
                    )
                )

        if not rows:
            self.table.setVisible(False)
            self.hint_label.setVisible(True)
            return

        self.hint_label.setVisible(False)
        self.table.setVisible(True)
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for r_idx, tup in enumerate(rows):
            for c_idx, val in enumerate(tup):
                it = QTableWidgetItem(val)
                it.setTextAlignment(Qt.AlignCenter)
                if c_idx == 4:
                    ok = val.upper() in ("ONLINE", "HEALTHY", "OK")
                    it.setForeground(QColor("#1fa964" if ok else "#f5a623"))
                self.table.setItem(r_idx, c_idx, it)
        self.table.setMinimumHeight(min(200, 44 + 34 * len(rows)))
