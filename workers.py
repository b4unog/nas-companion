"""
workers.py
==========

Background :class:`QThread` workers so that SSH I/O never blocks the Qt
event loop / UI thread.

* :class:`MonitorWorker` polls the NAS periodically using a two-tier strategy
  (fast real-time telemetry every ``refresh_interval`` seconds; heavier SMART,
  DMI, and Docker stats every ``slow_refresh_interval`` seconds or on manual
  refresh).
* :class:`WolWaitWorker` waits for the NAS to come online after a Wake-on-LAN
  packet is sent.
* :class:`ActionWorker` runs a single one-off remote command (shutdown,
  reboot, Docker control, WoL diagnostics/enablement) in the background.
* :class:`ConnectionTestWorker` tests SSH connectivity asynchronously for
  :class:`settings.SettingsDialog`.
"""

from __future__ import annotations

from datetime import datetime
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from PySide6.QtCore import QThread, Signal

from commands import collect_all, format_speed_bps, reset_delta_caches
from config import AppConfig, ConfigManager
from ssh_client import SSHClient, SSHConnectionError
from wol import is_valid_mac, normalize_mac

logger = logging.getLogger("nasmonitor.workers")

# Constantes para lógica de reconexão e atrasos (em segundos)
_FAILURES_LEVEL1 = 3
_FAILURES_LEVEL2 = 10
_FAILURES_LEVEL3 = 20

_RECONNECT_DELAY_1 = 10
_RECONNECT_DELAY_2 = 30
_RECONNECT_DELAY_3 = 60

# Constantes de rede e validação
_BYTES_TO_MB = 1024 * 1024
_MIN_ELAPSED_TIME = 0.001

# Constantes de timeout e threads
_ACTION_SSH_TIMEOUT = 10.0
_WOL_SSH_TIMEOUT = 4.0
_THREAD_STOP_TIMEOUT_MS = 3000

_DMI_KEYS = (
    "manufacturer",
    "motherboard_model",
    "motherboard_vendor",
    "bios_vendor",
    "bios_version",
    "motherboard_serial",
    "chassis_type",
)


class MonitorWorker(QThread):
    """Poll the NAS periodically in a background thread."""

    data_ready = Signal(dict)
    connection_changed = Signal(bool)
    error_occurred = Signal(str)
    mac_discovered = Signal(str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._pending_config: Optional[AppConfig] = None
        self._running = False
        self._refresh_requested = False
        self._force_slow_next = True
        self._consecutive_failures = 0
        self._ssh: Optional[SSHClient] = None
        self._was_connected = False

        # Controle de salvamento único de MAC
        self._mac_auto_saved = False

        # Controle de cálculo da velocidade da rede
        self._last_rx: Optional[int] = None
        self._last_tx: Optional[int] = None
        self._last_time: Optional[float] = None
        self._last_iface: Optional[str] = None

        # Cache de coleta lenta (SMART, DMI, Docker stats, sensores, saúde de disco, pools)
        self._last_slow_fetch: float = 0.0
        self._cached_disks: List[Dict[str, Any]] = []
        self._cached_storage_health: Dict[str, Any] = {}
        self._cached_storage_pools: List[Dict[str, Any]] = []
        self._cached_sensors: Dict[str, Any] = {"available": False, "readings": {}}
        self._cached_dmi: Dict[str, str] = {}
        self._cached_docker_stats: Dict[str, Tuple[str, str]] = {}

        # Controle de repetição de erros e pausa em falha de autenticação
        self._last_error: Optional[str] = None
        self._pause_until_manual: bool = False
        self._custom_backoff_delay: Optional[int] = None

    def update_config(self, config: AppConfig) -> None:
        """Apply a new configuration safely on the next poll cycle."""
        self._pending_config = config
        self._pause_until_manual = False
        self._custom_backoff_delay = None
        self._refresh_requested = True
        self._force_slow_next = True

    def request_refresh(self, include_slow: bool = True) -> None:
        """Force an immediate update cycle without restarting the thread."""
        self._pause_until_manual = False
        self._custom_backoff_delay = None
        if include_slow:
            self._force_slow_next = True
        self._refresh_requested = True

    def _build_ssh(self) -> SSHClient:
        return SSHClient(
            host=self._config.host,
            port=self._config.port,
            username=self._config.username,
            password=self._config.password,
            key_path=self._config.ssh_key_path,
            strict_host_key=bool(getattr(self._config, "ssh_strict_host_key", True)),
            allow_agent=bool(getattr(self._config, "ssh_allow_agent", False)),
        )

    def run(self) -> None:  # noqa: D102 - Qt override
        self._running = True
        self._ssh = self._build_ssh()

        try:
            while self._running:
                self._refresh_requested = False

                if self._pending_config is not None:
                    self._config = self._pending_config
                    self._pending_config = None
                    self._mac_auto_saved = False
                    self._pause_until_manual = False
                    self._custom_backoff_delay = None
                    self._consecutive_failures = 0
                    self._last_error = None
                    self._last_rx = None
                    self._last_tx = None
                    self._last_time = None
                    self._last_iface = None
                    self._last_slow_fetch = 0.0
                    self._cached_disks = []
                    self._cached_storage_health = {}
                    self._cached_storage_pools = []
                    self._cached_sensors = {"available": False, "readings": {}}
                    self._cached_dmi = {}
                    self._cached_docker_stats = {}
                    reset_delta_caches()
                    if self._ssh:
                        self._ssh.disconnect()
                    self._ssh = self._build_ssh()

                if self._pause_until_manual:
                    self._sleep_interruptible(2.0)
                    continue

                self._poll_once()

                if not self._running:
                    break

                if self._pause_until_manual:
                    continue

                delay = max(1, self._config.refresh_interval)
                if self._custom_backoff_delay is not None:
                    delay = self._custom_backoff_delay
                    self._custom_backoff_delay = None
                elif self._consecutive_failures >= _FAILURES_LEVEL3:
                    delay = _RECONNECT_DELAY_3
                elif self._consecutive_failures >= _FAILURES_LEVEL2:
                    delay = _RECONNECT_DELAY_2
                elif self._consecutive_failures >= _FAILURES_LEVEL1:
                    delay = _RECONNECT_DELAY_1

                self._sleep_interruptible(delay)
        finally:
            if self._ssh:
                try:
                    self._ssh.disconnect()
                except Exception:
                    pass

    def _sleep_interruptible(self, seconds: float) -> None:
        """Sleep in 100ms intervals so thread can stop or process refresh immediately."""
        steps = int(seconds * 10)
        for _ in range(steps):
            if not self._running or self._refresh_requested:
                break
            self.msleep(100)

    def _should_run_slow(self) -> bool:
        if self._force_slow_next or self._last_slow_fetch <= 0:
            return True
        slow_interval = max(5, int(getattr(self._config, "slow_refresh_interval", 60) or 60))
        return (time.monotonic() - self._last_slow_fetch) >= slow_interval

    def _qbit_port(self) -> int:
        raw_url = (getattr(self._config, "qbittorrent_url", "") or "").strip()
        if raw_url:
            try:
                parsed = urlparse(raw_url if "://" in raw_url else f"http://{raw_url}")
                if parsed.port and 1 <= parsed.port <= 65535:
                    return int(parsed.port)
            except ValueError:
                pass
        return 8080

    def _poll_once(self) -> None:
        """Executa um ciclo único de consulta ao NAS via SSH."""
        if self._ssh is None:
            logger.error("SSHClient não inicializado.")
            return

        try:
            connected = self._ssh.connect()

            if connected != self._was_connected:
                self.connection_changed.emit(connected)
                self._was_connected = connected
                if connected:
                    self._force_slow_next = True

            if not connected:
                kind = getattr(self._ssh, "last_error_kind", "")
                err_text = getattr(self._ssh, "last_error", "") or "Não foi possível conectar à NAS."
                if kind in (
                    "missing_host",
                    "missing_username",
                    "missing_credentials",
                    "key_not_found",
                    "key_passphrase",
                    "key_invalid",
                    "host_key",
                    "auth",
                ):
                    # Avoid hammering OpenSSH or looping endlessly while settings must be fixed
                    self._pause_until_manual = True
                elif kind == "banner":
                    self._custom_backoff_delay = 35
                self._handle_error(err_text)
                return

            run_slow = self._should_run_slow()
            snapshot = collect_all(
                self._ssh,
                self._config.torrent_service,
                include_slow=run_slow,
                custom_services=self._config.parsed_custom_services(),
                qbit_port=self._qbit_port(),
            )

            if not isinstance(snapshot, dict):
                logger.error("Snapshot retornado por collect_all não é um dicionário válido.")
                self._handle_error("Resposta inválida do NAS")
                return

            if run_slow:
                self._last_slow_fetch = time.monotonic()
                self._force_slow_next = False
                self._cached_disks = snapshot.get("disks", [])
                self._cached_storage_health = snapshot.get("storage_health", {})
                self._cached_storage_pools = snapshot.get("storage_pools", [])
                self._cached_sensors = snapshot.get("sensors", {"available": False, "readings": {}})
                sys_info = snapshot.get("system", {})
                self._cached_dmi = {k: sys_info.get(k, "—") for k in _DMI_KEYS}
                docker_info = snapshot.get("docker", {})
                self._cached_docker_stats = {
                    c["id"]: (c.get("cpu", "—"), c.get("ram", "—"))
                    for c in docker_info.get("containers", [])
                    if c.get("id")
                }
            else:
                snapshot["disks"] = self._cached_disks
                snapshot["storage_health"] = self._cached_storage_health
                snapshot["storage_pools"] = self._cached_storage_pools
                snapshot["sensors"] = self._cached_sensors
                sys_info = snapshot.setdefault("system", {})
                for k, val in self._cached_dmi.items():
                    if sys_info.get(k, "—") == "—" and val != "—":
                        sys_info[k] = val
                for c in snapshot.get("docker", {}).get("containers", []):
                    cached_st = self._cached_docker_stats.get(c.get("id", ""))
                    if cached_st and c.get("cpu") == "—":
                        c["cpu"], c["ram"] = cached_st

            if self._consecutive_failures > 0:
                self._last_rx = None
                self._last_tx = None
                self._last_time = None
                self._last_iface = None

            try:
                self._process_snapshot(snapshot)
            except Exception:  # noqa: BLE001
                logger.exception("Erro ao processar dados recebidos do NAS.")

            self._consecutive_failures = 0
            self._last_error = None

            self.data_ready.emit(snapshot)

        except SSHConnectionError as exc:
            logger.warning("Falha no monitoramento do NAS: %s", exc)

            if self._was_connected:
                self.connection_changed.emit(False)
                self._was_connected = False

            self._handle_error(str(exc))

        except Exception as exc:  # noqa: BLE001
            logger.exception("Erro inesperado durante o monitoramento do NAS")

            if self._was_connected:
                self.connection_changed.emit(False)
                self._was_connected = False

            self._handle_error(str(exc))

    def _handle_error(self, err_msg: str) -> None:
        """Gerencia falhas de conexão e emite notificações sem mensagens duplicadas."""
        self._consecutive_failures += 1

        if err_msg != self._last_error:
            self._last_error = err_msg
            self.error_occurred.emit(err_msg)

        self._last_rx = None
        self._last_tx = None
        self._last_time = None
        self._last_iface = None

    def _process_snapshot(self, snapshot: dict) -> None:
        """Enriquece o snapshot com autodescoberta de MAC, velocidade de rede e horário."""
        now = time.monotonic()
        network = snapshot.setdefault("network", {})

        # Descoberta automática do MAC (emite sinal para a thread da UI salvar com segurança)
        if not self._mac_auto_saved:
            current_mac = (self._config.mac_address or "").strip()
            detected_mac = normalize_mac(str(network.get("mac_address", "") or ""))

            if not current_mac and is_valid_mac(detected_mac):
                self._config.mac_address = detected_mac
                self._mac_auto_saved = True
                self.mac_discovered.emit(detected_mac)
                logger.info("MAC detectado automaticamente: %s", detected_mac)

        # Velocidade da rede em bytes/s e MB/s (MiB/s)
        try:
            rx_bytes = int(network.get("rx_bytes", 0) or 0)
            tx_bytes = int(network.get("tx_bytes", 0) or 0)
        except (ValueError, TypeError):
            rx_bytes = 0
            tx_bytes = 0

        iface = str(network.get("interface", "") or "")
        download_bps = 0.0
        upload_bps = 0.0

        if (
            self._last_rx is not None
            and self._last_tx is not None
            and self._last_time is not None
            and (not self._last_iface or not iface or self._last_iface == iface)
        ):
            elapsed = max(now - self._last_time, _MIN_ELAPSED_TIME)
            rx_diff = max(0, rx_bytes - self._last_rx)
            tx_diff = max(0, tx_bytes - self._last_tx)
            download_bps = rx_diff / elapsed
            upload_bps = tx_diff / elapsed

        self._last_rx = rx_bytes
        self._last_tx = tx_bytes
        self._last_time = now
        self._last_iface = iface

        download_mbs = round(download_bps / _BYTES_TO_MB, 3)
        upload_mbs = round(upload_bps / _BYTES_TO_MB, 3)
        network["download_bps"] = round(download_bps, 1)
        network["upload_bps"] = round(upload_bps, 1)
        network["download_human"] = format_speed_bps(download_bps)
        network["upload_human"] = format_speed_bps(upload_bps)
        network["download_mbs"] = download_mbs
        network["upload_mbs"] = upload_mbs
        network["download_mbps"] = download_mbs
        network["upload_mbps"] = upload_mbs

        snapshot["last_update"] = datetime.now().strftime("%H:%M:%S")

    def stop(self) -> None:
        """Ask the thread to stop; the worker releases SSH inside its own thread."""
        self._running = False
        self._refresh_requested = True
        self.quit()
        self.wait(_THREAD_STOP_TIMEOUT_MS)


class WolWaitWorker(QThread):
    """After a Wake-on-LAN packet is sent, wait for the NAS to come back up."""

    status_changed = Signal(str)
    nas_online = Signal()
    timed_out = Signal()

    def __init__(
        self,
        config: AppConfig,
        timeout: int = 120,
        poll_interval: int = 3,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._timeout = timeout
        self._poll_interval = poll_interval
        self._running = True

    def run(self) -> None:  # noqa: D102 - Qt override
        self.status_changed.emit("Aguardando NAS responder...")

        start_ts = time.monotonic()
        while self._running:
            elapsed = int(time.monotonic() - start_ts)
            if elapsed >= self._timeout:
                break
            self.status_changed.emit(f"Aguardando NAS ligar... ({elapsed}s / {self._timeout}s)")
            ssh = SSHClient(
                host=self._config.host,
                port=self._config.port,
                username=self._config.username,
                password=self._config.password,
                key_path=self._config.ssh_key_path,
                timeout=_WOL_SSH_TIMEOUT,
                strict_host_key=bool(getattr(self._config, "ssh_strict_host_key", True)),
                allow_agent=bool(getattr(self._config, "ssh_allow_agent", False)),
            )
            try:
                if ssh.connect():
                    if self._running:
                        self.nas_online.emit()
                    return
            except Exception:  # noqa: BLE001 - keep polling regardless of error
                pass
            finally:
                ssh.disconnect()

            if (time.monotonic() - start_ts) >= self._timeout:
                break
            steps = self._poll_interval * 10
            for _ in range(steps):
                if not self._running:
                    break
                self.msleep(100)

        if self._running:
            self.timed_out.emit()

    def stop(self) -> None:
        """Ask the thread to stop waiting."""
        self._running = False
        self.quit()
        self.wait(_THREAD_STOP_TIMEOUT_MS)


class ActionWorker(QThread):
    """Execute a single remote action (shutdown/reboot/Docker/WoL check)."""

    started_action = Signal(str)
    finished_ok = Signal(str)
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        action: Callable[[SSHClient], Any],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._action = action
        self._running = True

    def run(self) -> None:  # noqa: D102 - Qt override
        ssh = SSHClient(
            host=self._config.host,
            port=self._config.port,
            username=self._config.username,
            password=self._config.password,
            key_path=self._config.ssh_key_path,
            timeout=_ACTION_SSH_TIMEOUT,
            strict_host_key=bool(getattr(self._config, "ssh_strict_host_key", True)),
            allow_agent=bool(getattr(self._config, "ssh_allow_agent", False)),
        )

        try:
            self.started_action.emit("Executando comando na NAS...")

            if not ssh.connect():
                logger.warning("Falha na conexão SSH antes de executar a ação remota: %s", ssh.last_error)
                if self._running:
                    self.failed.emit(ssh.last_error or "Não foi possível conectar à NAS via SSH.")
                return

            result = self._action(ssh)

            if self._running:
                self.result_ready.emit(result)
                self.finished_ok.emit(result if isinstance(result, str) else "Comando concluído.")

        except SSHConnectionError as exc:
            if self._running:
                self.failed.emit(str(exc))

        except Exception as exc:  # noqa: BLE001
            logger.exception("Falha ao executar ação remota")
            if self._running:
                self.failed.emit(str(exc))

        finally:
            ssh.disconnect()

    def stop(self) -> None:
        """Stop worker execution safely."""
        self._running = False
        self.quit()
        self.wait(_THREAD_STOP_TIMEOUT_MS)


class ConnectionTestWorker(QThread):
    """Asynchronously test SSH connectivity for SettingsDialog and OnboardingDialog."""

    completed = Signal(bool, str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = config

    def run(self) -> None:  # noqa: D102 - Qt override
        ok, msg = ConfigManager().test_connection(self._config)
        self.completed.emit(ok, msg)


class NetworkDiscoveryWorker(QThread):
    """Asynchronously scan the local /24 network for SSH-capable NAS servers."""

    finished_scan = Signal(list)

    def __init__(self, ssh_port: int = 22, parent=None) -> None:
        super().__init__(parent)
        self._ssh_port = int(ssh_port or 22)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:  # noqa: D102 - Qt override
        try:
            from core.network_discovery import discover_lan_nas_devices

            devices = discover_lan_nas_devices(
                ssh_port=self._ssh_port,
                cancel_check=lambda: self._cancelled,
            )
            if not self._cancelled:
                self.finished_scan.emit(devices)
        except Exception as exc:
            logger.debug("Erro no scan de rede LAN: %s", exc)
            if not self._cancelled:
                self.finished_scan.emit([])


class UpdateCheckWorker(QThread):
    """Non-blocking GitHub Releases update checker."""

    update_available = Signal(str, str)  # (latest_tag, release_url)

    def __init__(self, repo: str, current_version: str, parent=None) -> None:
        super().__init__(parent)
        self._repo = (repo or "").strip()
        self._current_version = (current_version or "").strip().lstrip("vV")

    def run(self) -> None:  # noqa: D102 - Qt override
        if not self._repo or "/" not in self._repo:
            return
        try:
            import tools_dialogs

            res = tools_dialogs.check_github_latest_release(self._repo, timeout=4.0)
            if not res:
                return
            latest_tag, html_url = res
            clean_latest = latest_tag.lstrip("vV")
            if clean_latest and clean_latest != self._current_version:
                self.update_available.emit(latest_tag, html_url)
        except Exception as exc:
            logger.debug("Erro ao verificar atualizações no GitHub: %s", exc)
