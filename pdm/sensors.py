"""Definitions of the monitored sensors and cleaning of raw readings."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class Sensor:
    """One measured quantity and the limits of what its hardware can report."""

    key: str
    label: str
    unit: str
    valid_min: float
    valid_max: float


SENSORS = (
    Sensor("temperature", "Temperature", "°C", -20, 200),
    Sensor("vibration", "Vibration", "mm/s", 0, 50),
    Sensor("pressure", "Pressure", "bar", 0, 20),
    Sensor("rpm", "Rotational speed", "rpm", 0, 3000),
    Sensor("current", "Motor current", "A", 0, 150),
    Sensor("acoustic", "Acoustic level", "dB", 20, 140),
)
SENSOR_KEYS = tuple(sensor.key for sensor in SENSORS)
_VALID_MIN = np.array([sensor.valid_min for sensor in SENSORS])
_VALID_MAX = np.array([sensor.valid_max for sensor in SENSORS])


def mask_invalid(values: np.ndarray) -> np.ndarray:
    """Replace physically impossible values with NaN (last axis = sensors)."""
    with np.errstate(invalid="ignore"):
        valid = (values >= _VALID_MIN) & (values <= _VALID_MAX)
    return np.where(valid, values, np.nan)


def clean_reading(raw: Mapping[str, Any]) -> np.ndarray:
    """Turn one raw sensor payload into a vector, with NaN for anything unusable."""
    return mask_invalid(np.array([_to_float(raw.get(key)) for key in SENSOR_KEYS]))


def _to_float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return math.nan
    try:
        return float(value)
    except (ValueError, OverflowError):
        return math.nan
