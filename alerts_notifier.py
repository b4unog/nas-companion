"""
alerts_notifier.py
==================

Non-blocking external notification dispatcher for NAS Monitor v4.0.0.

Sends critical NAS alerts (disk overheating, SMART degradation, kernel I/O,
RAID degradation, NAS offline, high CPU/RAM) to Telegram, Discord, and/or
generic Webhook / ntfy.sh endpoints using only the Python standard library,
with monotonic per-alert cooldown deduplication and strict HTTP(S) validation.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Tuple

import paths
from config import AppConfig

logger = logging.getLogger("nasmonitor.alerts")


def _validate_http_url(url: str) -> Tuple[bool, str]:
    """Ensure alert webhook URLs only use http:// or https:// with a valid host."""
    cleaned = (url or "").strip()
    if not cleaned:
        return False, "URL vazia"
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except ValueError as exc:
        return False, f"URL inválida: {exc}"
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False, "Apenas URLs http:// ou https:// são permitidas"
    return True, cleaned


def sanitize_http_header(value: str) -> str:
    """Sanitize a string for HTTP/1.1 header safety (ASCII-only, no CR/LF)."""
    text = (value or "").replace("—", "-").replace("–", "-")
    text = text.replace("\r", " ").replace("\n", " ")
    normalized = unicodedata.normalize("NFKD", text)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    ascii_only = re.sub(r"\s+", " ", ascii_only).strip()
    return ascii_only or "NAS Monitor"


def _mask_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def _user_agent() -> str:
    return f"NASCompanion/{paths.APP_VERSION}"


def _post_json(
    url: str,
    payload: Dict[str, Any],
    timeout: float = 8.0,
    secret_to_mask: str = "",
) -> Tuple[bool, str]:
    ok_url, safe_or_err = _validate_http_url(url)
    if not ok_url:
        return False, safe_or_err
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        safe_or_err,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": _user_agent(),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            return (200 <= code < 300), f"HTTP {code}"
    except urllib.error.HTTPError as exc:
        return False, _mask_secret(f"HTTP {exc.code}: {exc.reason}", secret_to_mask)
    except Exception as exc:
        return False, _mask_secret(str(exc), secret_to_mask)


def _post_text(url: str, title: str, message: str, timeout: float = 8.0) -> Tuple[bool, str]:
    """Post plain text (ideal for ntfy.sh) or JSON if URL looks like a generic webhook."""
    ok_url, safe_or_err = _validate_http_url(url)
    if not ok_url:
        return False, safe_or_err
    parsed = urllib.parse.urlparse(safe_or_err)
    host_l = (parsed.hostname or "").lower()
    is_ntfy = host_l == "ntfy.sh" or host_l.endswith(".ntfy.sh") or host_l.startswith("ntfy.")
    if is_ntfy:
        req = urllib.request.Request(
            safe_or_err,
            data=message.encode("utf-8"),
            headers={
                "Title": sanitize_http_header(title),
                "Priority": "high",
                "User-Agent": _user_agent(),
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = getattr(resp, "status", 200)
                return (200 <= code < 300), f"HTTP {code}"
        except urllib.error.HTTPError as exc:
            return False, f"HTTP {exc.code}: {exc.reason}"
        except Exception as exc:
            return False, str(exc)
    return _post_json(
        safe_or_err,
        {"source": "NAS Monitor", "title": title, "message": message},
        timeout=timeout,
    )


def send_alert_sync(config: AppConfig, title: str, message: str) -> List[Tuple[str, bool, str]]:
    """Deliver ``title`` / ``message`` to every configured external channel synchronously."""
    results: List[Tuple[str, bool, str]] = []
    full_text = f"⚠️ {title}\n{message}"

    # 1. Telegram Bot API
    tg_token = (getattr(config, "alert_telegram_token", "") or "").strip()
    tg_chat = (getattr(config, "alert_telegram_chat_id", "") or "").strip()
    if tg_token and tg_chat:
        url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
        ok, info = _post_json(url, {"chat_id": tg_chat, "text": full_text}, secret_to_mask=tg_token)
        results.append(("Telegram", ok, info))

    # 2. Discord Webhook
    discord_url = (getattr(config, "alert_discord_url", "") or "").strip()
    if discord_url:
        ok, info = _post_json(
            discord_url,
            {
                "username": "NAS Monitor",
                "embeds": [
                    {
                        "title": f"⚠️ {title}",
                        "description": message,
                        "color": 0xFF5C5C,
                    }
                ],
            },
            secret_to_mask=discord_url,
        )
        results.append(("Discord", ok, info))

    # 3. Generic Webhook / ntfy.sh
    webhook_url = (getattr(config, "alert_webhook_url", "") or "").strip()
    if webhook_url:
        ok, info = _post_text(webhook_url, title, message)
        results.append(("Webhook / ntfy", ok, info))

    return results


class ExternalAlertDispatcher:
    """Rate-limited asynchronous alert dispatcher to avoid notification spam."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_sent: Dict[str, float] = {}

    @staticmethod
    def has_any_channel(config: AppConfig) -> bool:
        return bool(
            ((config.alert_telegram_token or "").strip() and (config.alert_telegram_chat_id or "").strip())
            or (config.alert_discord_url or "").strip()
            or (config.alert_webhook_url or "").strip()
        )

    def dispatch_alerts(self, config: AppConfig, alerts: Iterable[str], host_label: str = "") -> int:
        """Send newly active alerts (respecting monotonic cooldown) on a daemon thread."""
        if not self.has_any_channel(config):
            return 0

        cooldown_s = max(60, int(getattr(config, "alert_cooldown_minutes", 15) or 15) * 60)
        now = time.monotonic()
        to_send: List[str] = []
        with self._lock:
            for msg in alerts:
                key = f"{host_label}:{msg}"
                last = self._last_sent.get(key)
                if last is None or (now - last) >= cooldown_s:
                    self._last_sent[key] = now
                    to_send.append(msg)

        if not to_send:
            return 0

        title = f"NAS Monitor - {host_label or config.host}"
        body = "\n".join(f"• {m}" for m in to_send)

        def _worker() -> None:
            res = send_alert_sync(config, title, body)
            for chan, ok, info in res:
                if ok:
                    logger.info("Alerta externo enviado via %s (%s).", chan, info)
                else:
                    logger.warning("Falha ao enviar alerta via %s: %s", chan, info)

        threading.Thread(target=_worker, daemon=True).start()
        return len(to_send)
