"""Decides when to alert and delivers alerts by webhook and email."""

import logging
import queue
import smtplib
import threading
import time
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any

import httpx

from pdm.config import PREDICTION_HORIZON_HOURS, AlertSettings

log = logging.getLogger(__name__)

WARNING = "warning"
CRITICAL = "critical"


class AlertPolicy:
    """Alert state of one machine.

    An alert needs several consecutive readings above the threshold, so a single
    noisy prediction cannot fire it. Each level then fires once, until the
    probability stays below the clear threshold for equally many readings.
    """

    def __init__(self, settings: AlertSettings) -> None:
        self._settings = settings
        self.reset()

    def reset(self) -> None:
        """Forget everything, for example after the machine was repaired."""
        self.active_level: str | None = None
        self._above_warning = 0
        self._above_critical = 0
        self._below_clear = 0

    def update(self, probability: float) -> str | None:
        """Register a prediction and return the level of a new alert, if any."""
        settings = self._settings
        self._above_warning = self._above_warning + 1 if probability >= settings.threshold else 0
        self._above_critical = (
            self._above_critical + 1 if probability >= settings.critical_threshold else 0
        )
        self._below_clear = self._below_clear + 1 if probability < settings.clear_threshold else 0

        if self._below_clear >= settings.confirmations:
            self.active_level = None
        elif self._above_critical >= settings.confirmations and self.active_level != CRITICAL:
            self.active_level = CRITICAL
            return CRITICAL
        elif self._above_warning >= settings.confirmations and self.active_level is None:
            self.active_level = WARNING
            return WARNING
        return None


def format_alert(alert: dict[str, Any]) -> tuple[str, str]:
    """Return a subject line and message body for an alert event."""
    subject = f"[{alert['level'].upper()}] {alert['machine_id']} may fail within 24 h"
    body = (
        f"Machine: {alert['machine_id']}\n"
        f"Failure probability (next {PREDICTION_HORIZON_HOURS} h): {alert['probability']:.0%}\n"
        f"Main drivers: {', '.join(alert['drivers']) or 'none identified'}\n"
        f"Machine time: {alert['timestamp']}\n"
        "Recommended action: inspect the machine and plan maintenance."
    )
    return subject, body


def send_webhook(settings: AlertSettings, alert: dict[str, Any]) -> None:
    """POST the alert as JSON. `text` suits Slack and `content` suits Discord."""
    subject, body = format_alert(alert)
    message = f"{subject}\n{body}"
    payload = {"text": message, "content": message, "alert": alert}
    httpx.post(settings.webhook_url, json=payload, timeout=10).raise_for_status()


def send_email(settings: AlertSettings, alert: dict[str, Any]) -> None:
    """Send the alert through the configured SMTP server."""
    message = EmailMessage()
    message["Subject"], body = format_alert(alert)
    message["From"] = settings.email_from
    message["To"] = settings.email_to
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
        if settings.smtp_starttls:
            server.starttls()
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(message)


class AlertDispatcher:
    """Delivers alerts on a background thread so slow receivers never block scoring."""

    MAX_ATTEMPTS = 3

    def __init__(self, settings: AlertSettings, retry_delay_seconds: float = 2.0) -> None:
        self._settings = settings
        self._retry_delay = retry_delay_seconds
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1000)
        self._channels: dict[str, Callable[[AlertSettings, dict[str, Any]], None]] = {}
        if settings.webhook_url:
            self._channels["webhook"] = send_webhook
        if settings.smtp_host and settings.email_to:
            self._channels["email"] = send_email
        if not self._channels:
            log.warning("No webhook or email configured: alerts go to the log and dashboard only")
        self._thread = threading.Thread(target=self._run, name="alert-dispatcher", daemon=True)
        self._thread.start()

    def send(self, alert: dict[str, Any]) -> None:
        """Log the alert and queue it for delivery."""
        log.warning("ALERT %s", format_alert(alert)[0])
        try:
            self._queue.put_nowait(alert)
        except queue.Full:
            log.error("Alert queue is full, notification dropped: %s", alert)

    def close(self, timeout: float = 15.0) -> None:
        """Deliver what is queued, then stop."""
        self._queue.put(None)
        self._thread.join(timeout)

    def _run(self) -> None:
        while (alert := self._queue.get()) is not None:
            for name, deliver in self._channels.items():
                self._deliver_with_retry(name, deliver, alert)

    def _deliver_with_retry(self, name: str, deliver: Callable, alert: dict[str, Any]) -> None:
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            try:
                deliver(self._settings, alert)
                log.info("Alert for %s delivered by %s", alert["machine_id"], name)
                return
            except (httpx.HTTPError, httpx.InvalidURL, smtplib.SMTPException, OSError) as error:
                # Webhook URLs often contain a secret, so only the error type is logged.
                reason = type(error).__name__
                log.warning("%s delivery attempt %d failed: %s", name, attempt, reason)
                if attempt < self.MAX_ATTEMPTS:
                    time.sleep(self._retry_delay * attempt)
        log.error("Giving up on %s delivery for %s", name, alert["machine_id"])
