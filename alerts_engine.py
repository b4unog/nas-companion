"""
alerts_engine.py
================

Pure, Qt-free alert evaluation engine for NAS Monitor v4.0.0.

Decouples system, SMART, kernel I/O, mount, RAID, and storage-pool health
alert computation from ``dashboard.py`` so it can be reused by UI, external
notifiers, PDF reports, and unit tests without instantiating Qt widgets.
"""

from __future__ import annotations

from typing import Any, Dict, List

import commands
from formatting import format_bytes

DEFAULT_CPU_TEMP_ALERT_C = 70.0
DEFAULT_DISK_TEMP_ALERT_C = 50.0
DEFAULT_RAM_USAGE_ALERT_PCT = 90.0
DEFAULT_DISK_USAGE_WARN_PCT = 85.0
DEFAULT_DISK_USAGE_CRIT_PCT = 95.0


def compute_alerts(
    snapshot: Dict[str, Any],
    cpu_temp_limit: float = DEFAULT_CPU_TEMP_ALERT_C,
    disk_temp_limit: float = DEFAULT_DISK_TEMP_ALERT_C,
    ram_usage_limit: float = DEFAULT_RAM_USAGE_ALERT_PCT,
    disk_usage_warn_pct: float = DEFAULT_DISK_USAGE_WARN_PCT,
    disk_usage_crit_pct: float = DEFAULT_DISK_USAGE_CRIT_PCT,
) -> List[str]:
    """Compute active alert strings from a telemetry snapshot using configurable thresholds."""
    if not isinstance(snapshot, dict):
        return []

    alerts: List[str] = []

    cpu = snapshot.get("cpu") or {}
    cpu_temp = float(cpu.get("temperature_c", 0.0) or 0.0)
    if cpu_temp > cpu_temp_limit:
        alerts.append(f"CPU acima de {cpu_temp_limit:.0f}°C ({cpu_temp:.1f}°C)")

    ram = snapshot.get("ram") or {}
    ram_pct = float(ram.get("percent", 0.0) or 0.0)
    if ram_pct >= ram_usage_limit:
        alerts.append(f"Memória RAM elevada: {ram_pct:.1f}% utilizada (limite {ram_usage_limit:.0f}%)")
    swap_total = int(ram.get("swap_total_bytes", 0) or 0)
    swap_used = int(ram.get("swap_used_bytes", 0) or 0)
    if swap_total > 0 and (swap_used / swap_total) * 100.0 >= 50.0:
        swap_pct = (swap_used / swap_total) * 100.0
        alerts.append(f"Uso elevado de SWAP: {swap_pct:.1f}% ({format_bytes(swap_used)})")

    # RAID degradation / failed disks
    raid = snapshot.get("raid") or {}
    if raid.get("configured"):
        raid_status = str(raid.get("status", "")).lower()
        failed_disks = raid.get("failed_disks") or []
        if "degrad" in raid_status or failed_disks:
            extra = f" — discos falhos: {', '.join(failed_disks)}" if failed_disks else ""
            alerts.append(f"RAID ({raid.get('level', 'md')}) DEGRADADO{extra} (CRÍTICO)")

    # ZFS / Btrfs degraded pools
    for pool in snapshot.get("storage_pools") or []:
        phealth = str(pool.get("health", "")).upper()
        if phealth and phealth not in ("ONLINE", "HEALTHY", "OK"):
            alerts.append(
                f"Pool {pool.get('engine', 'Storage')} '{pool.get('name', '?')}': estado {phealth} (CRÍTICO)"
            )

    # Filesystem capacity alerts (configurable warn / critical limits)
    for fs in snapshot.get("filesystem") or snapshot.get("filesystems") or []:
        mount = str(fs.get("mount") or fs.get("filesystem") or "?")
        pct = float(fs.get("percent", 0.0) or 0.0)
        if pct >= disk_usage_crit_pct:
            alerts.append(
                f"Espaço em disco CRÍTICO em {mount}: {pct:.0f}% usado (limite {disk_usage_crit_pct:.0f}%)"
            )
        elif pct >= disk_usage_warn_pct:
            alerts.append(
                f"Espaço em disco elevado em {mount}: {pct:.0f}% usado (limite {disk_usage_warn_pct:.0f}%)"
            )

    for disk in snapshot.get("disks") or []:
        device = disk.get("device", "disco")

        disk_temp = float(disk.get("temperature_c", 0.0) or 0.0)
        if disk_temp > disk_temp_limit:
            alerts.append(
                f"Disco {device} acima de {disk_temp_limit:.0f}°C ({disk_temp:.0f}°C)"
            )

        if str(disk.get("health", "")).upper() in ("FAILED", "CRITICAL"):
            alerts.append(f"Disco {device}: SMART FAILED")

        if (disk.get("pending_sectors", 0) or 0) > 0:
            pending = int(disk.get("pending_sectors", 0) or 0)
            alerts.append(f"Disco {device}: {pending} setor(es) pendente(s) (CRÍTICO)")

        if (disk.get("offline_uncorrectable", 0) or 0) > 0:
            unc = int(disk.get("offline_uncorrectable", 0) or 0)
            alerts.append(f"Disco {device}: {unc} setor(es) incorrigível(is) (CRÍTICO)")

        reallocated = int(disk.get("reallocated_sectors", 0) or 0)
        if reallocated >= commands.REALLOCATED_CRITICAL_THRESHOLD:
            alerts.append(f"Disco {device}: {reallocated} setores realocados (CRÍTICO)")
        elif reallocated > 0:
            alerts.append(f"Disco {device}: {reallocated} setor(es) realocado(s) (atenção)")

        if disk.get("smart_device_fault", False):
            alerts.append(f"Disco {device}: SMART Device Fault detectado (CRÍTICO)")

        ata_errors = int(disk.get("ata_error_count", 0) or 0)
        if ata_errors >= commands.ATA_ERROR_CRITICAL_THRESHOLD:
            alerts.append(f"Disco {device}: {ata_errors} erros ATA no log SMART (CRÍTICO)")
        elif ata_errors > 0:
            alerts.append(f"Disco {device}: {ata_errors} erro(s) ATA no log SMART (atenção)")

        nvme_media = int(disk.get("nvme_media_errors", 0) or 0)
        if nvme_media > 0:
            alerts.append(f"Disco {device}: {nvme_media} erro(s) de mídia NVMe (CRÍTICO)")

        udma_crc = int(disk.get("udma_crc_errors", 0) or 0)
        if udma_crc > 0:
            alerts.append(f"Disco {device}: {udma_crc} erro(s) UDMA CRC — verifique cabo SATA (atenção)")

        reported_unc = int(disk.get("reported_uncorrect", 0) or 0)
        if reported_unc > 0:
            alerts.append(f"Disco {device}: {reported_unc} erro(s) incorrigível(is) SMART ID 187 (CRÍTICO)")

        spin_retry = int(disk.get("spin_retry_count", 0) or 0)
        if spin_retry > 0:
            alerts.append(f"Disco {device}: {spin_retry} falha(s) de partida do motor — Spin_Retry_Count (CRÍTICO)")

        end_to_end = int(disk.get("end_to_end_error", 0) or 0)
        if end_to_end > 0:
            alerts.append(f"Disco {device}: {end_to_end} erro(s) de paridade cache/IO — End-to-End_Error (CRÍTICO)")

        cmd_timeout = int(disk.get("command_timeout", 0) or 0)
        if cmd_timeout >= commands.COMMAND_TIMEOUT_CRITICAL_THRESHOLD:
            alerts.append(f"Disco {device}: {cmd_timeout} comandos abortados por timeout (CRÍTICO)")
        elif cmd_timeout > 0:
            alerts.append(f"Disco {device}: {cmd_timeout} comando(s) com timeout SMART ID 188 (atenção)")

        cal_retry = int(disk.get("calibration_retry_count", 0) or 0)
        if cal_retry >= commands.CALIBRATION_RETRY_CRITICAL_THRESHOLD:
            alerts.append(f"Disco {device}: {cal_retry} falhas de recalibração mecânica (CRÍTICO)")
        elif cal_retry > 0:
            alerts.append(f"Disco {device}: {cal_retry} tentativa(s) de recalibração mecânica (atenção)")

        multi_zone = int(disk.get("multi_zone_errors", 0) or 0)
        if multi_zone >= commands.MULTI_ZONE_CRITICAL_THRESHOLD:
            alerts.append(f"Disco {device}: {multi_zone} erros de escrita Multi-Zone ID 200 (CRÍTICO)")
        elif multi_zone > 0:
            alerts.append(f"Disco {device}: {multi_zone} erro(s) de escrita Multi-Zone ID 200 (atenção)")

        realloc_ev = int(disk.get("reallocated_event_count", 0) or 0)
        if realloc_ev >= commands.REALLOCATED_EVENT_CRITICAL_THRESHOLD:
            alerts.append(f"Disco {device}: {realloc_ev} eventos de realocação ID 196 (CRÍTICO)")
        elif realloc_ev > 0 and reallocated == 0:
            alerts.append(f"Disco {device}: {realloc_ev} tentativa(s) de realocação ID 196 (atenção)")

        load_cycles = int(disk.get("load_cycle_count", 0) or 0)
        if load_cycles >= commands.LOAD_CYCLE_WARNING_THRESHOLD:
            alerts.append(
                f"Disco {device}: {load_cycles:,} ciclos de estacionamento de cabeçote (atenção)".replace(",", ".")
            )

        failing_attrs = list(disk.get("smart_failing_attrs") or [])
        if failing_attrs:
            sev = "CRÍTICO" if any("FAILING_NOW" in a for a in failing_attrs) else "atenção"
            alerts.append(
                f"Disco {device}: atributo(s) SMART abaixo do limite — {', '.join(failing_attrs[:2])} ({sev})"
            )

        nvme_cw = int(disk.get("nvme_critical_warning", 0) or 0)
        if nvme_cw != 0:
            alerts.append(f"Disco {device}: NVMe Critical Warning 0x{nvme_cw:02x} (CRÍTICO)")

        nvme_spare = disk.get("nvme_available_spare")
        nvme_spare_thr = disk.get("nvme_spare_threshold")
        if nvme_spare is not None and nvme_spare_thr is not None and nvme_spare <= nvme_spare_thr:
            alerts.append(
                f"Disco {device}: NVMe Available Spare baixo ({nvme_spare}% <= {nvme_spare_thr}%) (CRÍTICO)"
            )

        ssd_wear_str = str(disk.get("ssd_wear_level", "—") or "—").strip()
        if ssd_wear_str.endswith("%") and ssd_wear_str[:-1].isdigit():
            wear_pct = int(ssd_wear_str[:-1])
            if wear_pct >= commands.NVME_WEAR_CRITICAL_THRESHOLD:
                alerts.append(f"Disco {device}: desgaste crítico do SSD ({wear_pct}% usado) (CRÍTICO)")
            elif wear_pct >= commands.NVME_WEAR_WARNING_THRESHOLD:
                alerts.append(f"Disco {device}: desgaste elevado do SSD ({wear_pct}% usado) (atenção)")

    storage_health = snapshot.get("storage_health") or {}
    for kerr in storage_health.get("kernel_io_errors", []) or []:
        kdev = kerr.get("device", "disco")
        kcnt = int(kerr.get("count", 0) or 0)
        kinds = ", ".join(kerr.get("kinds", [])[:3])
        detail = f" ({kinds})" if kinds else ""
        alerts.append(f"Kernel I/O ({kdev}): {kcnt} erro(s) de disco no dmesg{detail} (CRÍTICO)")

    for mm in storage_health.get("missing_mounts", []) or []:
        mp = mm.get("mount", "?")
        alerts.append(f"Falha de montagem: {mp} não está montado (CRÍTICO)")

    for unit in storage_health.get("failed_fsck_units", []) or []:
        alerts.append(f"Falha no boot (fsck/mount): {unit} (CRÍTICO)")

    for ro in storage_health.get("readonly_mounts", []) or []:
        if not ro.get("intentional", False):
            mp = ro.get("mount", "?")
            rdev = ro.get("device", "disco")
            alerts.append(f"Filesystem {mp} ({rdev}) caiu para SOMENTE-LEITURA (ro) (CRÍTICO)")

    return alerts
