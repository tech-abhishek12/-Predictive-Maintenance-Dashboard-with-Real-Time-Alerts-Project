"""Runtime settings, read once from environment variables."""

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

READING_INTERVAL_MINUTES = 10
READINGS_PER_HOUR = 60 // READING_INTERVAL_MINUTES
PREDICTION_HORIZON_HOURS = 24

TOPIC_READINGS = "sensor-readings"
TOPIC_PREDICTIONS = "predictions"
TOPIC_EVENTS = "machine-events"


def _env(name: str, default: str) -> str:
    """Treat an empty variable like an unset one, as docker compose passes blanks."""
    return os.environ.get(name) or default


@dataclass(frozen=True)
class AlertSettings:
    """When an alert fires and where it is delivered."""

    threshold: float = 0.7
    critical_threshold: float = 0.9
    clear_threshold: float = 0.4
    confirmations: int = 3
    webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)
    smtp_starttls: bool = True
    email_from: str = "alerts@example.com"
    email_to: str = ""

    def __post_init__(self) -> None:
        if not 0 < self.clear_threshold < self.threshold <= self.critical_threshold <= 1:
            raise ValueError("Alert thresholds must satisfy 0 < clear < threshold <= critical <= 1")
        if self.confirmations < 1:
            raise ValueError("ALERT_CONFIRMATIONS must be at least 1")


@dataclass(frozen=True)
class Settings:
    """Settings shared by every service."""

    kafka_servers: str = "localhost:9092"
    model_dir: Path = PROJECT_ROOT / "models"
    machine_count: int = 12
    tick_seconds: float = 1.0
    simulator_seed: int = 7
    alerts: AlertSettings = field(default_factory=AlertSettings)


def load_settings() -> Settings:
    """Build settings from the environment, falling back to the defaults above."""
    threshold = float(_env("ALERT_THRESHOLD", "0.7"))
    alerts = AlertSettings(
        threshold=threshold,
        critical_threshold=float(_env("ALERT_CRITICAL_THRESHOLD", str(max(0.9, threshold)))),
        clear_threshold=float(_env("ALERT_CLEAR_THRESHOLD", str(min(0.4, threshold / 2)))),
        confirmations=int(_env("ALERT_CONFIRMATIONS", "3")),
        webhook_url=_env("ALERT_WEBHOOK_URL", ""),
        smtp_host=_env("SMTP_HOST", ""),
        smtp_port=int(_env("SMTP_PORT", "587")),
        smtp_user=_env("SMTP_USER", ""),
        smtp_password=_env("SMTP_PASSWORD", ""),
        smtp_starttls=_env("SMTP_STARTTLS", "true").lower() == "true",
        email_from=_env("ALERT_EMAIL_FROM", "alerts@example.com"),
        email_to=_env("ALERT_EMAIL_TO", ""),
    )
    return Settings(
        kafka_servers=_env("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
        model_dir=Path(_env("MODEL_DIR", str(PROJECT_ROOT / "models"))),
        machine_count=int(_env("MACHINE_COUNT", "12")),
        tick_seconds=float(_env("TICK_SECONDS", "1.0")),
        simulator_seed=int(_env("SIMULATOR_SEED", "7")),
        alerts=alerts,
    )
