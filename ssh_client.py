"""
ssh_client.py
=============

Thin, robust wrapper around :mod:`paramiko` used to talk to the OpenMediaVault
NAS. All remote data collection in the application goes through this class.
"""

from __future__ import annotations

import base64
import errno
import hashlib
import logging
import os
import select
import socket
import time
from pathlib import Path
from typing import Any, Optional, Tuple

import paramiko

import i18n
import paths

logger = logging.getLogger("nasmonitor.ssh")


def classify_ssh_error(
    exc: BaseException,
    host: str,
    port: int = 22,
    username: str = "",
    key_path: str = "",
) -> Tuple[str, str]:
    """Translate raw socket/Paramiko exceptions into clear, localized, actionable user messages.

    Returns ``(error_kind, friendly_message)``.
    """
    h = (host or "").strip() or "(não informado)"
    u = (username or "").strip() or "root"
    err_text = str(exc or "").strip()
    low = err_text.lower()
    err_no = getattr(exc, "errno", None)

    if isinstance(exc, paramiko.BadHostKeyException):
        return ("host_key", i18n.tr("ssh.err.host_key", host=h))

    if isinstance(exc, paramiko.PasswordRequiredException):
        return ("key_passphrase", i18n.tr("ssh.err.key_passphrase", key_path=key_path))

    if isinstance(exc, paramiko.AuthenticationException):
        return ("auth", i18n.tr("ssh.err.auth", user=u, host=h))

    if isinstance(exc, FileNotFoundError):
        return ("key_not_found", i18n.tr("ssh.err.key_not_found", key_path=key_path))

    if isinstance(exc, socket.gaierror) or "name or service not known" in low or "getaddrinfo failed" in low or "nodename nor servname" in low:
        return ("dns_not_found", i18n.tr("ssh.err.dns", host=h))

    if isinstance(exc, ConnectionRefusedError) or err_no == errno.ECONNREFUSED or "connection refused" in low:
        return ("connection_refused", i18n.tr("ssh.err.refused", host=h, port=port))

    if (
        isinstance(exc, (TimeoutError, socket.timeout))
        or err_no == errno.ETIMEDOUT
        or "timed out" in low
        or "timeout" in low
    ):
        return ("timeout", i18n.tr("ssh.err.timeout", host=h, port=port))

    if (
        err_no in (errno.EHOSTUNREACH, errno.ENETUNREACH)
        or "no route to host" in low
        or "network is unreachable" in low
        or "host is unreachable" in low
    ):
        return ("host_unreachable", i18n.tr("ssh.err.unreachable", host=h))

    if "not a valid" in low and "key" in low:
        return ("key_invalid", i18n.tr("ssh.err.key_invalid", key_path=key_path))

    if "banner" in low or "reset by peer" in low or "connection reset" in low:
        return ("banner", i18n.tr("ssh.err.banner", host=h, port=port))

    detail = f" ({err_text})" if err_text else ""
    return ("network", i18n.tr("ssh.err.network", host=h, port=port, detail=detail))


def _host_key_entry_name(host: str, port: int) -> str:
    h = (host or "").strip()
    return f"[{h}]:{port}" if int(port) != 22 else h


def format_key_fingerprint(key: paramiko.PKey) -> str:
    """Return OpenSSH-style SHA256 fingerprint string for a PKey."""
    digest = hashlib.sha256(key.asbytes()).digest()
    b64 = base64.b64encode(digest).decode("ascii").rstrip("=")
    return f"SHA256:{b64}"


def get_saved_host_fingerprint(
    host: str,
    port: int = 22,
    known_hosts_path: Optional[Path] = None,
) -> str:
    """Return saved TOFU fingerprint for ``host:port`` or empty string if unknown."""
    kh_path = known_hosts_path or paths.get_known_hosts_path()
    if not kh_path.exists():
        return ""
    try:
        hk = paramiko.HostKeys(str(kh_path))
        entry = hk.lookup(_host_key_entry_name(host, port)) or hk.lookup(host)
        if entry:
            for _ktype, pkey in entry.items():
                return f"{pkey.get_name()} · {format_key_fingerprint(pkey)}"
    except Exception as exc:
        logger.debug("Erro ao ler known_hosts: %s", exc)
    return ""


def reset_saved_host_key(
    host: str,
    port: int = 22,
    known_hosts_path: Optional[Path] = None,
) -> bool:
    """Remove saved TOFU host key for ``host:port`` so the next connection re-trusts it."""
    kh_path = known_hosts_path or paths.get_known_hosts_path()
    if not kh_path.exists():
        return False
    try:
        hk = paramiko.HostKeys(str(kh_path))
        removed = False
        for name in (_host_key_entry_name(host, port), host):
            if name in hk:
                del hk[name]
                removed = True
        if removed:
            hk.save(str(kh_path))
        return removed
    except Exception as exc:
        logger.warning("Falha ao remover host key de %s: %s", host, exc)
        return False


class _TofuHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    """Trust On First Use (TOFU): trust & persist new host keys; reject changed keys."""

    def __init__(self, known_hosts_path: Path) -> None:
        self._path = known_hosts_path

    def missing_host_key(self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        try:
            client.save_host_keys(str(self._path))
            try:
                os.chmod(self._path, 0o600)
            except OSError:
                pass
            logger.info(
                "SSH TOFU: chave do servidor %s salva (%s %s).",
                hostname,
                key.get_name(),
                format_key_fingerprint(key),
            )
        except OSError as exc:
            logger.warning("Não foi possível salvar known_hosts em %s: %s", self._path, exc)


class SSHConnectionError(Exception):
    """Raised when a connection to the remote host cannot be established or is lost."""


class SSHClient:
    """Manage a single SSH connection to the NAS and run commands on it.

    Parameters
    ----------
    host:
        Hostname or IP address of the NAS.
    port:
        SSH port (default ``22``).
    username:
        SSH username (e.g. ``root``).
    password:
        SSH password (or key passphrase when ``key_path`` is provided).
    key_path:
        Optional path to a private SSH key (e.g. ``~/.ssh/id_ed25519``).
    timeout:
        Connection / command timeout in seconds.
    """

    def __init__(
        self,
        host: str,
        port: int = 22,
        username: str = "root",
        password: str = "",
        key_path: str = "",
        timeout: float = 10.0,
        strict_host_key: bool = True,
        known_hosts_path: Optional[Path] = None,
        allow_agent: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.key_path = (key_path or "").strip()
        self.timeout = timeout
        self.strict_host_key = bool(strict_host_key)
        self.allow_agent = bool(allow_agent)
        self._known_hosts_path = known_hosts_path or paths.get_known_hosts_path()
        self._client: Optional[paramiko.SSHClient] = None
        self.last_error: str = ""
        self.last_error_kind: str = ""  # "", "missing_credentials", "auth", "host_key", "banner", "network"

    # ------------------------------------------------------------------ #
    # Connection lifecycle
    # ------------------------------------------------------------------ #
    def connect(self) -> bool:
        """Open the SSH connection.

        Returns
        -------
        bool
            ``True`` if the connection succeeded, ``False`` otherwise.
        """
        if self.is_connected():
            self.last_error = ""
            self.last_error_kind = ""
            return True

        self.disconnect()

        if not (self.host or "").strip():
            self.last_error_kind = "missing_host"
            self.last_error = i18n.tr("ssh.err.missing_host")
            return False

        if not (self.username or "").strip():
            self.last_error_kind = "missing_username"
            self.last_error = i18n.tr("ssh.err.missing_user")
            return False

        if not self.password and not self.key_path and not self.allow_agent:
            self.last_error_kind = "missing_credentials"
            self.last_error = i18n.tr("ssh.err.missing_creds", host=self.host)
            return False

        expanded_key = ""
        if self.key_path:
            expanded_key = str(Path(self.key_path).expanduser())
            if not Path(expanded_key).exists():
                self.last_error_kind = "key_not_found"
                self.last_error = i18n.tr("ssh.err.key_not_found", key_path=expanded_key)
                return False

        client = paramiko.SSHClient()
        if self.strict_host_key:
            if self._known_hosts_path.exists():
                try:
                    client.load_host_keys(str(self._known_hosts_path))
                except Exception as exc:
                    logger.warning("Falha ao carregar known_hosts (%s): %s", self._known_hosts_path, exc)
            client.set_missing_host_key_policy(_TofuHostKeyPolicy(self._known_hosts_path))
        else:
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        connect_kwargs: dict[str, Any] = {
            "hostname": self.host,
            "port": self.port,
            "username": self.username,
            "timeout": self.timeout,
            "banner_timeout": self.timeout,
            "auth_timeout": self.timeout,
            "compress": True,
            "disabled_algorithms": None,
            "allow_agent": self.allow_agent,
            "look_for_keys": self.allow_agent,
        }

        if expanded_key:
            connect_kwargs["key_filename"] = expanded_key
            if self.password:
                connect_kwargs["passphrase"] = self.password
        elif self.password:
            connect_kwargs["password"] = self.password

        try:
            client.connect(**connect_kwargs)
            transport = client.get_transport()
            if transport:
                transport.set_keepalive(30)
            self._client = client
            self.last_error = ""
            self.last_error_kind = ""
            logger.info("Conexão SSH estabelecida com %s@%s:%s", self.username, self.host, self.port)
            return True
        except paramiko.BadHostKeyException as exc:
            logger.error(
                "ALERTA DE SEGURANÇA SSH: chave do servidor %s mudou! Esperada=%s Recebida=%s",
                self.host,
                format_key_fingerprint(exc.expected_key),
                format_key_fingerprint(exc.key),
            )
            self._client = None
            self.last_error_kind, self.last_error = classify_ssh_error(
                exc, self.host, self.port, self.username, expanded_key
            )
            return False
        except (
            paramiko.AuthenticationException,
            paramiko.PasswordRequiredException,
            paramiko.SSHException,
            socket.error,
            OSError,
        ) as exc:
            logger.warning("Falha na conexão SSH [%s@%s:%s]: %s", self.username, self.host, self.port, exc)
            self._client = None
            self.last_error_kind, self.last_error = classify_ssh_error(
                exc, self.host, self.port, self.username, expanded_key
            )
            return False

    def disconnect(self) -> None:
        """Close the SSH connection, if open."""
        if self._client is not None:
            try:
                self._client.close()
            except Exception as exc:
                logger.debug("Exceção ignorada durante fechamento da conexão SSH: %s", exc)
            finally:
                self._client = None
                logger.info("Conexão SSH com %s encerrada.", self.host)

    def is_connected(self) -> bool:
        """Return ``True`` if the underlying transport is active."""
        if self._client is None:
            return False
        try:
            transport = self._client.get_transport()
            return bool(transport and transport.is_active())
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # Command execution
    # ------------------------------------------------------------------ #
    def run(
        self,
        command: str,
        timeout: Optional[float] = None,
        retry: bool = True,
    ) -> Tuple[str, str, int]:
        """Execute ``command`` on the remote host with multiplexed stdout/stderr and hard deadline.

        Parameters
        ----------
        retry:
            When ``True`` (default, for read-only telemetry), retries once on dropped
            transport. Never retries after a command timeout to avoid re-executing
            non-idempotent actions.
        """
        if not self.is_connected():
            if not self.connect():
                raise SSHConnectionError(f"Não foi possível conectar a {self.host}")

        exec_timeout = timeout if timeout is not None else self.timeout

        try:
            return self._exec(command, exec_timeout)
        except (TimeoutError, socket.timeout) as exc:
            logger.warning(
                "Timeout na execução do comando SSH [%s@%s] após %.1fs (sem reexecução).",
                self.username,
                self.host,
                exec_timeout,
            )
            raise SSHConnectionError(
                f"Tempo esgotado ({exec_timeout:.0f}s) ao executar comando em {self.host}"
            ) from exc
        except (paramiko.SSHException, socket.error, OSError) as exc:
            if not retry:
                raise SSHConnectionError(f"Erro SSH em {self.host}: {exc}") from exc
            logger.warning(
                "Falha na execução do comando SSH [%s@%s]: %s. Tentando reconectar...",
                self.username,
                self.host,
                exc,
            )
            self.disconnect()

            # Tentativa única de reconexão para comandos seguros
            if self.connect():
                try:
                    return self._exec(command, exec_timeout)
                except Exception as retry_exc:
                    logger.error("Falha na reexecução do comando após reconexão: %s", retry_exc)
                    self.disconnect()
                    raise SSHConnectionError(f"Erro ao executar comando após reconexão: {retry_exc}") from retry_exc

            raise SSHConnectionError(f"Conexão perdida com {self.host} ao executar comando: {exc}") from exc

    def _exec(self, command: str, timeout: float) -> Tuple[str, str, int]:
        """Run ``command`` reading stdout and stderr concurrently to prevent buffer deadlocks."""
        if self._client is None:
            raise SSHConnectionError("Cliente SSH não inicializado.")

        transport = self._client.get_transport()
        if transport is None or not transport.is_active():
            raise SSHConnectionError("Transporte SSH inativo.")

        channel = transport.open_session(timeout=timeout)
        try:
            channel.settimeout(min(1.0, max(0.2, timeout)))
            channel.exec_command(command)
            channel.shutdown_write()

            deadline = time.monotonic() + float(timeout)
            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []

            while True:
                got_data = False
                while channel.recv_ready():
                    chunk = channel.recv(65536)
                    if not chunk:
                        break
                    out_chunks.append(chunk)
                    got_data = True
                while channel.recv_stderr_ready():
                    chunk = channel.recv_stderr(65536)
                    if not chunk:
                        break
                    err_chunks.append(chunk)
                    got_data = True

                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"SSH command timed out after {timeout}s")

                if not got_data:
                    try:
                        select.select([channel], [], [], min(0.15, remaining))
                    except (OSError, ValueError):
                        time.sleep(min(0.05, remaining))

            # Final drain
            while channel.recv_ready():
                chunk = channel.recv(65536)
                if not chunk:
                    break
                out_chunks.append(chunk)
            while channel.recv_stderr_ready():
                chunk = channel.recv_stderr(65536)
                if not chunk:
                    break
                err_chunks.append(chunk)

            exit_code = channel.recv_exit_status()
            out = b"".join(out_chunks).decode("utf-8", errors="replace").strip()
            err = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
            return out, err, exit_code
        finally:
            try:
                channel.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    # Context manager support
    # ------------------------------------------------------------------ #
    def __enter__(self) -> "SSHClient":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.disconnect()
