"""Synthetic run-to-failure data for rotating industrial equipment.

The same generator produces the labelled training history and the live stream,
so it is the single definition of how the simulated machines behave.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from pdm.config import READINGS_PER_HOUR
from pdm.sensors import SENSOR_KEYS

READINGS_PER_DAY = 24 * READINGS_PER_HOUR

# All vectors below follow SENSOR_KEYS:
#                          temp  vibr   press  rpm    current acoustic
NORMAL_LEVEL = np.array([65.0, 2.50, 6.00, 1480.0, 32.0, 72.0])
MACHINE_SPREAD = np.array([2.5, 0.25, 0.20, 12.0, 1.5, 1.5])
NOISE_STD = np.array([1.0, 0.25, 0.12, 8.0, 0.8, 1.0])
LOAD_EFFECT = np.array([12.0, 0.80, 0.30, -15.0, 15.0, 4.0])

# Shift of each sensor at the moment of failure.
FAILURE_MODES = {
    "bearing wear": np.array([10.0, 5.0, 0.0, -15.0, 2.0, 10.0]),
    "cooling fault": np.array([25.0, 0.4, 0.3, 0.0, 5.0, 1.0]),
    "seal leak": np.array([3.0, 0.6, -2.2, -40.0, 4.0, 3.0]),
    "motor winding fault": np.array([9.0, 0.8, 0.0, -60.0, 11.0, 4.0]),
}

MISSING_RATE = 0.02
SPIKE_RATE = 0.002
OUTAGES_PER_DAY = 0.05
DISTURBANCES_PER_DAY = 0.06
DRIFT_PROBABILITY = 0.2
SUDDEN_FAILURE_PROBABILITY = 0.08


@dataclass(frozen=True)
class Run:
    """One operating period, from start-up until failure or planned maintenance."""

    readings: np.ndarray  # shape (time, sensors), uncleaned
    failure_mode: str | None  # None when the run ended in planned maintenance

    @property
    def failed(self) -> bool:
        return self.failure_mode is not None


def simulate_machine(
    rng: np.random.Generator,
    life_days: tuple[float, float],
    failure_probability: float = 0.75,
) -> Iterator[Run]:
    """Yield an endless sequence of runs for a single machine."""
    level = NORMAL_LEVEL + rng.normal(0, MACHINE_SPREAD)
    while True:
        yield simulate_run(rng, level, life_days, failure_probability)


def simulate_run(
    rng: np.random.Generator,
    level: np.ndarray,
    life_days: tuple[float, float],
    failure_probability: float,
) -> Run:
    """Generate the readings of one run, including realistic data faults."""
    length = int(rng.uniform(*life_days) * READINGS_PER_DAY)
    load = _load_profile(rng, length)
    readings = level + np.outer(load, LOAD_EFFECT) + rng.normal(0, NOISE_STD, (length, len(level)))
    readings += _harmless_disturbances(rng, length)

    failure_mode = None
    if rng.random() < failure_probability:
        failure_mode = str(rng.choice(list(FAILURE_MODES)))
        strength = rng.uniform(0.7, 1.3)
        severity = _degradation_curve(rng, length)
        readings += np.outer(severity * strength, FAILURE_MODES[failure_mode])

    return Run(_add_data_faults(rng, readings), failure_mode)


def _load_profile(rng: np.random.Generator, length: int) -> np.ndarray:
    """Daily production cycle plus slow random variation, centred on zero."""
    hours = np.arange(length) / READINGS_PER_HOUR
    daily = 0.15 * np.sin(2 * np.pi * hours / 24 + rng.uniform(0, 2 * np.pi))
    hourly = rng.normal(0, 0.08, length // READINGS_PER_HOUR + 2)
    return daily + np.interp(hours, np.arange(len(hourly)), hourly)


def _degradation_curve(rng: np.random.Generator, length: int) -> np.ndarray:
    """Severity rising from 0 at fault onset to 1 at the end of the run."""
    sudden = rng.random() < SUDDEN_FAILURE_PROBABILITY
    duration_hours = rng.uniform(2, 8) if sudden else rng.uniform(30, 96)
    duration = min(length, int(duration_hours * READINGS_PER_HOUR))
    severity = np.zeros(length)
    severity[-duration:] = np.linspace(0, 1, duration) ** rng.uniform(1.2, 2.5)
    return severity


def _harmless_disturbances(rng: np.random.Generator, length: int) -> np.ndarray:
    """Temporary fault-like bumps that recover without any failure."""
    effect = np.zeros((length, len(SENSOR_KEYS)))
    modes = list(FAILURE_MODES.values())
    for _ in range(rng.poisson(DISTURBANCES_PER_DAY * length / READINGS_PER_DAY)):
        start = rng.integers(length)
        duration = int(rng.uniform(3, 18) * READINGS_PER_HOUR)
        bump = np.sin(np.linspace(0, np.pi, duration))[: length - start]
        shift = modes[rng.integers(len(modes))] * rng.uniform(0.1, 0.4)
        effect[start : start + len(bump)] += np.outer(bump, shift)
    return effect


def _add_data_faults(rng: np.random.Generator, readings: np.ndarray) -> np.ndarray:
    """Add calibration drift, spikes, dropped values and sensor outages."""
    length, sensor_count = readings.shape
    if rng.random() < DRIFT_PROBABILITY:
        sensor = rng.integers(sensor_count)
        total_drift = rng.choice([-1, 1]) * rng.uniform(3, 8) * NOISE_STD[sensor]
        readings[:, sensor] += np.linspace(0, total_drift, length)

    spikes = rng.random(readings.shape) < SPIKE_RATE
    readings[spikes] = rng.choice([-999.0, 9999.0], spikes.sum())
    readings[rng.random(readings.shape) < MISSING_RATE] = np.nan

    for _ in range(rng.poisson(OUTAGES_PER_DAY * length / READINGS_PER_DAY)):
        start = rng.integers(length)
        duration = int(rng.uniform(1, 6) * READINGS_PER_HOUR)
        readings[start : start + duration, rng.integers(sensor_count)] = np.nan
    return readings
