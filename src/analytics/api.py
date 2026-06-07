"""FastAPI app for the analytics consumer.

The HTTP surface is purely for assertions in the integration tests:
GET /v1/metrics returns the per-event-type counts and the running
revenue total. The actual work happens in a background thread that
drives ``consume_once`` against Redis, started in the FastAPI lifespan.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import redis
from fastapi import Depends, FastAPI
from sqlmodel import Session, select

from analytics.config import Settings, get_settings
from analytics.consumer import consume_once, ensure_group
from analytics.db import create_engine_from_settings, make_session_factory
from analytics.models import EventCounter, get_or_create_revenue
from analytics.projection import KNOWN_EVENT_TYPES


def get_session() -> Iterator[Session]:
    """Per-request DB session. Overridden by tests via dependency_overrides."""
    settings = get_settings()
    engine = create_engine_from_settings(settings)
    factory = make_session_factory(engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]


def _consumer_loop(stop_event: threading.Event, settings: Settings) -> None:
    engine = create_engine_from_settings(settings)
    factory = make_session_factory(engine)
    redis_client = redis.Redis.from_url(settings.redis_url)
    ensure_group(redis_client, settings)
    while not stop_event.is_set():
        try:
            consume_once(factory, redis_client, settings)
        except Exception:  # noqa: BLE001  swallow to keep the loop alive
            stop_event.wait(0.5)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_consumer_loop,
        args=(stop_event, settings),
        name="analytics-consumer",
        daemon=True,
    )
    thread.start()
    try:
        yield
    finally:
        stop_event.set()
        thread.join(timeout=5.0)


app = FastAPI(title="analytics", version="0.1.0", lifespan=lifespan)


@app.get("/v1/metrics")
def get_metrics(session: SessionDep) -> dict[str, Any]:
    counters = {row.event_type: row.count for row in session.exec(select(EventCounter)).all()}
    counts = {event_type: counters.get(event_type, 0) for event_type in KNOWN_EVENT_TYPES}
    revenue = get_or_create_revenue(session)
    return {
        "counts": counts,
        # Revenue is transmitted as a decimal string preserving scale,
        # mirroring how upstream contracts handle monetary amounts.
        "revenue_total": format(revenue.total, "f"),
    }


@app.get("/health")
@app.get("/v1/health")
def health() -> dict[str, str]:
    """Liveness probe. No DB access. Exposed under both `/health`
    (docker-compose healthcheck target) and `/v1/health`."""
    return {"status": "ok"}
