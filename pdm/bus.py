"""Message transport: Kafka in production, in-memory for local runs and tests."""

import json
import logging
import queue
import time
from dataclasses import dataclass
from typing import Any, Protocol

from kafka import KafkaConsumer, KafkaProducer

log = logging.getLogger(__name__)

MAX_BATCH = 500


@dataclass(frozen=True)
class Message:
    topic: str
    value: dict[str, Any]


class Subscription(Protocol):
    def poll(self, timeout_seconds: float) -> list[Message]:
        """Return the next batch of messages, empty if none arrive in time."""

    def commit(self) -> None:
        """Mark everything polled so far as processed."""

    def close(self) -> None: ...


class Bus(Protocol):
    def publish(self, topic: str, key: str, value: dict[str, Any]) -> None: ...

    def flush(self) -> None:
        """Block until published messages are stored, raising if any were not."""

    def subscribe(self, topics: list[str], group: str) -> Subscription: ...


def decode(raw: bytes | None) -> dict[str, Any] | None:
    """Parse a message, returning None for anything that is not a JSON object."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


class KafkaBus:
    """Kafka transport with at-least-once delivery."""

    def __init__(self, servers: str) -> None:
        self._servers = servers
        self._publish_error: Exception | None = None
        # Messages are keyed by machine, so each machine's readings stay in order.
        self._producer = KafkaProducer(
            bootstrap_servers=servers,
            acks="all",
            linger_ms=20,
            compression_type="gzip",
            key_serializer=str.encode,
            value_serializer=lambda value: json.dumps(value, allow_nan=False).encode(),
        )

    def publish(self, topic: str, key: str, value: dict[str, Any]) -> None:
        future = self._producer.send(topic, key=key, value=value)
        future.add_errback(self._record_error)

    def flush(self) -> None:
        self._producer.flush()
        if self._publish_error:
            # Stop instead of losing data: after a restart the batch is read again.
            raise RuntimeError("Kafka did not store a message") from self._publish_error

    def _record_error(self, error: Exception) -> None:
        log.error("Publishing failed: %s", error)
        self._publish_error = error

    def subscribe(self, topics: list[str], group: str) -> "KafkaSubscription":
        return KafkaSubscription(
            KafkaConsumer(
                *topics,
                bootstrap_servers=self._servers,
                group_id=group,
                auto_offset_reset="earliest",
                enable_auto_commit=False,
                max_poll_records=MAX_BATCH,
            )
        )


class KafkaSubscription:
    def __init__(self, consumer: KafkaConsumer) -> None:
        self._consumer = consumer

    def poll(self, timeout_seconds: float) -> list[Message]:
        batches = self._consumer.poll(timeout_ms=int(timeout_seconds * 1000))
        messages = []
        for record in (record for records in batches.values() for record in records):
            value = decode(record.value)
            if value is None:
                log.warning("Skipped malformed message %s@%s", record.topic, record.offset)
                continue
            messages.append(Message(record.topic, value))
        return messages

    def commit(self) -> None:
        self._consumer.commit()

    def close(self) -> None:
        self._consumer.close()


class InMemoryBus:
    """Single-process transport with the same interface as Kafka.

    Subscribers receive only messages published after they subscribed.
    """

    def __init__(self) -> None:
        self._subscriptions: list[InMemorySubscription] = []

    def publish(self, topic: str, key: str, value: dict[str, Any]) -> None:
        for subscription in self._subscriptions:
            if topic in subscription.topics:
                subscription.messages.put(Message(topic, value))

    def flush(self) -> None:
        """Messages are delivered immediately, so there is nothing to wait for."""

    def subscribe(self, topics: list[str], group: str) -> "InMemorySubscription":
        subscription = InMemorySubscription(frozenset(topics))
        self._subscriptions.append(subscription)
        return subscription


class InMemorySubscription:
    def __init__(self, topics: frozenset[str]) -> None:
        self.topics = topics
        self.messages: queue.Queue[Message] = queue.Queue()

    def poll(self, timeout_seconds: float) -> list[Message]:
        deadline = time.monotonic() + timeout_seconds
        batch: list[Message] = []
        while len(batch) < MAX_BATCH:
            try:
                remaining = 0 if batch else max(0, deadline - time.monotonic())
                batch.append(self.messages.get(block=remaining > 0, timeout=remaining or None))
            except queue.Empty:
                break
        return batch

    def commit(self) -> None:
        """In-memory messages are not redelivered."""

    def close(self) -> None:
        """Nothing to release."""
