"""Runs the whole pipeline in one process, without Docker or Kafka.

Usage: python -m pdm.local
"""

import threading

from pdm.alerts import AlertDispatcher
from pdm.bus import InMemoryBus
from pdm.config import TOPIC_READINGS, load_settings
from pdm.model import FailureModel
from pdm.producer import run_producer
from pdm.scorer import CONSUMER_GROUP, Scorer, run_scorer
from pdm.service import start_service
from pdm.store import FleetStore
from pdm.web import DASHBOARD_TOPICS, create_app, run_store_updates, serve


def main() -> None:
    stop = start_service()
    settings = load_settings()
    model = FailureModel.load(settings.model_dir)
    bus, store = InMemoryBus(), FleetStore()
    dispatcher = AlertDispatcher(settings.alerts)
    scorer = Scorer(model, settings.alerts, bus.publish, dispatcher.send)

    # Subscribe before the producer starts so that no reading is missed.
    readings = bus.subscribe([TOPIC_READINGS], CONSUMER_GROUP)
    dashboard = bus.subscribe(DASHBOARD_TOPICS, "dashboard")
    workers = [
        threading.Thread(target=run_scorer, args=(bus, readings, scorer, stop)),
        threading.Thread(target=run_store_updates, args=(dashboard, store, stop)),
        threading.Thread(target=run_producer, args=(bus, settings, stop)),
    ]
    for worker in workers:
        worker.start()
    serve(create_app(store, model, settings), stop)
    for worker in workers:
        worker.join()
    dispatcher.close()


if __name__ == "__main__":
    main()
