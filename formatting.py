"""
formatting.py
=============

Single source of truth for byte, speed, and duration formatting across
NAS Monitor (collectors, dashboard UI, history charts, and PDF reports).
"""

from __future__ import annotations

from typing import List


def format_bytes(num_bytes: float, decimals: int = 1) -> str:
    """Format a byte count using binary IEC scale (B, KB, MB, GB, TB, PB)."""
    try:
        n = float(num_bytes or 0)
    except (TypeError, ValueError):
        return "0 B"
    if n <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    idx = 0
    while n >= 1024.0 and idx < len(units) - 1:
        n /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(n)} B"
    return f"{n:.{decimals}f} {units[idx]}"


def format_speed_bps(bps: float) -> str:
    """Format a throughput value in bytes/sec (B/s, KB/s, MB/s, GB/s)."""
    try:
        val = float(bps or 0.0)
    except (TypeError, ValueError):
        return "0 B/s"
    if val <= 0:
        return "0 B/s"
    if val < 1024.0:
        return f"{val:.0f} B/s"
    if val < 1024.0 ** 2:
        return f"{val / 1024.0:.1f} KB/s"
    if val < 1024.0 ** 3:
        return f"{val / (1024.0 ** 2):.2f} MB/s"
    return f"{val / (1024.0 ** 3):.2f} GB/s"


def format_uptime(seconds: float) -> str:
    """Format uptime seconds into compact string (e.g. '3d 4h 12m' or '45m')."""
    try:
        sec = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        return "0m"
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def format_hours_long(hours: float, lang: str = "pt_BR") -> str:
    """Format a duration in hours into human-readable years, months, days, and hours."""
    total_h = max(0, int(round(float(hours or 0))))
    units_map = {
        "en": (("year", "years"), ("month", "months"), ("day", "days"), ("hour", "hours")),
        "es": (("año", "años"), ("mes", "meses"), ("día", "días"), ("hora", "horas")),
        "pt_BR": (("ano", "anos"), ("mês", "meses"), ("dia", "dias"), ("hora", "horas")),
    }
    (y1, yn), (m1, mn), (d1, dn), (h1, hn) = units_map.get(lang, units_map["pt_BR"])

    if total_h == 0:
        return f"0 {hn}"

    years, rem = divmod(total_h, 8766)  # 365.25 * 24
    months, rem = divmod(rem, 730)      # ~30.42 * 24
    days, hrs = divmod(rem, 24)

    parts: List[str] = []
    if years:
        parts.append(f"{years} {y1 if years == 1 else yn}")
    if months:
        parts.append(f"{months} {m1 if months == 1 else mn}")
    if days:
        parts.append(f"{days} {d1 if days == 1 else dn}")
    if not years and not months and (hrs or not parts):
        parts.append(f"{hrs} {h1 if hrs == 1 else hn}")

    return ", ".join(parts) if parts else f"0 {hn}"


def format_hours_compact(hours: float, lang: str = "pt_BR") -> str:
    """Compact duration string (e.g. '4a 3m' / '4y 3m', '8m 12d', '18d 6h', '14h')."""
    total_h = max(0, int(round(float(hours or 0))))
    if total_h == 0:
        return "0h"

    y_sfx = "y" if lang == "en" else "a"
    years, rem = divmod(total_h, 8766)
    months, rem = divmod(rem, 730)
    days, hrs = divmod(rem, 24)

    if years:
        return f"{years}{y_sfx} {months}m" if months else f"{years}{y_sfx}"
    if months:
        return f"{months}m {days}d" if days else f"{months}m"
    if days:
        return f"{days}d {hrs}h" if hrs else f"{days}d"
    return f"{hrs}h"
