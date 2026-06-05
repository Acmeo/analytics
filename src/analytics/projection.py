"""Idempotent projection of sales.order events into aggregate metrics.

The dedup insert (processed_events.event_id PK) and the metric mutation
share one transaction the caller commits. The caller XACKs only after
that commit succeeds. The projected state is a function of the *set* of
event_ids seen, not of how many times each was delivered.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from analytics.models import (
    ProcessedEvent,
    get_or_create_counter,
    get_or_create_revenue,
)

KNOWN_EVENT_TYPES = ("OrderConfirmed", "OrderCancelled", "ShippingArranged")


class ProjectionOutcome(StrEnum):
    APPLIED = "applied"
    DUPLICATE = "duplicate"


class UnknownEventTypeError(Exception):
    """Raised when an event_type is not one we know how to project."""


@dataclass(frozen=True)
class StreamEntry:
    event_id: str
    event_type: str
    entity_id: str
    payload: dict[str, Any]


def decode_entry(fields: dict[bytes, bytes]) -> StreamEntry:
    raw_payload = fields[b"payload"].decode()
    return StreamEntry(
        event_id=fields[b"event_id"].decode(),
        event_type=fields[b"event_type"].decode(),
        entity_id=fields[b"entity_id"].decode(),
        payload=json.loads(raw_payload),
    )


def project_event(
    session: Session,
    *,
    event_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> ProjectionOutcome:
    """Idempotently project one event. Caller commits and then XACKs."""
    if event_type not in KNOWN_EVENT_TYPES:
        raise UnknownEventTypeError(f"unknown event_type: {event_type}")

    session.add(ProcessedEvent(event_id=event_id))
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        return ProjectionOutcome.DUPLICATE

    counter = get_or_create_counter(session, event_type)
    counter.increment()
    if event_type == "OrderConfirmed":
        # `total` arrives as a decimal string; parse to Decimal to
        # preserve scale through the aggregate.
        revenue = get_or_create_revenue(session)
        revenue.add(Decimal(str(payload["total"])))
    return ProjectionOutcome.APPLIED
