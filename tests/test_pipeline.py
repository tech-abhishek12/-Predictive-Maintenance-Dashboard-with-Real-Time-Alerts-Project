"""Tests of the streaming path: scorer, transport, store and web API."""

import json
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from pdm.bus import InMemoryBus, KafkaSubscription, Message
from pdm.config import TOPIC_PREDICTIONS, TOPIC_READINGS, AlertSettings, Settings
from pdm.features import MIN_HISTORY, WINDOW
from pdm.producer import run_producer
from pdm.scorer import Scorer
from pdm.sensors import SENSOR_KEYS
from pdm.simulator import NOISE_STD, NORMAL_LEVEL, simulate_machine
from pdm.store import FleetStore
from pdm.web import create_app


def make_reading(position, values, run_id=1, **extra):
    day, minutes = divmod(position * 10, 1440)
    return {
        "machine_id": "machine-01",
        "run_id": run_id,
        "timestamp": f"2026-01-{day + 1:02d}T{minutes // 60:02d}:{minutes % 60:02d}:00+00:00",
        "sensors": {
            key: None if np.isnan(value) else float(value)
            for key, value in zip(SENSOR_KEYS, values)
        },
        **extra,
    }


def healthy_values(count):
    return np.random.default_rng(1).normal(NORMAL_LEVEL, NOISE_STD, (count, len(NORMAL_LEVEL)))


@pytest.fixture
def harness(model):
    """A scorer whose output is collected in lists."""
    published, alerts = [], []
    scorer = Scorer(
        model,
        AlertSettings(),
        lambda topic, key, value: published.append(Message(topic, value)),
        alerts.append,
    )

    def of_topic(topic):
        return [message.value for message in published if message.topic == topic]

    return SimpleNamespace(scorer=scorer, published=published, alerts=alerts, of_topic=of_topic)


def test_trained_model_is_useful(model):
    assert model.metadata["test_scores"]["XGBoost"]["roc_auc"] > 0.9


def test_failing_machine_raises_alert_before_failure(harness):
    runs = simulate_machine(np.random.default_rng(3), (6, 8), failure_probability=1)
    run = next(runs)
    readings = [make_reading(i, values) for i, values in enumerate(run.readings)]
    readings[-1].update(event="failure", failure_mode=run.failure_mode)
    for start in range(0, len(readings), 100):
        harness.scorer.process(readings[start : start + 100])

    predictions = harness.of_topic(TOPIC_PREDICTIONS)
    assert len(predictions) == len(readings)
    assert predictions[MIN_HISTORY - 2]["probability"] is None
    assert predictions[MIN_HISTORY - 1]["probability"] is not None
    assert harness.alerts and harness.alerts[0]["drivers"]

    store = FleetStore()
    store.apply(harness.published)
    assert store.snapshot()["summary"]["failures_warned"] == 1


def test_batching_does_not_change_predictions(model):
    values = healthy_values(MIN_HISTORY + 20)
    readings = [make_reading(i, row) for i, row in enumerate(values)]
    results = []
    for size in (1, len(readings)):
        published = []
        scorer = Scorer(
            model, AlertSettings(), lambda t, k, v, out=published: out.append(v), lambda a: None
        )
        for start in range(0, len(readings), size):
            scorer.process(readings[start : start + size])
        results.append([item["probability"] for item in published])
    assert results[0] == results[1]


def test_malformed_readings_are_skipped(harness):
    good = make_reading(0, NORMAL_LEVEL)
    harness.scorer.process([{}, {**good, "sensors": None}, {**good, "run_id": "x"}, good])
    assert len(harness.published) == 1


def test_data_quality_flags(harness):
    values = healthy_values(WINDOW)
    values[:, 0] += np.linspace(0, 8, WINDOW)  # drifting temperature
    values[-10:, 4] = 32.0  # stuck current sensor
    values[-1, 2] = np.nan  # missing pressure
    harness.scorer.process([make_reading(i, row) for i, row in enumerate(values)])
    qualities = [item["quality"] for item in harness.of_topic(TOPIC_PREDICTIONS)]
    quality = qualities[-1]
    assert quality["missing"] == ["pressure"]
    assert quality["stuck"] == ["current"]
    assert any(item["drifting"] == ["temperature"] for item in qualities)


def test_repair_resets_history(harness):
    rows = healthy_values(MIN_HISTORY + 1)
    harness.scorer.process([make_reading(i, row) for i, row in enumerate(rows)])
    harness.scorer.process([make_reading(len(rows), rows[0], run_id=2)])
    assert harness.published[-2].value["probability"] is not None
    assert harness.published[-1].value["probability"] is None


def test_kafka_subscription_skips_undecodable_messages():
    raw = [b"not json", None, b"[1]", json.dumps({"a": 1}).encode()]
    records = [SimpleNamespace(topic="t", offset=i, value=value) for i, value in enumerate(raw)]
    consumer = SimpleNamespace(poll=lambda timeout_ms: {"partition": records})
    assert KafkaSubscription(consumer).poll(1) == [Message("t", {"a": 1})]


def test_store_ignores_duplicates_and_handles_source_restart():
    def prediction(position, run_id=1):
        value = {**make_reading(position, NORMAL_LEVEL, run_id), "alert_level": None}
        return Message(TOPIC_PREDICTIONS, value)

    store = FleetStore()
    store.apply([prediction(5), prediction(6), prediction(6)])
    assert len(store.history("machine-01")) == 2
    store.apply([prediction(1, run_id=2)])
    assert len(store.history("machine-01")) == 1


def test_producer_sends_history_then_live_readings():
    bus, stop = InMemoryBus(), threading.Event()
    subscription = bus.subscribe([TOPIC_READINGS], "test")
    settings = Settings(machine_count=2, tick_seconds=60)
    thread = threading.Thread(target=run_producer, args=(bus, settings, stop))
    thread.start()
    received = []
    deadline = time.monotonic() + 20
    while len(received) < 2 * WINDOW and time.monotonic() < deadline:
        received += subscription.poll(0.5)
    stop.set()
    thread.join()
    assert {message.value["machine_id"] for message in received} == {"machine-01", "machine-02"}
    assert set(received[0].value["sensors"]) == set(SENSOR_KEYS)


def test_web_api(model, harness):
    harness.scorer.process([make_reading(i, row) for i, row in enumerate(healthy_values(40))])
    store = FleetStore()
    store.apply(harness.published)
    with TestClient(create_app(store, model, Settings())) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/").status_code == 200
        assert len(client.get("/api/config").json()["sensors"]) == len(SENSOR_KEYS)

        history = client.get("/api/machines/machine-01/history").json()
        assert len(history) == 40
        newer = client.get("/api/machines/machine-01/history", params={"after": history[-2]["seq"]})
        assert len(newer.json()) == 1
        assert client.get("/api/machines/unknown/history").status_code == 404

        with client.websocket_connect("/ws") as socket:
            assert socket.receive_json()["summary"]["machines"] == 1

        readings = [item["sensors"] for item in history]
        response = client.post("/api/predict", json={"readings": readings}).json()
        assert response["probability"] == history[-1]["probability"]
        assert client.post("/api/predict", json={"readings": []}).status_code == 422
