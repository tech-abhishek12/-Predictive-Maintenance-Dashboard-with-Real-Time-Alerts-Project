"""Consumes sensor readings, predicts failures and raises alerts.

Usage: python -m pdm.scorer
"""

import logging
import threading
from collections.abc import Callable
from typing import Any

import numpy as np

from pdm.alerts import AlertDispatcher, AlertPolicy
from pdm.bus import Bus, KafkaBus, Subscription
from pdm.config import (
    TOPIC_EVENTS,
    TOPIC_PREDICTIONS,
    TOPIC_READINGS,
    AlertSettings,
    load_settings,
)
from pdm.features import HOUR, MIN_HISTORY, WINDOW, compute_features
from pdm.model import FailureModel, Prediction
from pdm.sensors import SENSOR_KEYS, clean_reading
from pdm.service import start_service

log = logging.getLogger(__name__)

CONSUMER_GROUP = "scorer"
REFERENCE_READINGS = 24 * HOUR
DRIFT_LIMIT = 3.0  # shift of the daily mean, in standard deviations of the reference day
DRIFT_MAX_PROBABILITY = 0.2
STUCK_READINGS = HOUR
TOP_DRIVERS = 3
MIN_DRIVER_CONTRIBUTION = 0.1  # log-odds


class MachineState:
    """Recent history and alert state of one machine during one run."""

    def __init__(self, run_id: int, settings: AlertSettings) -> None:
        self.run_id = run_id
        self.policy = AlertPolicy(settings)
        self.count = 0
        self.window = np.full((WINDOW, len(SENSOR_KEYS)), np.nan)
        self._reference: tuple[np.ndarray, np.ndarray] | None = None

    def add(self, values: np.ndarray) -> None:
        """Append a cleaned reading, and keep the first full day as the reference."""
        self.window[:-1] = self.window[1:]
        self.window[-1] = values
        self.count += 1
        if self.count == REFERENCE_READINGS:
            day = np.ma.masked_invalid(self.window[-REFERENCE_READINGS:])
            self._reference = (day.mean(axis=0).filled(np.nan), day.std(axis=0).filled(np.nan))

    def stuck_sensors(self) -> list[str]:
        """Sensors repeating exactly the same value, which real signals never do."""
        if self.count < STUCK_READINGS:
            return []
        recent = self.window[-STUCK_READINGS:]
        return _names((recent == recent[-1]).all(axis=0))

    def drifting_sensors(self) -> list[str]:
        """Sensors whose daily mean moved far from the first day of this run."""
        if self._reference is None or self.count < 2 * REFERENCE_READINGS:
            return []
        mean, std = self._reference
        today = np.ma.masked_invalid(self.window[-REFERENCE_READINGS:]).mean(axis=0).filled(np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            return _names(np.abs(today - mean) / std > DRIFT_LIMIT)


class Scorer:
    """Turns batches of raw readings into predictions, events and alerts."""

    def __init__(
        self,
        model: FailureModel,
        settings: AlertSettings,
        publish: Callable[[str, str, dict[str, Any]], None],
        send_alert: Callable[[dict[str, Any]], None],
    ) -> None:
        self._model = model
        self._settings = settings
        self._publish = publish
        self._send_alert = send_alert
        self._machines: dict[str, MachineState] = {}

    def process(self, readings: list[dict[str, Any]]) -> None:
        """Score a batch. The model runs once per batch to keep up with fast streams."""
        accepted = []
        windows = []
        for reading in readings:
            if not _is_valid(reading):
                log.warning("Skipped invalid reading: %.200s", reading)
                continue
            state = self._state_for(reading)
            values = clean_reading(reading["sensors"])
            state.add(values)
            quality = {
                "missing": _names(np.isnan(values)),
                "stuck": state.stuck_sensors(),
                "drifting": state.drifting_sensors(),
            }
            scorable = state.count >= MIN_HISTORY
            if scorable:
                windows.append(state.window.copy())
            accepted.append((reading, state, values, quality, scorable))

        predictions = iter(
            self._model.predict(compute_features(np.stack(windows))) if windows else []
        )
        for reading, state, values, quality, scorable in accepted:
            prediction = next(predictions) if scorable else None
            self._emit(reading, state, values, quality, prediction)

    def _state_for(self, reading: dict[str, Any]) -> MachineState:
        """Return the machine's state, starting afresh after a repair."""
        machine_id, run_id = reading["machine_id"], reading["run_id"]
        state = self._machines.get(machine_id)
        if state is None or state.run_id != run_id:
            state = self._machines[machine_id] = MachineState(run_id, self._settings)
        return state

    def _emit(
        self,
        reading: dict[str, Any],
        state: MachineState,
        values: np.ndarray,
        quality: dict[str, list[str]],
        prediction: Prediction | None,
    ) -> None:
        machine_id = reading["machine_id"]
        base = {key: reading[key] for key in ("machine_id", "run_id", "timestamp")}
        level = None
        if prediction:
            level = state.policy.update(prediction.probability)
            if prediction.probability > DRIFT_MAX_PROBABILITY:
                # With elevated risk, a moving sensor is more likely a real fault.
                quality["drifting"] = []

        self._publish(
            TOPIC_PREDICTIONS,
            machine_id,
            {
                **base,
                "sensors": {
                    key: None if np.isnan(value) else float(value)
                    for key, value in zip(SENSOR_KEYS, values)
                },
                "probability": prediction.probability if prediction else None,
                "contributions": prediction.contributions if prediction else None,
                "alert_level": state.policy.active_level,
                "quality": quality,
            },
        )
        if level and prediction:
            alert = {
                **base,
                "type": "alert",
                "level": level,
                "probability": prediction.probability,
                "drivers": main_drivers(prediction),
            }
            self._publish(TOPIC_EVENTS, machine_id, alert)
            self._send_alert(alert)
        if reading.get("event") in ("failure", "maintenance"):
            event = {**base, "type": reading["event"], "failure_mode": reading.get("failure_mode")}
            self._publish(TOPIC_EVENTS, machine_id, event)


def main_drivers(prediction: Prediction) -> list[str]:
    """Sensors that raise the risk most, strongest first."""
    ranked = sorted(prediction.contributions.items(), key=lambda item: item[1], reverse=True)
    return [key for key, value in ranked[:TOP_DRIVERS] if value >= MIN_DRIVER_CONTRIBUTION]


def run_scorer(bus: Bus, subscription: Subscription, scorer: Scorer, stop: threading.Event) -> None:
    """Process batches until stopped. Offsets are committed only after the output is stored."""
    while not stop.is_set():
        if messages := subscription.poll(timeout_seconds=1.0):
            scorer.process([message.value for message in messages])
            bus.flush()
            subscription.commit()
    subscription.close()


def _names(flags: np.ndarray) -> list[str]:
    return [key for key, flag in zip(SENSOR_KEYS, flags) if flag]


def _is_valid(reading: dict[str, Any]) -> bool:
    return (
        isinstance(reading.get("machine_id"), str)
        and isinstance(reading.get("run_id"), int)
        and isinstance(reading.get("timestamp"), str)
        and isinstance(reading.get("sensors"), dict)
    )


def main() -> None:
    stop = start_service()
    settings = load_settings()
    model = FailureModel.load(settings.model_dir)
    log.info("Loaded model %s", model.metadata["version"])
    bus = KafkaBus(settings.kafka_servers)
    dispatcher = AlertDispatcher(settings.alerts)
    scorer = Scorer(model, settings.alerts, bus.publish, dispatcher.send)
    run_scorer(bus, bus.subscribe([TOPIC_READINGS], CONSUMER_GROUP), scorer, stop)
    dispatcher.close()


if __name__ == "__main__":
    main()
