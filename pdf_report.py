"""
pdf_report.py
=============

Extensible HTML builder and PDF renderer for NAS Monitor status reports.

Uses ``QPdfWriter`` at CSS reference DPI (96 DPI) with explicit A4 page layout,
millimeter margins, and ``pt`` typography so ``QTextDocument.print_()`` renders
crisp vector text and full-width tables consistently across Linux and Windows.

Extensibility & Auto-Discovery
------------------------------
1. **Section Registry (``register_pdf_section``):** new application modules can
   register a custom PDF section with title, display order, and renderer
   without editing the core template.
2. **Native Auto-Discovery:** when ``pdf_auto_include_new_sections`` is enabled
   (default ``True``), any newly added top-level data key in the NAS
   ``snapshot`` that does not yet have a custom renderer is automatically
   discovered, formatted (key-value grid or multi-column table), HTML-escaped,
   and appended to the PDF report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import html
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument

import paths


# Internal snapshot keys that carry transport/polling metadata rather than report sections
_METADATA_KEYS: Set[str] = {
    "last_update",
    "fetch_time_ms",
    "is_slow_refresh",
}


@dataclass
class ReportContext:
    """Shared context passed to every PDF section renderer."""

    snapshot: Dict[str, Any]
    host: str = "—"
    nas_online: bool = True
    generated_at: datetime = field(default_factory=datetime.now)
    config: Any = None
    alerts: List[str] = field(default_factory=list)
    auto_include_new_sections: bool = True


SectionRenderer = Callable[[ReportContext], str]


@dataclass
class ReportSection:
    """Declarative definition of a PDF report section."""

    section_id: str
    title: str
    order: int
    renderer: SectionRenderer
    consumed_keys: Tuple[str, ...] = ()
    core: bool = True


_SECTION_REGISTRY: Dict[str, ReportSection] = {}


def register_pdf_section(
    section_id: str,
    title: str,
    renderer: SectionRenderer,
    *,
    order: int = 150,
    consumed_keys: Sequence[str] = (),
    core: bool = False,
) -> None:
    """Register (or replace) a modular PDF section."""
    _SECTION_REGISTRY[section_id] = ReportSection(
        section_id=section_id,
        title=title,
        order=order,
        renderer=renderer,
        consumed_keys=tuple(consumed_keys),
        core=core,
    )


def unregister_pdf_section(section_id: str) -> None:
    """Remove a previously registered PDF section (mostly useful for tests/plugins)."""
    _SECTION_REGISTRY.pop(section_id, None)


def get_registered_sections() -> List[ReportSection]:
    """Return all registered PDF sections sorted by display order."""
    return sorted(_SECTION_REGISTRY.values(), key=lambda s: (s.order, s.section_id))


# ---------------------------------------------------------------------- #
# Formatting & Safe HTML Helpers
# ---------------------------------------------------------------------- #
def _esc(value: Any, default: str = "—") -> str:
    """Safely format and HTML-escape a value for report display."""
    if value is None:
        return default
    text = str(value).strip()
    if not text or text.lower() in ("none", "null"):
        return default
    return html.escape(text)


def _human_bytes(value: Optional[Union[float, int, str]]) -> str:
    """Format a byte count as a human-readable string (B/KB/MB/GB/TB)."""
    if value is None or value == "" or value == "-":
        return "—"
    try:
        val = float(value)
    except (ValueError, TypeError):
        return "—"
    if val < 0:
        return "—"
    if val == 0:
        return "0 B"
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(val) < step:
            return f"{val:.1f} {unit}"
        val /= step
    return f"{val:.1f} EB"


def _fmt_float(value: Any, decimals: int = 1, suffix: str = "", hide_zero: bool = False) -> str:
    """Format a numeric value with fixed decimals, or '—' if missing/zero."""
    if value is None or value == "":
        return "—"
    try:
        num = float(value)
    except (ValueError, TypeError):
        return "—"
    if hide_zero and num <= 0:
        return "—"
    return f"{num:.{decimals}f}{suffix}"


def _fmt_int(value: Any, suffix: str = "", hide_zero: bool = False) -> str:
    """Format an integer value, or '—' if missing/zero."""
    if value is None or value == "":
        return "—"
    try:
        num = int(float(value))
    except (ValueError, TypeError):
        return "—"
    if hide_zero and num <= 0:
        return "—"
    return f"{num}{suffix}"


def _humanize_key(key: str) -> str:
    """Convert snake_case / kebab-case keys into clean human-readable labels."""
    clean = str(key or "").replace("_", " ").replace("-", " ").strip()
    if not clean:
        return "Item"
    words = []
    acronyms = {"ip", "ipv4", "ipv6", "mac", "cpu", "ram", "ssd", "hdd", "vpn", "dns", "ups", "ssh", "url", "id", "kwh", "tdp", "gpu", "vm", "vms", "raid", "smart"}
    for token in clean.split():
        if token.lower() in acronyms:
            words.append(token.upper())
        else:
            words.append(token.capitalize())
    return " ".join(words)


def _format_dynamic_value(key: str, value: Any) -> str:
    """Format an arbitrary metric value intelligently based on its key and type."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    k = str(key or "").lower()
    if isinstance(value, (int, float)):
        if k.endswith("_bytes"):
            return _human_bytes(value)
        if k.endswith("_percent") or k.endswith("_pct"):
            return _percent_badge(float(value))
        if k.endswith("_watts") or k.endswith("_w"):
            return f"{float(value):.1f} W"
        if k.endswith("_kwh"):
            return f"{float(value):.2f} kWh"
        if k.endswith("_c") or k.endswith("_temp"):
            return f"{float(value):.1f} °C"
        if isinstance(value, float):
            return f"{value:.2f}".rstrip("0").rstrip(".")
        return str(value)
    if isinstance(value, dict):
        pairs = [
            f"{_humanize_key(sk)}: {_format_dynamic_value(sk, sv)}"
            for sk, sv in value.items()
            if sv not in (None, "", [])
        ]
        return "; ".join(pairs) if pairs else "—"
    if isinstance(value, (list, tuple)):
        items = [
            _format_dynamic_value(key, x) if isinstance(x, (dict, list, tuple)) else _esc(x)
            for x in value
            if x not in (None, "")
        ]
        return "; ".join(items) if items else "—"
    return _esc(value)


def _section_header(title: str) -> str:
    """Build a Qt-QTextDocument-safe section header bar with left accent stripe."""
    return (
        '<p style="margin-top: 5pt; margin-bottom: 2pt; font-size: 1pt;">&nbsp;</p>'
        '<table width="100%" cellspacing="0" cellpadding="3" '
        'style="border-collapse: collapse;">'
        "<tr>"
        '<td width="4" style="background-color: #0066cc;"></td>'
        '<td style="background-color: #eaf2fb; color: #0b4f8c; font-size: 9pt; font-weight: bold;">'
        f"&nbsp;{html.escape(title)}"
        "</td></tr></table>"
    )


def _kv_table(rows: Sequence[Tuple[str, str, str, str]]) -> str:
    """Build a 2-pair (4-column) full-width key-value table."""
    tr_parts: List[str] = []
    for idx, (k1, v1, k2, v2) in enumerate(rows):
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        tr_parts.append(
            f'<tr style="background-color: {bg};">'
            f'<td width="17%" style="color: #475569; font-weight: bold;">{html.escape(k1)}</td>'
            f'<td width="33%" style="color: #0f172a;">{v1}</td>'
            f'<td width="18%" style="color: #475569; font-weight: bold;">{html.escape(k2)}</td>'
            f'<td width="32%" style="color: #0f172a;">{v2}</td>'
            "</tr>"
        )
    return (
        '<table width="100%" cellspacing="0" cellpadding="3" border="1" '
        'style="border-collapse: collapse; border-color: #e2e8f0; border-style: solid; font-size: 8pt;">'
        + "".join(tr_parts)
        + "</table>"
    )


def _health_badge(health_raw: Any) -> str:
    """Render colored SMART health text."""
    text = str(health_raw or "Unknown").strip()
    upper = text.upper()
    if upper in ("PASSED", "OK"):
        return f'<span style="color: #15803d; font-weight: bold;">{html.escape(text)}</span>'
    if upper == "STANDBY":
        return '<span style="color: #0369a1; font-weight: bold;">Standby</span>'
    if upper in ("FAILED", "CRITICAL"):
        return f'<span style="color: #dc2626; font-weight: bold;">{html.escape(text)}</span>'
    return f'<span style="color: #b45309; font-weight: bold;">{html.escape(text)}</span>'


def _percent_badge(pct: float) -> str:
    """Render a percentage with severity color."""
    if pct >= 90:
        color = "#dc2626"
    elif pct >= 70:
        color = "#b45309"
    else:
        color = "#15803d"
    return f'<span style="color: {color}; font-weight: bold;">{pct:.1f}%</span>'


# ---------------------------------------------------------------------- #
# Built-in Section Renderers
# ---------------------------------------------------------------------- #
def _render_alerts_section(ctx: ReportContext) -> str:
    alerts = [str(a).strip() for a in (ctx.alerts or []) if str(a).strip()]
    if not alerts:
        return ""
    rows = []
    for idx, msg in enumerate(alerts):
        bg = "#fffbeb" if idx % 2 == 0 else "#fef3c7"
        color = "#b91c1c" if ("CRÍTICO" in msg.upper() or "FAILED" in msg.upper()) else "#92400e"
        rows.append(
            f'<tr style="background-color: {bg};">'
            f'<td style="color: {color}; font-weight: bold;">• {html.escape(msg)}</td>'
            "</tr>"
        )
    return (
        _section_header("Alertas Ativos")
        + '<table width="100%" cellspacing="0" cellpadding="3" border="1" '
        'style="border-collapse: collapse; border-color: #f59e0b; border-style: solid; font-size: 8pt;">'
        + "".join(rows)
        + "</table>"
    )


def _render_system_section(ctx: ReportContext) -> str:
    system = ctx.snapshot.get("system") or {}
    table = _kv_table([
        ("Hostname:", _esc(system.get("hostname")), "Sistema Op.:", _esc(system.get("os_name"))),
        ("Kernel:", _esc(system.get("kernel")), "Uptime:", _esc(system.get("uptime_human"))),
        ("Fabricante:", _esc(system.get("manufacturer")), "Placa-Mãe:", _esc(system.get("motherboard_model"))),
    ])
    return _section_header("Sistema") + table


def _render_cpu_section(ctx: ReportContext) -> str:
    cpu = ctx.snapshot.get("cpu") or {}
    cores = cpu.get("cores") or cpu.get("cores_physical") or 0
    threads = cpu.get("threads") or cpu.get("cores_logical") or cores
    cores_str = f"{cores} / {threads}" if (cores or threads) else "—"
    cpu_freq = cpu.get("frequency_mhz") or cpu.get("freq")
    table = _kv_table([
        ("Modelo:", _esc(cpu.get("model")), "Núcleos/Threads:", _esc(cores_str)),
        ("Uso Atual:", _fmt_float(cpu.get("usage_percent"), 1, "%"), "Temperatura:", _fmt_float(cpu.get("temperature_c"), 1, " °C", hide_zero=True)),
        ("Load Average:", _esc(cpu.get("load_average")), "Frequência:", _fmt_float(cpu_freq, 0, " MHz", hide_zero=True)),
    ])
    return _section_header("CPU") + table


def _render_ram_section(ctx: ReportContext) -> str:
    ram = ctx.snapshot.get("ram") or {}
    swap_total = ram.get("swap_total_bytes") or 0
    swap_used = ram.get("swap_used_bytes") or 0
    swap_str = f"{_human_bytes(swap_used)} / {_human_bytes(swap_total)}" if swap_total else "Desativado"
    ram_pct = float(ram.get("percent") or 0.0)
    table = _kv_table([
        ("Total:", _human_bytes(ram.get("total_bytes")), "Utilizada:", f"{_human_bytes(ram.get('used_bytes'))} ({_percent_badge(ram_pct)})"),
        ("Livre:", _human_bytes(ram.get("free_bytes")), "Cache / Buffers:", f"{_human_bytes(ram.get('cached_bytes'))} / {_human_bytes(ram.get('buffers_bytes'))}"),
        ("Swap:", html.escape(swap_str), "Disponível:", _human_bytes(ram.get("available_bytes")) if ram.get("available_bytes") is not None else _human_bytes(ram.get("free_bytes"))),
    ])
    return _section_header("Memória RAM") + table


def _render_network_section(ctx: ReportContext) -> str:
    network = ctx.snapshot.get("network") or {}
    mac_val = network.get("mac_address") or network.get("mac")
    speed_val = _fmt_int(network.get("speed_mbps"), " Mbps", hide_zero=True)
    down_human = network.get("download_human")
    up_human = network.get("upload_human")
    down = network.get("download_mbs", network.get("download_mbps"))
    up = network.get("upload_mbs", network.get("upload_mbps"))
    net_rows: List[Tuple[str, str, str, str]] = [
        ("Interface:", _esc(network.get("interface")), "IP IPv4:", _esc(network.get("ip"))),
        ("MAC:", _esc(mac_val), "Velocidade Link:", html.escape(speed_val)),
    ]
    if down_human or up_human or down is not None or up is not None:
        net_rows.append((
            "Download:", _esc(down_human) if down_human else _fmt_float(down or 0.0, 2, " MB/s"),
            "Upload:", _esc(up_human) if up_human else _fmt_float(up or 0.0, 2, " MB/s"),
        ))
    rx_h = network.get("rx_human") or (_human_bytes(network.get("rx_bytes")) if network.get("rx_bytes") is not None else "")
    tx_h = network.get("tx_human") or (_human_bytes(network.get("tx_bytes")) if network.get("tx_bytes") is not None else "")
    if rx_h or tx_h:
        net_rows.append((
            "Total Download (sessão):", _esc(rx_h),
            "Total Upload (sessão):", _esc(tx_h),
        ))
    return _section_header("Rede") + _kv_table(net_rows)


def _render_power_section(ctx: ReportContext) -> str:
    power = ctx.snapshot.get("power") or {}
    if not power:
        return ""

    cost_kwh = 0.85
    currency = "R$"
    offset_w = 0.0
    if ctx.config is not None:
        try:
            cost_kwh = max(0.0, float(getattr(ctx.config, "energy_cost_kwh", 0.85)))
        except (ValueError, TypeError):
            cost_kwh = 0.85
        cur = str(getattr(ctx.config, "energy_currency", "R$") or "R$").strip()
        currency = cur[:6] or "R$"
        try:
            offset_w = float(getattr(ctx.config, "power_offset_watts", 0.0))
        except (ValueError, TypeError):
            offset_w = 0.0

    p_mode = str(power.get("mode", "estimated"))
    raw_watts = float(power.get("total_watts", 0.0) or 0.0)
    total_w = max(1.0, round(raw_watts + offset_w, 1)) if raw_watts > 0 else 0.0
    p_prefix = "" if p_mode == "measured" else "~"
    p_src = _esc(power.get("source_label"), default="Consumo aproximado")

    daily_kwh = (total_w * 24.0) / 1000.0
    monthly_kwh = (total_w * 24.0 * 30.0) / 1000.0
    monthly_cost = monthly_kwh * cost_kwh

    cpu_w = float(power.get("cpu_watts", 0.0) or 0.0)
    disks_w = float(power.get("disks_watts", 0.0) or 0.0)
    base_w = float(power.get("base_watts", 0.0) or 0.0)
    if p_mode == "measured":
        breakdown = f"Sensor: {_esc(power.get('sensor_name'))}"
        if cpu_w > 0:
            breakdown = f"Total medido · CPU {cpu_w:.1f} W"
    else:
        breakdown = f"CPU {cpu_w:.1f} W · Discos {disks_w:.1f} W · Base {base_w:.1f} W"
        if offset_w != 0.0:
            sign = "+" if offset_w > 0 else ""
            breakdown += f" · Ajuste {sign}{offset_w:.1f} W"

    cost_str = f"{monthly_cost:.2f}".replace(".", ",")
    rate_str = f"{cost_kwh:.2f}".replace(".", ",")
    cost_display = html.escape(f"{currency} {cost_str}/mês ({currency} {rate_str}/kWh)")

    watts_color = "#15803d" if p_mode == "measured" else ("#0369a1" if p_mode == "hybrid" else "#b45309")
    watts_html = f'<span style="color: {watts_color}; font-weight: bold;">{p_prefix}{total_w:.1f} W</span>'

    table = _kv_table([
        ("Potência Atual:", watts_html, "Origem:", p_src),
        ("Detalhamento:", html.escape(breakdown), "Consumo Diário:", f"{daily_kwh:.2f} kWh/dia"),
        ("Consumo Mensal:", f"{monthly_kwh:.1f} kWh/mês (24/7)", "Custo Mensal Est.:", cost_display),
    ])
    return _section_header("Consumo de Energia") + table


def _render_raid_section(ctx: ReportContext) -> str:
    raid = ctx.snapshot.get("raid") or {}
    if raid.get("configured"):
        sync = raid.get("sync_percent")
        sync_str = f"{float(sync):.1f}%" if sync is not None else "100% (Sincronizado)"
        raid_devices = raid.get("devices") or raid.get("devices_count") or raid.get("disks")
        if isinstance(raid_devices, (list, tuple)):
            raid_devices_str = html.escape(", ".join(str(x) for x in raid_devices)) or "—"
        else:
            raid_devices_str = _esc(raid_devices)
        table = _kv_table([
            ("Nível RAID:", _esc(raid.get("level") or raid.get("type")), "Status:", _esc(raid.get("status"))),
            ("Saúde:", _esc(raid.get("health")), "Sincronização:", html.escape(sync_str)),
            ("Discos:", raid_devices_str, "", ""),
        ])
    else:
        raid_status = _esc(raid.get("status"), default="Sem RAID configurado")
        table = (
            '<table width="100%" cellspacing="0" cellpadding="3" border="1" '
            'style="border-collapse: collapse; border-color: #e2e8f0; border-style: solid; font-size: 8pt;">'
            f'<tr><td style="color: #64748b;">Status: <strong style="color: #334155;">{raid_status}</strong></td></tr>'
            "</table>"
        )
    return _section_header("RAID") + table


def _render_disks_section(ctx: ReportContext) -> str:
    disks = ctx.snapshot.get("disks") or []
    disk_rows_html: List[str] = []
    for idx, d in enumerate(disks):
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        size_b = d.get("size_bytes") or 0
        used_b = d.get("used_bytes") or 0
        free_b = d.get("free_bytes") or 0
        usage_cell = _percent_badge((used_b / size_b) * 100.0) if (size_b > 0 and used_b > 0) else "—"
        disk_rows_html.append(
            f'<tr style="background-color: {bg};">'
            f"<td>{_esc(d.get('device'))}</td>"
            f'<td align="center">{_esc(d.get("type"))}</td>'
            f"<td>{_esc(d.get('model'))}</td>"
            f'<td align="right">{_human_bytes(size_b)}</td>'
            f'<td align="right">{_human_bytes(used_b)}</td>'
            f'<td align="right">{_human_bytes(free_b)}</td>'
            f'<td align="center">{usage_cell}</td>'
            "</tr>"
        )
    if not disk_rows_html:
        disk_rows_html.append(
            '<tr><td colspan="7" align="center" class="muted">Nenhum disco detectado</td></tr>'
        )
    table = (
        '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="13%">Dispositivo</th>'
        '<th align="center" width="8%">Tipo</th>'
        '<th align="left" width="33%">Modelo</th>'
        '<th align="right" width="12%">Capacidade</th>'
        '<th align="right" width="12%">Utilizado</th>'
        '<th align="right" width="12%">Livre</th>'
        '<th align="center" width="10%">Uso</th>'
        "</tr></thead><tbody>"
        + "".join(disk_rows_html)
        + "</tbody></table>"
    )
    return _section_header("Discos Físicos") + table


def _render_filesystems_section(ctx: ReportContext) -> str:
    filesystems = ctx.snapshot.get("filesystems") or ctx.snapshot.get("filesystem") or []
    if not filesystems:
        return ""
    fs_rows_html: List[str] = []
    for idx, fs in enumerate(filesystems):
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        pct = float(fs.get("percent") or 0.0)
        fs_rows_html.append(
            f'<tr style="background-color: {bg};">'
            f"<td>{_esc(fs.get('mount') or fs.get('filesystem'))}</td>"
            f'<td align="center">{_esc(fs.get("type"))}</td>'
            f'<td align="right">{_human_bytes(fs.get("size_bytes"))}</td>'
            f'<td align="right">{_human_bytes(fs.get("used_bytes"))}</td>'
            f'<td align="right">{_human_bytes(fs.get("free_bytes"))}</td>'
            f'<td align="center">{_percent_badge(pct)}</td>'
            "</tr>"
        )
    return (
        _section_header("Sistemas de Arquivos (Filesystems)")
        + '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="34%">Montagem</th>'
        '<th align="center" width="12%">Tipo</th>'
        '<th align="right" width="14%">Capacidade</th>'
        '<th align="right" width="14%">Utilizado</th>'
        '<th align="right" width="14%">Livre</th>'
        '<th align="center" width="12%">Uso</th>'
        "</tr></thead><tbody>"
        + "".join(fs_rows_html)
        + "</tbody></table>"
    )


def _render_smart_section(ctx: ReportContext) -> str:
    disks = ctx.snapshot.get("disks") or []
    smart_rows_html: List[str] = []
    diag_notes: List[str] = []
    for idx, d in enumerate(disks):
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        health_raw = str(d.get("health") or "Unknown")
        status_lvl = str(d.get("status_level") or "").lower()
        temp_val = d.get("temperature_c") or 0
        hours_val = d.get("power_on_hours") or 0
        cycles_raw = d.get("power_cycle_count")
        no_smart_data = (
            health_raw.upper() in ("UNKNOWN", "STANDBY")
            and not temp_val
            and not hours_val
            and str(cycles_raw or "—") in ("—", "-", "", "None", "N/A")
        )
        realloc_str = "—" if no_smart_data else _esc(d.get("reallocated_sectors"), default="0")
        pending_str = "—" if no_smart_data else _esc(d.get("pending_sectors"), default="0")
        ata_err = int(d.get("ata_error_count") or 0)
        crc_err = int(d.get("udma_crc_errors") or 0)
        kio_err = int(d.get("kernel_io_errors") or 0)
        rep_unc = int(d.get("reported_uncorrect") or 0)
        fault_tag = " (Fault)" if d.get("smart_device_fault") else ""
        err_cell = "—" if no_smart_data else f"{ata_err}{fault_tag} / {crc_err} / {kio_err}"
        if rep_unc > 0:
            err_cell += f" (Unc:{rep_unc})"

        # Use real status_level so silent failures (Device Fault / ATA / I/O) never render green PASSED
        if status_lvl == "red":
            status_lbl = _esc(d.get("status_smart"), default="CRÍTICO")
            health_badge = f'<span style="color: #b91c1c; font-weight: bold;">{status_lbl}</span>'
        elif status_lvl == "yellow":
            status_lbl = _esc(d.get("status_smart"), default="ATENÇÃO")
            health_badge = f'<span style="color: #b45309; font-weight: bold;">{status_lbl}</span>'
        else:
            health_badge = _health_badge(health_raw)

        life_short = _esc(d.get("estimated_life_short") or d.get("ssd_life_remaining"))
        age_cell = _esc(d.get("age_human")) if d.get("age_human") else _fmt_int(hours_val, " h", hide_zero=True)

        if status_lvl in ("red", "yellow") and d.get("status_reason"):
            diag_notes.append(f"<b>{_esc(d.get('device'))}:</b> {_esc(d.get('status_reason'))}")

        smart_rows_html.append(
            f'<tr style="background-color: {bg};">'
            f"<td>{_esc(d.get('device'))}</td>"
            f'<td align="center">{health_badge}</td>'
            f'<td align="center">{_fmt_int(temp_val, " °C", hide_zero=True)}</td>'
            f'<td align="center">{age_cell}</td>'
            f'<td align="center">{life_short}</td>'
            f'<td align="center">{realloc_str} / {pending_str}</td>'
            f'<td align="center">{err_cell}</td>'
            "</tr>"
        )
    if not smart_rows_html:
        smart_rows_html.append(
            '<tr><td colspan="7" align="center" class="muted">Sem dados SMART disponíveis</td></tr>'
        )
    table = (
        '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="11%">Dispositivo</th>'
        '<th align="center" width="17%">Diagnóstico</th>'
        '<th align="center" width="8%">Temp.</th>'
        '<th align="center" width="17%">Idade / Uso</th>'
        '<th align="center" width="15%">Vida Estimada</th>'
        '<th align="center" width="12%">Realoc. / Pend.</th>'
        '<th align="center" width="20%">ATA / CRC / I/O</th>'
        "</tr></thead><tbody>"
        + "".join(smart_rows_html)
        + "</tbody></table>"
    )
    notes_html = ""
    if diag_notes:
        notes_html = (
            '<p style="margin: 3pt 0 2pt 0; font-size: 7.5pt; color: #7f1d1d;">'
            + "<br/>".join(diag_notes)
            + "</p>"
        )
    return _section_header("SMART — Diagnóstico de Discos & Vida Útil") + table + notes_html


def _render_storage_health_section(ctx: ReportContext) -> str:
    sh = ctx.snapshot.get("storage_health") or {}
    if not isinstance(sh, dict):
        return ""
    kerrs = sh.get("kernel_io_errors") or []
    missing = sh.get("missing_mounts") or []
    failed_fsck = sh.get("failed_fsck_units") or []
    ro_unexpected = [r for r in (sh.get("readonly_mounts") or []) if not r.get("intentional", False)]
    if not (kerrs or missing or failed_fsck or ro_unexpected):
        return ""

    rows_html: List[str] = []
    for k in kerrs:
        kinds = ", ".join(k.get("kinds") or [])
        rows_html.append(
            f'<tr><td>Kernel I/O ({_esc(k.get("device"))})</td>'
            f'<td style="color:#b91c1c; font-weight:bold;">{_esc(k.get("count"))} erro(s)</td>'
            f'<td>{_esc(kinds or k.get("sample"))}</td></tr>'
        )
    for m in missing:
        rows_html.append(
            f'<tr><td>Montagem Ausente</td>'
            f'<td style="color:#b91c1c; font-weight:bold;">Não montado</td>'
            f'<td>{_esc(m.get("mount"))} ({_esc(m.get("fstype"))})</td></tr>'
        )
    for u in failed_fsck:
        rows_html.append(
            f'<tr><td>Systemd fsck/mount</td>'
            f'<td style="color:#b91c1c; font-weight:bold;">Falha no boot</td>'
            f'<td>{_esc(u)}</td></tr>'
        )
    for ro in ro_unexpected:
        rows_html.append(
            f'<tr><td>Filesystem Somente-Leitura</td>'
            f'<td style="color:#b91c1c; font-weight:bold;">Remontado RO</td>'
            f'<td>{_esc(ro.get("mount"))} ({_esc(ro.get("device"))})</td></tr>'
        )
    return (
        _section_header("Saúde de Armazenamento & Kernel (dmesg / fstab)")
        + '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #fef2f2;">'
        '<th align="left" width="28%">Origem</th>'
        '<th align="left" width="20%">Estado</th>'
        '<th align="left" width="52%">Detalhes</th>'
        "</tr></thead><tbody>"
        + "".join(rows_html)
        + "</tbody></table>"
    )


def _render_storage_pools_section(ctx: ReportContext) -> str:
    pools = ctx.snapshot.get("storage_pools") or []
    if not pools:
        return ""
    rows_html: List[str] = []
    for idx, p in enumerate(pools):
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        health = str(p.get("health") or "UNKNOWN").upper()
        hcolor = "#15803d" if health in ("ONLINE", "HEALTHY", "OK") else "#b91c1c"
        rows_html.append(
            f'<tr style="background-color: {bg};">'
            f"<td>{_esc(p.get('engine'))}</td>"
            f"<td>{_esc(p.get('name'))}</td>"
            f'<td align="center" style="color:{hcolor}; font-weight:bold;">{_esc(health)}</td>'
            f'<td align="right">{_human_bytes(p.get("size_bytes"))}</td>'
            f'<td align="right">{_human_bytes(p.get("used_bytes"))}</td>'
            f'<td>{_esc(p.get("detail"))}</td>'
            "</tr>"
        )
    return (
        _section_header("Storage Pools (ZFS / Btrfs)")
        + '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="10%">Motor</th>'
        '<th align="left" width="20%">Pool</th>'
        '<th align="center" width="14%">Saúde</th>'
        '<th align="right" width="14%">Capacidade</th>'
        '<th align="right" width="14%">Usado</th>'
        '<th align="left" width="28%">Detalhes</th>'
        "</tr></thead><tbody>"
        + "".join(rows_html)
        + "</tbody></table>"
    )


def _render_docker_section(ctx: ReportContext) -> str:
    docker = ctx.snapshot.get("docker") or {}
    containers = docker.get("containers") or []
    docker_rows_html: List[str] = []
    for idx, c in enumerate(containers):
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        running = bool(c.get("running", False))
        st_color = "#15803d" if running else "#64748b"
        docker_rows_html.append(
            f'<tr style="background-color: {bg};">'
            f"<td>{_esc(c.get('name'))}</td>"
            f'<td style="color: {st_color}; font-weight: bold;">{_esc(c.get("status"))}</td>'
            f"<td>{_esc(c.get('image'))}</td>"
            f'<td align="center">{_esc(c.get("cpu"))}</td>'
            f'<td align="center">{_esc(c.get("ram"))}</td>'
            "</tr>"
        )
    if not docker_rows_html:
        empty_msg = (
            "Nenhum container Docker em execução ou criado"
            if docker.get("installed")
            else "Nenhum container Docker detectado"
        )
        docker_rows_html.append(
            f'<tr><td colspan="5" align="center" class="muted">{empty_msg}</td></tr>'
        )
    table = (
        '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="22%">Container</th>'
        '<th align="left" width="22%">Status</th>'
        '<th align="left" width="32%">Imagem</th>'
        '<th align="center" width="12%">CPU</th>'
        '<th align="center" width="12%">RAM</th>'
        "</tr></thead><tbody>"
        + "".join(docker_rows_html)
        + "</tbody></table>"
    )
    return _section_header("Docker Containers") + table


def _render_torrent_section(ctx: ReportContext) -> str:
    torrent = ctx.snapshot.get("torrent") or {}
    if not (torrent and torrent.get("service")):
        return ""
    t_status = str(torrent.get("status") or "Inativo")
    t_active = t_status.lower() in ("ativo", "running", "online", "ok")
    t_color = "#15803d" if t_active else "#64748b"
    down_s = _esc(torrent.get("download_speed_human"), default="0 B/s")
    up_s = _esc(torrent.get("upload_speed_human"), default="0 B/s")
    t_rows: List[Tuple[str, str, str, str]] = [
        ("Serviço:", _esc(torrent.get("service")), "Status:", f'<span style="color: {t_color}; font-weight: bold;">{html.escape(t_status)}</span>'),
        ("Downloads / Uploads:", f"{_esc(torrent.get('active_downloads'), '0')} / {_esc(torrent.get('active_uploads'), '0')}", "Velocidade:", f"↓ {down_s}  |  ↑ {up_s}"),
    ]
    sess_dl = torrent.get("session_download_human")
    sess_ul = torrent.get("session_upload_human")
    if sess_dl or sess_ul:
        t_rows.append((
            "Total Download (sessão):", _esc(sess_dl),
            "Total Upload (sessão):", _esc(sess_ul),
        ))
    return _section_header("Torrent") + _kv_table(t_rows)


def _render_services_section(ctx: ReportContext) -> str:
    services = ctx.snapshot.get("services") or {}
    ordered_services = sorted(services.items(), key=lambda kv: (not kv[1], kv[0].lower()))
    service_rows_html: List[str] = []
    if ordered_services:
        half = (len(ordered_services) + 1) // 2
        left_col = ordered_services[:half]
        right_col = ordered_services[half:]
        for idx in range(half):
            bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
            l_name, l_active = left_col[idx]
            l_badge = (
                '<span style="color: #15803d; font-weight: bold;">● Ativo</span>'
                if l_active
                else '<span style="color: #94a3b8;">● Inativo</span>'
            )
            if idx < len(right_col):
                r_name, r_active = right_col[idx]
                r_name_html = html.escape(r_name)
                r_badge = (
                    '<span style="color: #15803d; font-weight: bold;">● Ativo</span>'
                    if r_active
                    else '<span style="color: #94a3b8;">● Inativo</span>'
                )
            else:
                r_name_html = "&nbsp;"
                r_badge = "&nbsp;"
            service_rows_html.append(
                f'<tr style="background-color: {bg};">'
                f"<td>{html.escape(l_name)}</td>"
                f'<td align="center">{l_badge}</td>'
                f"<td>{r_name_html}</td>"
                f'<td align="center">{r_badge}</td>'
                "</tr>"
            )
    else:
        service_rows_html.append(
            '<tr><td colspan="4" align="center" class="muted">Nenhum serviço monitorado</td></tr>'
        )
    table = (
        '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="33%">Serviço</th>'
        '<th align="center" width="17%">Status</th>'
        '<th align="left" width="33%">Serviço</th>'
        '<th align="center" width="17%">Status</th>'
        "</tr></thead><tbody>"
        + "".join(service_rows_html)
        + "</tbody></table>"
    )
    return _section_header("Serviços Monitorados") + table


def _render_sensors_section(ctx: ReportContext) -> str:
    sensors = ctx.snapshot.get("sensors") or {}
    if not sensors or not sensors.get("available"):
        return ""
    readings = sensors.get("readings") or {}
    if not isinstance(readings, dict) or not readings:
        return ""
    rows_html: List[str] = []
    idx = 0
    for chip, metrics in readings.items():
        if not isinstance(metrics, dict):
            continue
        for label, val in metrics.items():
            bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
            idx += 1
            rows_html.append(
                f'<tr style="background-color: {bg};">'
                f"<td>{_esc(chip)}</td>"
                f"<td>{_esc(label)}</td>"
                f"<td>{_esc(val)}</td>"
                "</tr>"
            )
    if not rows_html:
        return ""
    table = (
        '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
        '<thead><tr style="background-color: #f1f5f9;">'
        '<th align="left" width="30%">Chip / Adaptador</th>'
        '<th align="left" width="28%">Sensor</th>'
        '<th align="left" width="42%">Leitura</th>'
        "</tr></thead><tbody>"
        + "".join(rows_html)
        + "</tbody></table>"
    )
    return _section_header("Sensores de Hardware") + table


# ---------------------------------------------------------------------- #
# Native Auto-Discovery Renderer for Future Snapshot Sections
# ---------------------------------------------------------------------- #
def _render_dynamic_section(key: str, data: Any) -> str:
    """Automatically render any newly introduced snapshot section into clean HTML."""
    if data is None or data == "" or data == [] or data == {}:
        return ""

    # Skip stub objects explicitly marked as unavailable/not installed
    if isinstance(data, dict):
        if data.get("available") is False or data.get("installed") is False:
            return ""
        meaningful = {
            k: v for k, v in data.items()
            if not str(k).startswith("_") and v not in (None, "", [], {})
        }
        if not meaningful:
            return ""

        items = list(meaningful.items())
        kv_rows: List[Tuple[str, str, str, str]] = []
        for i in range(0, len(items), 2):
            k1, v1 = items[i]
            lbl1 = f"{_humanize_key(k1)}:"
            val1 = _format_dynamic_value(k1, v1)
            if i + 1 < len(items):
                k2, v2 = items[i + 1]
                lbl2 = f"{_humanize_key(k2)}:"
                val2 = _format_dynamic_value(k2, v2)
            else:
                lbl2, val2 = "", ""
            kv_rows.append((lbl1, val1, lbl2, val2))
        return _section_header(_humanize_key(key)) + _kv_table(kv_rows)

    if isinstance(data, list):
        if all(isinstance(row, dict) for row in data):
            cols: List[str] = []
            for row in data:
                for ck in row.keys():
                    if not str(ck).startswith("_") and ck not in cols:
                        cols.append(ck)
            cols = cols[:8]  # Keep A4 table readable
            if not cols:
                return ""
            header_cells = "".join(
                f'<th align="left">{html.escape(_humanize_key(c))}</th>' for c in cols
            )
            body_rows: List[str] = []
            for idx, row in enumerate(data):
                bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
                cells = "".join(
                    f"<td>{_format_dynamic_value(c, row.get(c))}</td>" for c in cols
                )
                body_rows.append(f'<tr style="background-color: {bg};">{cells}</tr>')
            table = (
                '<table width="100%" cellspacing="0" cellpadding="3" border="1" class="data-table">'
                f'<thead><tr style="background-color: #f1f5f9;">{header_cells}</tr></thead>'
                f"<tbody>{''.join(body_rows)}</tbody></table>"
            )
            return _section_header(_humanize_key(key)) + table

        formatted = ", ".join(_esc(item) for item in data if item not in (None, ""))
        if not formatted:
            return ""
        return _section_header(_humanize_key(key)) + _kv_table([("Itens:", formatted, "", "")])

    return _section_header(_humanize_key(key)) + _kv_table([
        ("Valor:", _format_dynamic_value(key, data), "", "")
    ])


def _render_unregistered_snapshot_sections(ctx: ReportContext, consumed_keys: Set[str]) -> List[str]:
    """Discover and render any snapshot keys not already handled by registered sections."""
    blocks: List[str] = []
    for key, value in ctx.snapshot.items():
        if key in _METADATA_KEYS or key in consumed_keys or str(key).startswith("_"):
            continue
        rendered = _render_dynamic_section(str(key), value)
        if rendered:
            blocks.append(rendered)
    return blocks


# Register default built-in sections
def _register_builtin_sections() -> None:
    register_pdf_section("alerts", "Alertas Ativos", _render_alerts_section, order=5, core=True)
    register_pdf_section("system", "Sistema", _render_system_section, order=10, consumed_keys=("system",), core=True)
    register_pdf_section("cpu", "CPU", _render_cpu_section, order=20, consumed_keys=("cpu",), core=True)
    register_pdf_section("ram", "Memória RAM", _render_ram_section, order=30, consumed_keys=("ram",), core=True)
    register_pdf_section("network", "Rede", _render_network_section, order=40, consumed_keys=("network",), core=True)
    register_pdf_section("power", "Consumo de Energia", _render_power_section, order=45, consumed_keys=("power",), core=True)
    register_pdf_section("raid", "RAID", _render_raid_section, order=50, consumed_keys=("raid",), core=True)
    register_pdf_section("storage_pools", "Storage Pools (ZFS / Btrfs)", _render_storage_pools_section, order=55, consumed_keys=("storage_pools",), core=True)
    register_pdf_section("disks", "Discos Físicos", _render_disks_section, order=60, consumed_keys=("disks",), core=True)
    register_pdf_section(
        "filesystems",
        "Sistemas de Arquivos",
        _render_filesystems_section,
        order=70,
        consumed_keys=("filesystems", "filesystem"),
        core=True,
    )
    register_pdf_section("smart", "SMART — Diagnóstico de Discos", _render_smart_section, order=80, consumed_keys=("disks",), core=True)
    register_pdf_section("storage_health", "Saúde de Armazenamento & Kernel", _render_storage_health_section, order=85, consumed_keys=("storage_health",), core=True)
    register_pdf_section("docker", "Docker Containers", _render_docker_section, order=90, consumed_keys=("docker",), core=True)
    register_pdf_section("torrent", "Torrent", _render_torrent_section, order=100, consumed_keys=("torrent",), core=True)
    register_pdf_section("services", "Serviços Monitorados", _render_services_section, order=110, consumed_keys=("services",), core=True)
    register_pdf_section("sensors", "Sensores de Hardware", _render_sensors_section, order=120, consumed_keys=("sensors",), core=False)


_register_builtin_sections()


# ---------------------------------------------------------------------- #
# Public API
# ---------------------------------------------------------------------- #
def build_report_html(
    snapshot: Dict[str, Any],
    *,
    host: str = "—",
    nas_online: bool = True,
    generated_at: Optional[datetime] = None,
    config: Any = None,
    alerts: Optional[Sequence[str]] = None,
    auto_include_new_sections: Optional[bool] = None,
) -> str:
    """Generate clean, Qt-compatible HTML for the NAS Monitor PDF report."""
    now = generated_at or datetime.now()
    if auto_include_new_sections is None:
        auto_include = bool(getattr(config, "pdf_auto_include_new_sections", True)) if config is not None else True
    else:
        auto_include = bool(auto_include_new_sections)

    ctx = ReportContext(
        snapshot=snapshot or {},
        host=host,
        nas_online=nas_online,
        generated_at=now,
        config=config,
        alerts=list(alerts or []),
        auto_include_new_sections=auto_include,
    )

    rendered_blocks: List[str] = []
    consumed_keys: Set[str] = set()

    for section in get_registered_sections():
        consumed_keys.update(section.consumed_keys)
        if not section.core and not auto_include:
            continue
        block = section.renderer(ctx)
        if block:
            rendered_blocks.append(block)

    if auto_include:
        rendered_blocks.extend(_render_unregistered_snapshot_sections(ctx, consumed_keys))

    status_text = "Online" if nas_online else "Offline"
    title_str = html.escape(f"{paths.APP_NAME} v{paths.APP_VERSION} — Relatório de Status")
    sections_html = "\n\n    ".join(rendered_blocks)

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    body {{
        font-family: "Inter", "Segoe UI", "DejaVu Sans", Arial, Helvetica, sans-serif;
        font-size: 8pt;
        color: #1e293b;
        margin: 0;
        padding: 0;
    }}
    .data-table {{
        border-collapse: collapse;
        border-color: #cbd5e1;
        border-style: solid;
        font-size: 8pt;
    }}
    th {{
        color: #334155;
        font-weight: bold;
    }}
    td {{
        color: #0f172a;
    }}
    .muted {{
        color: #64748b;
        font-style: italic;
    }}
</style>
</head>
<body>
    <table width="100%" cellspacing="0" cellpadding="8" style="border-collapse: collapse;">
        <tr>
            <td style="background-color: #0f2942; color: #ffffff;">
                <p style="font-size: 13pt; font-weight: bold; color: #ffffff; margin: 0 0 3pt 0;">{title_str}</p>
                <p style="font-size: 8pt; color: #cbd5e1; margin: 0;">
                    Data: <strong style="color: #ffffff;">{now.strftime('%d/%m/%Y')}</strong>
                    &nbsp;&nbsp;|&nbsp;&nbsp;
                    Hora: <strong style="color: #ffffff;">{now.strftime('%H:%M:%S')}</strong>
                    &nbsp;&nbsp;|&nbsp;&nbsp;
                    Servidor: <strong style="color: #ffffff;">{_esc(host)}</strong>
                    &nbsp;&nbsp;|&nbsp;&nbsp;
                    Status: <strong style="color: {'#4ade80' if nas_online else '#f87171'};">{status_text}</strong>
                </p>
            </td>
        </tr>
    </table>

    {sections_html}

    <p style="font-size: 7pt; color: #94a3b8; text-align: right; margin-top: 6pt;">
        Gerado automaticamente por {html.escape(paths.APP_NAME)} v{html.escape(paths.APP_VERSION)} em {now.strftime('%d/%m/%Y %H:%M:%S')}
    </p>
</body>
</html>
"""


def export_report_pdf(
    output_path: Union[str, Path],
    snapshot: Dict[str, Any],
    *,
    host: str = "—",
    nas_online: bool = True,
    generated_at: Optional[datetime] = None,
    config: Any = None,
    alerts: Optional[Sequence[str]] = None,
    auto_include_new_sections: Optional[bool] = None,
) -> Path:
    """Render the NAS Monitor status snapshot into an A4 PDF file."""
    target = Path(output_path)
    if target.suffix.lower() != ".pdf":
        target = target.with_suffix(".pdf")
    target.parent.mkdir(parents=True, exist_ok=True)

    report_html = build_report_html(
        snapshot,
        host=host,
        nas_online=nas_online,
        generated_at=generated_at,
        config=config,
        alerts=alerts,
        auto_include_new_sections=auto_include_new_sections,
    )

    writer = QPdfWriter(str(target))
    writer.setResolution(96)
    page_layout = QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4),
        QPageLayout.Orientation.Portrait,
        QMarginsF(10.0, 10.0, 10.0, 10.0),
        QPageLayout.Unit.Millimeter,
    )
    writer.setPageLayout(page_layout)
    writer.setCreator(f"{paths.APP_NAME} v{paths.APP_VERSION}")
    writer.setTitle(f"{paths.APP_NAME} - Relatório de Status ({host})")

    doc = QTextDocument()
    doc.setDefaultFont(QFont("DejaVu Sans", 8))
    doc.setDocumentMargin(0)
    paint_rect = writer.pageLayout().paintRectPixels(writer.resolution())
    doc.setPageSize(QSizeF(paint_rect.width(), paint_rect.height()))
    doc.setHtml(report_html)
    doc.print_(writer)
    return target
