"""Trains, evaluates and saves the failure model.

Usage: python -m pdm.train [--machines 120] [--days 90] [--if-missing]
"""

import argparse
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np
import xgboost as xgb
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    roc_auc_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from pdm.alerts import AlertPolicy
from pdm.config import PREDICTION_HORIZON_HOURS, READINGS_PER_HOUR, AlertSettings, load_settings
from pdm.features import FEATURE_NAMES, compute_features, sliding_windows
from pdm.model import METADATA_FILE, FailureModel
from pdm.sensors import SENSOR_KEYS, mask_invalid
from pdm.simulator import READINGS_PER_DAY, Run, simulate_machine

log = logging.getLogger(__name__)

HORIZON = PREDICTION_HORIZON_HOURS * READINGS_PER_HOUR
TRAINING_STRIDE = READINGS_PER_HOUR  # one sample per hour is enough to learn from
TRAINING_LIFE_DAYS = (4, 30)
SEED = 42


@dataclass(frozen=True)
class Dataset:
    features: np.ndarray
    labels: np.ndarray


def simulate_history(machines: int, days: int) -> list[list[Run]]:
    """Simulate completed runs for each machine until `days` are covered."""
    history = []
    for seed in np.random.SeedSequence(SEED).spawn(machines):
        runs, total = [], 0
        for run in simulate_machine(np.random.default_rng(seed), TRAINING_LIFE_DAYS):
            runs.append(run)
            total += len(run.readings)
            if total >= days * READINGS_PER_DAY:
                break
        history.append(runs)
    return history


def label_positions(run: Run, positions: np.ndarray) -> np.ndarray:
    """Label 1 where the machine fails within the prediction horizon."""
    return (run.failed & (len(run.readings) - positions <= HORIZON)).astype(int)


def build_dataset(runs: Iterable[Run], stride: int = TRAINING_STRIDE) -> Dataset:
    """Create model inputs and labels from complete runs."""
    features, labels = [], []
    for run in runs:
        windows, positions = sliding_windows(mask_invalid(run.readings), stride)
        features.append(compute_features(windows))
        labels.append(label_positions(run, positions))
    return Dataset(np.concatenate(features), np.concatenate(labels))


def train_xgboost(train: Dataset, validation: Dataset) -> xgb.XGBClassifier:
    """Fit the main model, stopping once the validation score stops improving."""
    model = xgb.XGBClassifier(
        n_estimators=1000,
        learning_rate=0.05,
        max_depth=5,
        min_child_weight=10,
        subsample=0.8,
        colsample_bytree=0.6,
        eval_metric="logloss",
        early_stopping_rounds=40,
        random_state=SEED,
    )
    model.fit(
        train.features,
        train.labels,
        eval_set=[(validation.features, validation.labels)],
        verbose=False,
    )
    return model


def baseline_models() -> dict[str, Any]:
    """Simpler models that show whether XGBoost is worth its complexity."""
    return {
        "Random forest": make_pipeline(
            SimpleImputer(strategy="median"),
            RandomForestClassifier(200, min_samples_leaf=10, n_jobs=-1, random_state=SEED),
        ),
        "Logistic regression": make_pipeline(
            SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=1000)
        ),
    }


def evaluate_readings(
    labels: np.ndarray, probabilities: np.ndarray, threshold: float
) -> dict[str, float]:
    """Score individual predictions against their labels."""
    tn, fp, fn, tp = confusion_matrix(labels, probabilities >= threshold).ravel().tolist()
    return {
        "roc_auc": round(float(roc_auc_score(labels, probabilities)), 4),
        "pr_auc": round(float(average_precision_score(labels, probabilities)), 4),
        "brier": round(float(brier_score_loss(labels, probabilities)), 4),
        "precision": round(tp / max(tp + fp, 1), 4),
        "recall": round(tp / max(tp + fn, 1), 4),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
    }


def evaluate_alerts(
    model: FailureModel, runs: Iterable[Run], settings: AlertSettings
) -> dict[str, Any]:
    """Replay whole runs through the live alert rules.

    This answers what operators care about: how many failures are announced in
    advance, how early, and how many alerts are false.
    """
    failures = detected = alert_count = correct = early = false = readings = 0
    lead_hours = []
    for run in runs:
        windows, positions = sliding_windows(mask_invalid(run.readings))
        probabilities = model.predict_probability(compute_features(windows))
        policy = AlertPolicy(settings)
        hours_before_end = []
        for position, probability in zip(positions, probabilities):
            already_active = policy.active_level is not None
            if policy.update(probability) and not already_active:
                hours_before_end.append((len(run.readings) - position) / READINGS_PER_HOUR)

        readings += len(run.readings)
        alert_count += len(hours_before_end)
        failures += run.failed
        if not run.failed:
            false += len(hours_before_end)
            continue
        in_time = [hours for hours in hours_before_end if hours <= PREDICTION_HORIZON_HOURS]
        slightly_early = [
            hours
            for hours in hours_before_end
            if PREDICTION_HORIZON_HOURS < hours <= 2 * PREDICTION_HORIZON_HOURS
        ]
        correct += len(in_time)
        early += len(slightly_early)
        false += len(hours_before_end) - len(in_time) - len(slightly_early)
        if warnings := in_time + slightly_early:
            detected += 1
            lead_hours.append(max(warnings))

    machine_months = readings / READINGS_PER_DAY / 30
    return {
        "failures": failures,
        "failures_warned": detected,
        "median_lead_hours": round(float(np.median(lead_hours)), 1) if lead_hours else None,
        "alerts": alert_count,
        "alerts_within_24h": correct,
        "alerts_24h_to_48h_early": early,
        "false_alerts": false,
        "false_alerts_per_machine_month": round(false / machine_months, 2),
    }


def sensor_importance(model: FailureModel, features: np.ndarray) -> dict[str, float]:
    """Share of the model's decisions driven by each sensor (mean absolute SHAP)."""
    sample = features[:: max(1, len(features) // 5000)]
    contributions = [list(item.contributions.values()) for item in model.predict(sample)]
    strength = np.abs(contributions).mean(axis=0)
    shares = strength / strength.sum()
    return {key: round(float(share), 4) for key, share in zip(SENSOR_KEYS, shares)}


def train_model(machines: int, days: int, alert_settings: AlertSettings) -> FailureModel:
    """Run the full training and evaluation procedure."""
    if machines < 10:
        raise ValueError("At least 10 machines are needed for a train/validation/test split")
    log.info("Simulating %d machines for %d days", machines, days)
    history = simulate_history(machines, days)

    # Split by machine: rows of one machine are correlated and would leak.
    train_end, validation_end = int(machines * 0.65), int(machines * 0.8)
    train_runs = [run for runs in history[:train_end] for run in runs]
    validation_runs = [run for runs in history[train_end:validation_end] for run in runs]
    test_runs = [run for runs in history[validation_end:] for run in runs]
    train, validation, test = map(build_dataset, (train_runs, validation_runs, test_runs))
    log.info(
        "Samples: train %d, validation %d, test %d",
        *map(len, (train.labels, validation.labels, test.labels)),
    )

    classifier = train_xgboost(train, validation)
    model = FailureModel(classifier.get_booster()[: classifier.best_iteration + 1], {})
    threshold = alert_settings.threshold
    scores = {
        "XGBoost": evaluate_readings(
            test.labels, model.predict_probability(test.features), threshold
        )
    }
    for name, baseline in baseline_models().items():
        baseline.fit(train.features, train.labels)
        probabilities = baseline.predict_proba(test.features)[:, 1]
        scores[name] = evaluate_readings(test.labels, probabilities, threshold)
    for name, score in scores.items():
        log.info("%-20s %s", name, score)

    alert_scores = evaluate_alerts(model, test_runs, alert_settings)
    log.info("Alert replay on unseen machines: %s", alert_scores)
    model.metadata.update(
        version=datetime.now(UTC).strftime("%Y%m%d-%H%M%S"),
        algorithm="XGBoost",
        horizon_hours=PREDICTION_HORIZON_HOURS,
        threshold=threshold,
        features=list(FEATURE_NAMES),
        data={
            "source": "simulated",
            "train_machines": train_end,
            "validation_machines": validation_end - train_end,
            "test_machines": machines - validation_end,
            "train_samples": len(train.labels),
            "test_samples": len(test.labels),
            "positive_rate": round(float(train.labels.mean()), 4),
        },
        test_scores=scores,
        alert_scores=alert_scores,
        sensor_importance=sensor_importance(model, test.features),
    )
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description="Train the failure prediction model.")
    parser.add_argument("--machines", type=int, default=120, help="simulated machines")
    parser.add_argument("--days", type=int, default=90, help="days of history per machine")
    parser.add_argument("--if-missing", action="store_true", help="skip if a model exists")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    settings = load_settings()
    if args.if_missing and (settings.model_dir / METADATA_FILE).exists():
        log.info("Model already present in %s, nothing to do", settings.model_dir)
        return
    train_model(args.machines, args.days, settings.alerts).save(settings.model_dir)
    log.info("Saved model to %s", settings.model_dir)


if __name__ == "__main__":
    main()
