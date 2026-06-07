"""Consumer-level tests against fakeredis.

These exercise consume_once end-to-end and the dedup-on-redelivery
guarantee. Counters and revenue must reflect the *set* of event_ids
seen, not the redelivery count.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import fakeredis
import pytest
import redis as redis_pkg
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from analytics.config import Settings
from analytics.consumer import consume_once, ensure_group, stream_name
from analytics.models import EventCounter, RevenueTotal


def _settings() -> Settings:
    return Settings(
        database_url="sqlite://",
        redis_url="redis://localhost:6379/0",
        outbox_stream_prefix="sales",
        consumer_group="analytics",
        consumer_name="analytics-test",
        block_ms=10,
        batch_size=32,
    )


@pytest.fixture
def fr() -> fakeredis.FakeRedis:
    return fakeredis.FakeRedis()


def _publish(
    fr: fakeredis.FakeRedis,
    settings: Settings,
    *,
    event_id: str,
    event_type: str,
    payload: Mapping[str, Any],
) -> None:
    entity_id = str(payload.get("order_id", "ord-1"))
    fields: dict[
        bytes | bytearray | memoryview[int] | str | int | float,
        bytes | bytearray | memoryview[int] | str | int | float,
    ] = {
        "event_id": event_id,
        "event_type": event_type,
        "entity_id": entity_id,
        "occurred_at": "2026-06-05T12:00:00+00:00",
        "payload": json.dumps(payload),
    }
    fr.xadd(stream_name(settings), fields)


def test_consume_once_projects_and_acks(
    session_factory: sessionmaker[Session], fr: fakeredis.FakeRedis
) -> None:
    settings = _settings()
    redis_client = cast(redis_pkg.Redis, fr)
    ensure_group(redis_client, settings)

    event_id = str(uuid4())
    _publish(
        fr,
        settings,
        event_id=event_id,
        event_type="OrderConfirmed",
        payload={
            "order_id": "ord-1",
            "customer_id": "cust-1",
            "total": "121.00",
            "currency": "EUR",
            "items": [{"product_id": "prod-001", "quantity": 2, "unit_price": "50.00"}],
            "confirmed_at": "2026-06-05T12:00:00+00:00",
        },
    )

    stats = consume_once(session_factory, redis_client, settings)
    assert stats.applied == 1
    assert stats.duplicate == 0

    with session_factory() as s:
        counter = s.get(EventCounter, "OrderConfirmed")
        assert counter is not None
        assert counter.count == 1
        revenue = s.get(RevenueTotal, "singleton")
        assert revenue is not None
        assert revenue.total == Decimal("121.00")

    pending = fr.xpending(stream_name(settings), settings.consumer_group)
    assert pending["pending"] == 0


def test_consume_once_deduplicates_on_redelivery(
    session_factory: sessionmaker[Session], fr: fakeredis.FakeRedis
) -> None:
    settings = _settings()
    redis_client = cast(redis_pkg.Redis, fr)
    ensure_group(redis_client, settings)

    event_id = str(uuid4())
    payload = {
        "order_id": "ord-2",
        "customer_id": "cust-1",
        "total": "10.00",
        "currency": "EUR",
        "items": [{"product_id": "prod-x", "quantity": 1, "unit_price": "10.00"}],
        "confirmed_at": "2026-06-05T12:00:00+00:00",
    }
    # Same event_id XADDed twice models the relay re-publishing after a
    # crash between XADD and DB commit.
    _publish(fr, settings, event_id=event_id, event_type="OrderConfirmed", payload=payload)
    _publish(fr, settings, event_id=event_id, event_type="OrderConfirmed", payload=payload)

    stats = consume_once(session_factory, redis_client, settings)
    assert stats.applied == 1
    assert stats.duplicate == 1

    with session_factory() as s:
        counter = s.get(EventCounter, "OrderConfirmed")
        assert counter is not None
        # Counter reflects the *set* of event_ids, not the redelivery count.
        assert counter.count == 1
        revenue = s.get(RevenueTotal, "singleton")
        assert revenue is not None
        assert revenue.total == Decimal("10.00")


def test_consume_once_self_heals_when_group_destroyed_at_runtime(
    session_factory: sessionmaker[Session], fr: fakeredis.FakeRedis
) -> None:
    """If the consumer group disappears mid-flight (FLUSHALL / failover /
    XGROUP DESTROY), XREADGROUP raises NOGROUP. consume_once must not
    propagate it: it recreates the group reactively and the next cycle
    resumes consuming. The choice of id=0 in the recreation is what
    allows new messages already in the stream to be picked up (rather
    than being skipped with $); reprocessing is safe because dedup
    by event_id keeps the projection idempotent.
    """
    settings = _settings()
    redis_client = cast(redis_pkg.Redis, fr)
    ensure_group(redis_client, settings)

    destroyed = fr.xgroup_destroy(stream_name(settings), settings.consumer_group)
    assert destroyed == 1

    # First pass must self-heal: no exception, group recreated, nothing
    # projected in this cycle.
    stats = consume_once(session_factory, redis_client, settings)
    assert stats.applied == 0
    assert stats.duplicate == 0

    groups = fr.xinfo_groups(stream_name(settings))
    # xinfo_groups returns a list of dicts with str keys but bytes values.
    assert any(g["name"] == settings.consumer_group.encode() for g in groups)

    # Publish a fresh event AFTER recreation; the next pass must consume
    # it and the counters / revenue must advance.
    event_id = str(uuid4())
    _publish(
        fr,
        settings,
        event_id=event_id,
        event_type="OrderConfirmed",
        payload={
            "order_id": "ord-heal",
            "customer_id": "cust-1",
            "total": "42.00",
            "currency": "EUR",
            "items": [{"product_id": "prod-x", "quantity": 1, "unit_price": "42.00"}],
            "confirmed_at": "2026-06-05T12:00:00+00:00",
        },
    )

    stats = consume_once(session_factory, redis_client, settings)
    assert stats.applied == 1
    with session_factory() as s:
        counter = s.get(EventCounter, "OrderConfirmed")
        assert counter is not None
        assert counter.count == 1
        revenue = s.get(RevenueTotal, "singleton")
        assert revenue is not None
        assert revenue.total == Decimal("42.00")
