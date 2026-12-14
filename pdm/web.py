"""Dashboard backend: REST API, WebSocket feed, model endpoint and static files.

Usage: python -m pdm.web
"""

import asyncio
import contextlib
import logging
import os
import threading
import uuid
from dataclasses import asdict
from typing import Annotated, Any

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from pdm.bus import KafkaBus, Subscription
from pdm.config import PROJECT_ROOT, TOPIC_EVENTS, TOPIC_PREDICTIONS, Settings, load_settings
from pdm.features import MIN_HISTORY, WINDOW, compute_features
from pdm.model import FailureModel
from pdm.sensors import SENSOR_KEYS, SENSORS, clean_reading
from pdm.service import start_service
from pdm.store import FleetStore

log = logging.getLogger(__name__)

PUSH_INTERVAL_SECONDS = 1.0
DASHBOARD_TOPICS = [TOPIC_PREDICTIONS, TOPIC_EVENTS]


class PredictRequest(BaseModel):
    """Consecutive 10-minute readings of one machine, oldest first."""

    readings: Annotated[
        list[dict[str, float | None]], Field(min_length=MIN_HISTORY, max_length=WINDOW)
    ]


def create_app(store: FleetStore, model: FailureModel, settings: Settings) -> FastAPI:
    """Build the web application around an existing store and model."""
    app = FastAPI(title="Predictive maintenance")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "model_version": model.metadata["version"]}

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        return {
            "sensors": [asdict(sensor) for sensor in SENSORS],
            "threshold": settings.alerts.threshold,
            "critical_threshold": settings.alerts.critical_threshold,
            "tick_seconds": settings.tick_seconds,
            "model": model.metadata,
        }

    @app.get("/api/machines/{machine_id}/history")
    def machine_history(machine_id: str, after: int = 0) -> list[dict[str, Any]]:
        history = store.history(machine_id, after)
        if history is None:
            raise HTTPException(404, "Unknown machine")
        return history

    @app.post("/api/predict")
    def predict(request: PredictRequest) -> dict[str, Any]:
        window = np.full((1, WINDOW, len(SENSOR_KEYS)), np.nan)
        window[0, -len(request.readings) :] = [clean_reading(item) for item in request.readings]
        prediction = model.predict(compute_features(window))[0]
        return {"model_version": model.metadata["version"], **asdict(prediction)}

    @app.websocket("/ws")
    async def live_feed(socket: WebSocket) -> None:
        """Push one fleet snapshot per second, however fast readings arrive."""
        await socket.accept()
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            while True:
                await socket.send_json(store.snapshot())
                await asyncio.sleep(PUSH_INTERVAL_SECONDS)

    app.mount("/", StaticFiles(directory=PROJECT_ROOT / "dashboard", html=True))
    return app


def run_store_updates(subscription: Subscription, store: FleetStore, stop: threading.Event) -> None:
    """Feed predictions and events from the bus into the store until stopped."""
    while not stop.is_set():
        if messages := subscription.poll(timeout_seconds=1.0):
            store.apply(messages)
    subscription.close()


def serve(app: FastAPI, stop: threading.Event) -> None:
    """Run the web server in the foreground until Ctrl+C or SIGTERM."""
    host, port = os.environ.get("WEB_HOST", "127.0.0.1"), int(os.environ.get("WEB_PORT", "8000"))
    log.info("Dashboard: http://localhost:%d", port)
    uvicorn.run(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=3)
    stop.set()


def main() -> None:
    stop = start_service()
    settings = load_settings()
    model = FailureModel.load(settings.model_dir)
    store = FleetStore()
    # A new group on every start replays retained messages and so rebuilds the store.
    subscription = KafkaBus(settings.kafka_servers).subscribe(
        DASHBOARD_TOPICS, f"dashboard-{uuid.uuid4()}"
    )
    updates = threading.Thread(target=run_store_updates, args=(subscription, store, stop))
    updates.start()
    serve(create_app(store, model, settings), stop)
    updates.join()


if __name__ == "__main__":
    main()
