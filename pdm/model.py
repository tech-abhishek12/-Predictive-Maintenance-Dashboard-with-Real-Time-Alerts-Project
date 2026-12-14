"""The trained failure classifier together with its metadata."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import xgboost as xgb

from pdm.features import FEATURE_NAMES
from pdm.sensors import SENSOR_KEYS

MODEL_FILE = "model.json"
METADATA_FILE = "metadata.json"


@dataclass(frozen=True)
class Prediction:
    """Failure probability and how much each sensor pushed it up or down."""

    probability: float
    contributions: dict[str, float]  # log-odds, positive means higher risk


class FailureModel:
    """Predicts the probability of failure within the next 24 hours."""

    def __init__(self, booster: xgb.Booster, metadata: dict[str, Any]) -> None:
        self._booster = booster
        self.metadata = metadata

    @classmethod
    def load(cls, directory: Path) -> "FailureModel":
        """Load a saved model, refusing one built for different features."""
        metadata_path = directory / METADATA_FILE
        if not metadata_path.exists():
            raise FileNotFoundError(f"No model in {directory}. Run: python -m pdm.train")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if tuple(metadata["features"]) != FEATURE_NAMES:
            raise ValueError("Saved model uses different features. Run: python -m pdm.train")
        booster = xgb.Booster()
        booster.load_model(directory / MODEL_FILE)
        return cls(booster, metadata)

    def save(self, directory: Path) -> None:
        """Write the model first and its metadata last, so metadata marks completion."""
        directory.mkdir(parents=True, exist_ok=True)
        self._booster.save_model(directory / MODEL_FILE)
        text = json.dumps(self.metadata, indent=2)
        (directory / METADATA_FILE).write_text(text, encoding="utf-8")

    def predict_probability(self, features: np.ndarray) -> np.ndarray:
        """Return one probability per feature row."""
        return self._booster.inplace_predict(features)

    def predict(self, features: np.ndarray) -> list[Prediction]:
        """Return probabilities with SHAP contributions summed per sensor."""
        shap = self._booster.predict(xgb.DMatrix(features), pred_contribs=True)
        # Features are ordered (kind, sensor); the last SHAP column is the bias.
        per_sensor = shap[:, :-1].reshape(len(features), -1, len(SENSOR_KEYS)).sum(axis=1)
        probabilities = 1 / (1 + np.exp(-shap.sum(axis=1)))
        return [
            Prediction(
                round(float(probability), 4),
                {key: round(float(value), 3) for key, value in zip(SENSOR_KEYS, row)},
            )
            for probability, row in zip(probabilities, per_sensor)
        ]
