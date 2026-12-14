"""In-memory view of the fleet that backs the dashboard."""

import threading
import time
from collections import deque
from typing import Any

from pdm.bus import Message
from pdm.config import TOPIC_EVENTS
from pdm.features import WINDOW

MAX_EVENTS = 200
RATE_WINDOW_SECONDS = 10


class FleetStore:
    """Keeps recent readings and events. Safe to use from several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._history: dict[str, deque[dict[str, Any]]] = {}
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self._warned_runs: dict[str, int] = {}
        self._failures = 0
        self._failures_warned = 0
        self._sequence = 0
        self._arrivals: deque[tuple[float, int]] = deque()

    def apply(self, messages: list[Message]) -> None:
        """Add a batch of predictions and events."""
        with self._lock:
            predictions = 0
            for message in messages:
                self._sequence += 1
                item = {**message.value, "seq": self._sequence}
                if message.topic == TOPIC_EVENTS:
                    self._add_event(item)
                else:
                    predictions += 1
                    self._add_prediction(item)
            self._arrivals.append((time.monotonic(), predictions))

    def snapshot(self) -> dict[str, Any]:
        """Latest state of every machine plus fleet-wide figures."""
        with self._lock:
            machines = [self._history[key][-1] for key in sorted(self._history)]
            return {
                "machines": machines,
                "events": list(self._events)[-30:][::-1],
                "summary": {
                    "machines": len(machines),
                    "active_alerts": sum(
                        machine["alert_level"] is not None for machine in machines
                    ),
                    "failures": self._failures,
                    "failures_warned": self._failures_warned,
                    "readings_per_second": self._readings_per_second(),
                },
            }

    def history(self, machine_id: str, after: int = 0) -> list[dict[str, Any]] | None:
        """Readings of one machine newer than sequence number `after`."""
        with self._lock:
            history = self._history.get(machine_id)
            return None if history is None else [item for item in history if item["seq"] > after]

    def _add_prediction(self, item: dict[str, Any]) -> None:
        history = self._history.setdefault(item["machine_id"], deque(maxlen=WINDOW))
        if history and item["timestamp"] <= history[-1]["timestamp"]:
            if item["run_id"] == history[-1]["run_id"]:
                return  # redelivered message
            history.clear()  # the data source restarted with an earlier clock
        history.append(item)

    def _add_event(self, event: dict[str, Any]) -> None:
        machine_id = event["machine_id"]
        if event["type"] == "alert":
            self._warned_runs[machine_id] = event["run_id"]
        elif event["type"] == "failure":
            event["warned"] = self._warned_runs.get(machine_id) == event["run_id"]
            self._failures += 1
            self._failures_warned += event["warned"]
        self._events.append(event)

    def _readings_per_second(self) -> float:
        cutoff = time.monotonic() - RATE_WINDOW_SECONDS
        while self._arrivals and self._arrivals[0][0] < cutoff:
            self._arrivals.popleft()
        return round(sum(count for _, count in self._arrivals) / RATE_WINDOW_SECONDS, 1)
