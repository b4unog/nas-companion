"""
history.py
==========

Persistent local SQLite time-series store for NAS Monitor v4.0.0.

Stores compact telemetry samples per NAS profile (CPU, CPU temperature, RAM,
network speeds, power watts, and extended disk SMART health/temperatures/errors)
with schema migrations (``PRAGMA user_version``), automatic 30-day pruning,
SQL-level bucket downsampling, summary statistics for PDF reports, and
serial-keyed SMART degradation trend detection.
"""

from __future__ import annotations

from contextlib import closing
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import paths

logger = logging.getLogger("nasmonitor.history")

SCHEMA_VERSION = 2
RETENTION_SECONDS = 30 * 24 * 3600  # 30 days
MIN_SYSTEM_SAMPLE_INTERVAL_S = 15   # avoid bloating DB on 5s polling
MIN_DISK_SAMPLE_INTERVAL_S = 120    # disk SMART/temp every 2 min max

RANGE_SECONDS: Dict[str, int] = {
    "1h": 3600,
    "24h": 24 * 3600,
    "7d": 7 * 24 * 3600,
    "30d": 30 * 24 * 3600,
}

_DISK_V2_COLUMNS = (
    ("ata_error_count", "INTEGER DEFAULT 0"),
    ("udma_crc_errors", "INTEGER DEFAULT 0"),
    ("reported_uncorrect", "INTEGER DEFAULT 0"),
    ("command_timeout", "INTEGER DEFAULT 0"),
    ("smart_device_fault", "INTEGER DEFAULT 0"),
    ("kernel_io_errors", "INTEGER DEFAULT 0"),
    ("status_level", "TEXT DEFAULT 'green'"),
)


class MetricsHistoryStore:
    """Thread-safe local SQLite time-series store for historical charts & SMART trends."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else paths.get_metrics_db_path()
        self._lock = threading.Lock()
        self._last_sys_ts: Dict[str, float] = {}
        self._last_disk_ts: Dict[str, float] = {}
        self._last_prune_ts: float = 0.0
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    with conn:
                        conn.executescript(
                            """
                            PRAGMA journal_mode=WAL;
                            CREATE TABLE IF NOT EXISTS system_metrics (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                ts REAL NOT NULL,
                                profile_id TEXT NOT NULL,
                                cpu_pct REAL DEFAULT 0,
                                cpu_temp REAL DEFAULT 0,
                                ram_pct REAL DEFAULT 0,
                                rx_bps REAL DEFAULT 0,
                                tx_bps REAL DEFAULT 0,
                                power_watts REAL DEFAULT 0
                            );
                            CREATE INDEX IF NOT EXISTS idx_sys_profile_ts
                                ON system_metrics (profile_id, ts);
                            CREATE INDEX IF NOT EXISTS idx_sys_ts
                                ON system_metrics (ts);

                            CREATE TABLE IF NOT EXISTS disk_metrics (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                ts REAL NOT NULL,
                                profile_id TEXT NOT NULL,
                                device TEXT NOT NULL,
                                serial TEXT DEFAULT '',
                                temp_c REAL DEFAULT 0,
                                reallocated INTEGER DEFAULT 0,
                                pending INTEGER DEFAULT 0,
                                uncorrectable INTEGER DEFAULT 0,
                                health TEXT DEFAULT 'UNKNOWN',
                                ata_error_count INTEGER DEFAULT 0,
                                udma_crc_errors INTEGER DEFAULT 0,
                                reported_uncorrect INTEGER DEFAULT 0,
                                command_timeout INTEGER DEFAULT 0,
                                smart_device_fault INTEGER DEFAULT 0,
                                kernel_io_errors INTEGER DEFAULT 0,
                                status_level TEXT DEFAULT 'green'
                            );
                            CREATE INDEX IF NOT EXISTS idx_disk_profile_ts
                                ON disk_metrics (profile_id, device, ts);
                            CREATE INDEX IF NOT EXISTS idx_disk_ts
                                ON disk_metrics (ts);
                            """
                        )

                        # Migrate v1 databases in place cleanly
                        cur_ver = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
                        if cur_ver < SCHEMA_VERSION:
                            existing_cols = {
                                r["name"]
                                for r in conn.execute("PRAGMA table_info(disk_metrics)").fetchall()
                            }
                            for col_name, col_def in _DISK_V2_COLUMNS:
                                if col_name not in existing_cols:
                                    conn.execute(
                                        f"ALTER TABLE disk_metrics ADD COLUMN {col_name} {col_def}"
                                    )
                            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                try:
                    os.chmod(self._db_path, 0o600)
                except OSError:
                    pass
            except sqlite3.Error as exc:
                logger.warning("Falha ao inicializar banco de histórico SQLite: %s", exc)

    # ------------------------------------------------------------------ #
    # Ingestion
    # ------------------------------------------------------------------ #
    def record_snapshot(
        self,
        profile_id: str,
        snapshot: Dict[str, Any],
        now_ts: Optional[float] = None,
        force: bool = False,
    ) -> bool:
        """Persist a telemetry snapshot (throttled unless ``force=True``)."""
        if not isinstance(snapshot, dict) or not snapshot:
            return False

        pid = str(profile_id or "default")
        ts = float(now_ts if now_ts is not None else time.time())

        cpu = snapshot.get("cpu") or {}
        ram = snapshot.get("ram") or {}
        net = snapshot.get("network") or {}
        power = snapshot.get("power") or {}
        disks = snapshot.get("disks") or []

        rx_bps = float(net.get("download_bps") or net.get("rx_speed_bps") or 0.0)
        tx_bps = float(net.get("upload_bps") or net.get("tx_speed_bps") or 0.0)

        wrote = False
        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    with conn:
                        last_sys = self._last_sys_ts.get(pid, 0.0)
                        if force or (ts - last_sys) >= MIN_SYSTEM_SAMPLE_INTERVAL_S:
                            conn.execute(
                                """
                                INSERT INTO system_metrics
                                    (ts, profile_id, cpu_pct, cpu_temp, ram_pct, rx_bps, tx_bps, power_watts)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    ts,
                                    pid,
                                    float(cpu.get("usage_percent") or cpu.get("percent") or 0.0),
                                    float(cpu.get("temperature_c") or 0.0),
                                    float(ram.get("percent") or 0.0),
                                    rx_bps,
                                    tx_bps,
                                    float(power.get("total_watts") or 0.0),
                                ),
                            )
                            self._last_sys_ts[pid] = ts
                            wrote = True

                        last_disk = self._last_disk_ts.get(pid, 0.0)
                        if disks and (force or (ts - last_disk) >= MIN_DISK_SAMPLE_INTERVAL_S):
                            rows = []
                            for d in disks:
                                dev = str(d.get("device") or "").strip()
                                if not dev:
                                    continue
                                serial_val = str(d.get("serial") or "").strip()
                                if serial_val in ("—", "-", "None", "N/A"):
                                    serial_val = ""
                                rows.append(
                                    (
                                        ts,
                                        pid,
                                        dev,
                                        serial_val,
                                        float(d.get("temperature_c") or 0.0),
                                        int(d.get("reallocated_sectors") or 0),
                                        int(d.get("pending_sectors") or 0),
                                        int(d.get("offline_uncorrectable") or 0),
                                        str(d.get("health") or "UNKNOWN"),
                                        int(d.get("ata_error_count") or 0),
                                        int(d.get("udma_crc_errors") or 0),
                                        int(d.get("reported_uncorrect") or 0),
                                        int(d.get("command_timeout") or 0),
                                        1 if d.get("smart_device_fault") else 0,
                                        int(d.get("kernel_io_errors") or 0),
                                        str(d.get("status_level") or "green"),
                                    )
                                )
                            if rows:
                                conn.executemany(
                                    """
                                    INSERT INTO disk_metrics (
                                        ts, profile_id, device, serial, temp_c,
                                        reallocated, pending, uncorrectable, health,
                                        ata_error_count, udma_crc_errors, reported_uncorrect,
                                        command_timeout, smart_device_fault, kernel_io_errors,
                                        status_level
                                    )
                                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    rows,
                                )
                                self._last_disk_ts[pid] = ts
                                wrote = True

                        # Periodic automatic 30-day retention pruning (once per hour)
                        if (ts - self._last_prune_ts) >= 3600:
                            cutoff = ts - RETENTION_SECONDS
                            conn.execute("DELETE FROM system_metrics WHERE ts < ?", (cutoff,))
                            conn.execute("DELETE FROM disk_metrics WHERE ts < ?", (cutoff,))
                            self._last_prune_ts = ts
            except sqlite3.Error as exc:
                logger.debug("Erro ao gravar métricas no SQLite: %s", exc)
        return wrote

    # ------------------------------------------------------------------ #
    # Queries & Analytics
    # ------------------------------------------------------------------ #
    def query_system_series(
        self,
        profile_id: str,
        range_key: str = "24h",
        max_points: int = 240,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, float]]:
        """Return SQL-downsampled time-series points for ``range_key`` (1h, 24h, 7d, 30d)."""
        pid = str(profile_id or "default")
        span = RANGE_SECONDS.get(range_key, 24 * 3600)
        end_ts = float(now_ts if now_ts is not None else time.time())
        start_ts = end_ts - span

        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    cnt_row = conn.execute(
                        "SELECT COUNT(*) AS c FROM system_metrics WHERE profile_id = ? AND ts >= ?",
                        (pid, start_ts),
                    ).fetchone()
                    total = int(cnt_row["c"]) if cnt_row else 0
                    if total == 0:
                        return []

                    if total <= max_points or max_points <= 2:
                        rows = conn.execute(
                            """
                            SELECT ts, cpu_pct, cpu_temp, ram_pct, rx_bps, tx_bps, power_watts
                            FROM system_metrics
                            WHERE profile_id = ? AND ts >= ?
                            ORDER BY ts ASC
                            """,
                            (pid, start_ts),
                        ).fetchall()
                        return [dict(r) for r in rows]

                    bucket_sec = max(1.0, span / float(max_points))
                    rows = conn.execute(
                        """
                        SELECT
                            MAX(ts) AS ts,
                            AVG(cpu_pct) AS cpu_pct,
                            AVG(cpu_temp) AS cpu_temp,
                            AVG(ram_pct) AS ram_pct,
                            AVG(rx_bps) AS rx_bps,
                            AVG(tx_bps) AS tx_bps,
                            AVG(power_watts) AS power_watts
                        FROM system_metrics
                        WHERE profile_id = ? AND ts >= ?
                        GROUP BY CAST((ts - ?) / ? AS INTEGER)
                        ORDER BY ts ASC
                        """,
                        (pid, start_ts, start_ts, bucket_sec),
                    ).fetchall()
                    return [dict(r) for r in rows]
            except sqlite3.Error as exc:
                logger.debug("Erro ao consultar histórico de sistema: %s", exc)
                return []

    def query_summary(
        self,
        profile_id: str,
        range_key: str = "24h",
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Compute aggregate averages/peaks for dashboard summary cards and PDF export."""
        pid = str(profile_id or "default")
        span = RANGE_SECONDS.get(range_key, 24 * 3600)
        end_ts = float(now_ts if now_ts is not None else time.time())
        start_ts = end_ts - span

        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    row = conn.execute(
                        """
                        SELECT
                            COUNT(*) AS samples,
                            AVG(cpu_pct) AS avg_cpu,
                            MAX(cpu_pct) AS max_cpu,
                            AVG(cpu_temp) AS avg_temp,
                            MAX(cpu_temp) AS max_temp,
                            AVG(ram_pct) AS avg_ram,
                            MAX(ram_pct) AS max_ram,
                            AVG(power_watts) AS avg_watts,
                            MAX(power_watts) AS max_watts,
                            MAX(rx_bps) AS max_rx_bps,
                            MAX(tx_bps) AS max_tx_bps
                        FROM system_metrics
                        WHERE profile_id = ? AND ts >= ?
                        """,
                        (pid, start_ts),
                    ).fetchone()
                    if not row or not row["samples"]:
                        return {"samples": 0, "range": range_key}
                    out = dict(row)
                    out["range"] = range_key
                    return out
            except sqlite3.Error as exc:
                logger.debug("Erro ao calcular resumo histórico: %s", exc)
                return {"samples": 0, "range": range_key}

    def detect_smart_trends(
        self,
        profile_id: str,
        days: int = 7,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Detect per-disk SMART degradation & silent-error trends, keyed by serial when available."""
        pid = str(profile_id or "default")
        end_ts = float(now_ts if now_ts is not None else time.time())
        start_ts = end_ts - (max(1, int(days)) * 24 * 3600)

        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    keys = [
                        r["disk_key"]
                        for r in conn.execute(
                            """
                            SELECT DISTINCT COALESCE(NULLIF(serial, ''), device) AS disk_key
                            FROM disk_metrics
                            WHERE profile_id = ? AND ts >= ?
                            ORDER BY disk_key
                            """,
                            (pid, start_ts),
                        ).fetchall()
                    ]
                    trends: List[Dict[str, Any]] = []
                    for dkey in keys:
                        rows = conn.execute(
                            """
                            SELECT ts, device, serial, temp_c, reallocated, pending, uncorrectable,
                                   health, ata_error_count, udma_crc_errors, reported_uncorrect,
                                   smart_device_fault, kernel_io_errors, status_level
                            FROM disk_metrics
                            WHERE profile_id = ?
                              AND COALESCE(NULLIF(serial, ''), device) = ?
                              AND ts >= ?
                            ORDER BY ts ASC
                            """,
                            (pid, dkey, start_ts),
                        ).fetchall()
                        if not rows:
                            continue
                        first, last = rows[0], rows[-1]
                        temps = [float(r["temp_c"]) for r in rows if float(r["temp_c"]) > 0]
                        delta_realloc = int(last["reallocated"]) - int(first["reallocated"])
                        delta_pending = int(last["pending"]) - int(first["pending"])
                        delta_unc = int(last["uncorrectable"]) - int(first["uncorrectable"])
                        # Compare v2 silent-error counters only across v2 rows (status_level populated)
                        # so pre-v2 migrated rows with DEFAULT 0 never trigger false degradation deltas.
                        v2_rows = [r for r in rows if str(r["status_level"] or "").strip()]
                        if len(v2_rows) >= 2:
                            first_v2, last_v2 = v2_rows[0], v2_rows[-1]
                            delta_ata = int(last_v2["ata_error_count"] or 0) - int(first_v2["ata_error_count"] or 0)
                            delta_crc = int(last_v2["udma_crc_errors"] or 0) - int(first_v2["udma_crc_errors"] or 0)
                            delta_rep = int(last_v2["reported_uncorrect"] or 0) - int(first_v2["reported_uncorrect"] or 0)
                        else:
                            delta_ata = 0
                            delta_crc = 0
                            delta_rep = 0
                        has_fault = bool(last["smart_device_fault"]) or int(last["kernel_io_errors"] or 0) > 0
                        degrading = (
                            delta_realloc > 0
                            or delta_pending > 0
                            or delta_unc > 0
                            or delta_ata > 0
                            or delta_crc > 0
                            or delta_rep > 0
                            or has_fault
                            or str(last["status_level"] or "") == "red"
                        )
                        trends.append(
                            {
                                "device": str(last["device"]),
                                "serial": str(last["serial"] or ""),
                                "samples": len(rows),
                                "avg_temp_c": round(sum(temps) / len(temps), 1) if temps else 0.0,
                                "max_temp_c": round(max(temps), 1) if temps else 0.0,
                                "reallocated_now": int(last["reallocated"]),
                                "reallocated_delta": delta_realloc,
                                "pending_now": int(last["pending"]),
                                "pending_delta": delta_pending,
                                "uncorrectable_now": int(last["uncorrectable"]),
                                "uncorrectable_delta": delta_unc,
                                "ata_errors_now": int(last["ata_error_count"] or 0),
                                "ata_errors_delta": delta_ata,
                                "crc_errors_now": int(last["udma_crc_errors"] or 0),
                                "crc_errors_delta": delta_crc,
                                "kernel_io_now": int(last["kernel_io_errors"] or 0),
                                "device_fault": bool(last["smart_device_fault"]),
                                "degrading": degrading,
                                "health": str(last["health"]),
                            }
                        )
                    trends.sort(key=lambda t: t["device"])
                    return trends
            except sqlite3.Error as exc:
                logger.debug("Erro ao analisar tendências SMART: %s", exc)
                return []
