"""Feature engineering shared by training and live scoring.

Both paths call `compute_features` on the same kind of window, so the model
never sees features in production that were calculated differently in training.

Every feature ignores NaN, so gaps need no imputation. Most features compare a
machine with its own recent past, which cancels machine-to-machine offsets and
slow calibration drift.
"""

import numpy as np

from pdm.config import READINGS_PER_HOUR
from pdm.sensors import SENSOR_KEYS

HOUR = READINGS_PER_HOUR
WINDOW_HOURS = 72
WINDOW = WINDOW_HOURS * HOUR
MIN_HISTORY = 6 * HOUR  # readings needed before the first prediction

_FEATURE_KINDS = (
    "mean_1h",
    "mean_6h",
    "std_6h",
    "slope_6h",
    "slope_24h",
    "shift_1h_vs_24h",
    "shift_6h_vs_baseline",
)
FEATURE_NAMES = tuple(f"{sensor}__{kind}" for kind in _FEATURE_KINDS for sensor in SENSOR_KEYS)


def compute_features(windows: np.ndarray) -> np.ndarray:
    """Convert windows of shape (n, WINDOW, sensors) to (n, features).

    The newest reading is last. Windows with less history are padded with NaN
    at the front.
    """
    if windows.ndim != 3 or windows.shape[1:] != (WINDOW, len(SENSOR_KEYS)):
        raise ValueError(f"Unexpected window shape {windows.shape}")

    last_6h = windows[:, -6 * HOUR :]
    last_24h = windows[:, -24 * HOUR :]
    mean_1h = _mean(windows[:, -HOUR:])
    mean_6h = _mean(last_6h)
    baseline = _mean(windows[:, : -24 * HOUR])  # the two days before the last 24 h

    return np.concatenate(
        [
            mean_1h,
            mean_6h,
            _std(last_6h, mean_6h),
            _slope_per_hour(last_6h),
            _slope_per_hour(last_24h),
            mean_1h - _mean(last_24h),
            mean_6h - baseline,
        ],
        axis=1,
    )


def sliding_windows(readings: np.ndarray, stride: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Return windows ending at every `stride`-th reading, and those end positions."""
    padding = np.full((WINDOW - 1, readings.shape[1]), np.nan)
    padded = np.concatenate([padding, readings])
    views = np.lib.stride_tricks.sliding_window_view(padded, WINDOW, axis=0)
    ends = np.arange(MIN_HISTORY - 1, len(readings), stride)
    return views[ends].transpose(0, 2, 1), ends


def _mean(values: np.ndarray) -> np.ndarray:
    """NaN-aware mean over time that stays silent when every value is missing."""
    count = np.count_nonzero(~np.isnan(values), axis=1)
    total = np.nansum(values, axis=1)
    return np.divide(total, count, out=np.full(total.shape, np.nan), where=count > 0)


def _std(values: np.ndarray, mean: np.ndarray) -> np.ndarray:
    return np.sqrt(_mean((values - mean[:, None, :]) ** 2))


def _slope_per_hour(values: np.ndarray) -> np.ndarray:
    """Least-squares trend over time, using only the readings that are present."""
    hours = np.arange(values.shape[1])[None, :, None] / HOUR
    present = ~np.isnan(values)
    hours_present = np.where(present, hours, np.nan)
    centred = hours_present - _mean(hours_present)[:, None, :]
    covariance = np.nansum(centred * values, axis=1)
    variance = np.nansum(centred**2, axis=1)
    enough = present.sum(axis=1) >= 3
    return np.divide(covariance, variance, out=np.full(covariance.shape, np.nan), where=enough)
