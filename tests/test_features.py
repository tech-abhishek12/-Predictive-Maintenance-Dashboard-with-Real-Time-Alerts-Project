import math

import numpy as np
import pytest

from pdm.features import FEATURE_NAMES, HOUR, MIN_HISTORY, WINDOW, compute_features, sliding_windows
from pdm.sensors import SENSOR_KEYS, clean_reading

SENSOR_COUNT = len(SENSOR_KEYS)


def feature(row: np.ndarray, name: str) -> float:
    return row[FEATURE_NAMES.index(name)]


def test_slope_recovers_trend_despite_missing_values():
    hours = np.arange(WINDOW) / HOUR
    window = np.tile((2 * hours)[:, None], (1, SENSOR_COUNT))
    window[::3] = np.nan
    row = compute_features(window[None])[0]
    assert feature(row, "temperature__slope_6h") == pytest.approx(2)
    assert feature(row, "temperature__slope_24h") == pytest.approx(2)


def test_constant_offset_does_not_change_relative_features():
    window = np.random.default_rng(0).normal(10, 1, (1, WINDOW, SENSOR_COUNT))
    difference = compute_features(window + 5) - compute_features(window)
    for name, value in zip(FEATURE_NAMES, difference[0]):
        assert value == pytest.approx(5 if "__mean_" in name else 0, abs=1e-9)


def test_dead_sensor_yields_nan_only_for_that_sensor():
    window = np.random.default_rng(0).normal(10, 1, (1, WINDOW, SENSOR_COUNT))
    window[:, :, 0] = np.nan
    row = compute_features(window)[0]
    for name, value in zip(FEATURE_NAMES, row):
        assert math.isnan(value) == name.startswith("temperature__")


def test_sliding_windows_match_a_live_buffer():
    readings = np.random.default_rng(0).normal(10, 1, (WINDOW + 50, SENSOR_COUNT))
    windows, ends = sliding_windows(readings, stride=7)
    assert ends[0] == MIN_HISTORY - 1
    buffer = np.full((WINDOW, SENSOR_COUNT), np.nan)
    live = {}
    for position, reading in enumerate(readings):
        buffer[:-1] = buffer[1:]
        buffer[-1] = reading
        live[position] = buffer.copy()
    for window, end in zip(windows, ends):
        np.testing.assert_array_equal(window, live[end])


@pytest.mark.parametrize("bad", [None, "n/a", -999, 9999, float("nan"), float("inf"), True, [1]])
def test_unusable_values_become_nan(bad):
    values = clean_reading({"temperature": bad, "rpm": "1480"})
    assert math.isnan(values[0])
    assert values[SENSOR_KEYS.index("rpm")] == 1480
    assert math.isnan(values[SENSOR_KEYS.index("pressure")])  # absent key
