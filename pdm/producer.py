"""Streams simulated sensor readings to the message bus.

Every tick advances each machine by one reading (10 minutes of machine time).

Usage: python -m pdm.producer
"""

import logging
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np

from pdm.bus import Bus, KafkaBus
from pdm.config import READING_INTERVAL_MINUTES, TOPIC_READINGS, Settings, load_settings
from pdm.features import WINDOW
from pdm.sensors import SENSOR_KEYS
from pdm.service import start_service
from pdm.simulator import simulate_machine

log = logging.getLogger(__name__)

# Short lives keep the demo interesting: failures show up within minutes.
LIVE_LIFE_DAYS = (4, 9)
REPAIR_TICKS = 12

Reading = dict[str, Any]


def machine_stream(rng: np.random.Generator, first_run_id: int) -> Iterator[Reading | None]:
    """Yield one reading per tick for a machine, or None while it is being repaired."""
    for run_id, run in enumerate(simulate_machine(rng, LIVE_LIFE_DAYS), start=first_run_id):
        # Begin part-way through the first run so machines do not age in step.
        start = int(rng.integers(len(run.readings) // 2)) if run_id == first_run_id else 0
        last = len(run.readings) - 1
        for position in range(start, last + 1):
            values = run.readings[position]
            reading: Reading = {
                "run_id": run_id,
                "sensors": {
                    key: None if np.isnan(value) else round(float(value), 3)
                    for key, value in zip(SENSOR_KEYS, values)
                },
            }
            if position == last:
                reading["event"] = "failure" if run.failed else "maintenance"
                reading["failure_mode"] = run.failure_mode
            yield reading
        yield from [None] * REPAIR_TICKS


def run_producer(bus: Bus, settings: Settings, stop: threading.Event) -> None:
    """Send a burst of recent history, then one reading per machine per tick."""
    seeds = np.random.SeedSequence(settings.simulator_seed).spawn(settings.machine_count)
    # Based on the clock, so runs stay distinguishable after the producer restarts.
    first_run_id = int(time.time())
    streams = {
        f"machine-{number:02d}": machine_stream(np.random.default_rng(seed), first_run_id)
        for number, seed in enumerate(seeds, start=1)
    }
    interval = timedelta(minutes=READING_INTERVAL_MINUTES)
    machine_time = datetime.now(UTC).replace(microsecond=0) - WINDOW * interval
    log.info("Streaming %d machines, one reading every %.2f s", len(streams), settings.tick_seconds)

    tick = 0
    while not stop.is_set():
        for machine_id, stream in streams.items():
            if (reading := next(stream)) is not None:
                message = {
                    "machine_id": machine_id,
                    "timestamp": machine_time.isoformat(),
                    **reading,
                }
                bus.publish(TOPIC_READINGS, machine_id, message)
        machine_time += interval
        tick += 1
        if tick > WINDOW:
            stop.wait(settings.tick_seconds)
    bus.flush()


def main() -> None:
    stop = start_service()
    settings = load_settings()
    run_producer(KafkaBus(settings.kafka_servers), settings, stop)


if __name__ == "__main__":
    main()
