import json
import smtplib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from pdm.alerts import CRITICAL, WARNING, AlertDispatcher, AlertPolicy
from pdm.config import AlertSettings

ALERT = {
    "type": "alert",
    "machine_id": "machine-01",
    "run_id": 1,
    "timestamp": "2026-01-01T00:00:00+00:00",
    "level": WARNING,
    "probability": 0.82,
    "drivers": ["vibration"],
}


def levels(probabilities):
    policy = AlertPolicy(AlertSettings())
    return [policy.update(probability) for probability in probabilities]


def test_single_spike_does_not_alert():
    assert levels([0.1, 0.95, 0.95, 0.1, 0.95]) == [None] * 5


def test_alerts_once_per_level():
    result = levels([0.7] * 5 + [0.95] * 5)
    assert [level for level in result if level] == [WARNING, CRITICAL]
    assert result[2] == WARNING
    assert result[7] == CRITICAL


def test_rearms_only_after_probability_clears():
    assert levels([0.8] * 3 + [0.5] * 5 + [0.8] * 5).count(WARNING) == 1
    assert levels([0.8] * 3 + [0.1] * 3 + [0.8] * 3).count(WARNING) == 2


def test_inconsistent_thresholds_are_rejected():
    with pytest.raises(ValueError):
        AlertSettings(threshold=0.3, clear_threshold=0.4)


def test_webhook_is_retried_until_delivered():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(500 if len(received) == 1 else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/hook"
    dispatcher = AlertDispatcher(AlertSettings(webhook_url=url), retry_delay_seconds=0)
    dispatcher.send(ALERT)
    dispatcher.close()
    server.shutdown()
    server.server_close()

    assert len(received) == 2
    assert received[1]["alert"] == ALERT
    assert "machine-01" in received[1]["text"]


def test_email_is_sent_with_subject_and_recipient(monkeypatch):
    sent = []

    class FakeSmtp:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("mail.test", 1025)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    settings = AlertSettings(
        smtp_host="mail.test", smtp_port=1025, smtp_starttls=False, email_to="ops@example.com"
    )
    dispatcher = AlertDispatcher(settings)
    dispatcher.send(ALERT)
    dispatcher.close()

    assert sent[0]["To"] == "ops@example.com"
    assert sent[0]["Subject"] == "[WARNING] machine-01 may fail within 24 h"
    assert "82%" in sent[0].get_content()
