"""Helpers shared by the long-running command line services."""

import logging
import signal
import threading


def start_service() -> threading.Event:
    """Configure logging and return an event that is set on Ctrl+C or SIGTERM."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("kafka").setLevel(logging.WARNING)
    # httpx logs full request URLs, which would expose webhook secrets.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    return stop
