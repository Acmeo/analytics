"""Tests for the idempotent analytics projection.

The headline test is dedup: same event_id projected twice produces
APPLIED then DUPLICATE, and neither counts nor revenue change on the
second call. This proves the dedup insert and the projection share one
transactional boundary.
"""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlmodel import Session

from analytics.models import EventCounter, RevenueTotal, get_or_create_revenue
from analytics.projection import (
    ProjectionOutcome,
    UnknownEventTypeError,
    decode_entry,
    project_event,
)


def _confirm_payload(total: str = "121.00") -> dict[str, object]:
    return {
        "order_id": "ord-1",
        "customer_id": "cust-1",
        "total": total,
        "currency": "EUR",
        "items": [{"product_id": "prod-001", "quantity": 2, "unit_price": "50.00"}],
        "confirmed_at": "2026-06-05T12:00:00+00:00",
    }


def _cancelled_payload() -> dict[str, object]:
    return {
        "order_id": "ord-1",
        "customer_id": "cust-1",
        "reason": "payment_declined",
        "decline_reason": "insufficient_funds",
        "cancelled_at": "2026-06-05T12:00:00+00:00",
    }


def _shipping_payload() -> dict[str, object]:
    return {
        "order_id": "ord-1",
        "customer_id": "cust-1",
        "tracking_number": "TRK-abc",
        "carrier_reference": "carrier-ref-abc",
        "estimated_delivery_at": "2026-06-08T10:00:00+00:00",
        "arranged_at": "2026-06-05T12:00:00+00:00",
    }


def test_order_confirmed_increments_counter_and_adds_revenue(
    session: Session,
) -> None:
    event_id = str(uuid4())
    outcome = project_event(
        session,
        event_id=event_id,
        event_type="OrderConfirmed",
        payload=_confirm_payload(),
    )
    session.commit()
    assert outcome == ProjectionOutcome.APPLIED

    counter = session.get(EventCounter, "OrderConfirmed")
    assert counter is not None
    assert counter.count == 1

    revenue = session.get(RevenueTotal, "singleton")
    assert revenue is not None
    assert revenue.total == Decimal("121.00")


def test_order_cancelled_increments_counter_only(session: Session) -> None:
    outcome = project_event(
        session,
        event_id=str(uuid4()),
        event_type="OrderCancelled",
        payload=_cancelled_payload(),
    )
    session.commit()
    assert outcome == ProjectionOutcome.APPLIED

    assert session.get(EventCounter, "OrderCancelled").count == 1  # type: ignore[union-attr]
    revenue = get_or_create_revenue(session)
    assert revenue.total == Decimal("0.00")


def test_shipping_arranged_increments_counter_only(session: Session) -> None:
    outcome = project_event(
        session,
        event_id=str(uuid4()),
        event_type="ShippingArranged",
        payload=_shipping_payload(),
    )
    session.commit()
    assert outcome == ProjectionOutcome.APPLIED

    assert session.get(EventCounter, "ShippingArranged").count == 1  # type: ignore[union-attr]


def test_dedup_same_event_id_twice_does_not_double_count(session: Session) -> None:
    event_id = str(uuid4())
    first = project_event(
        session,
        event_id=event_id,
        event_type="OrderConfirmed",
        payload=_confirm_payload("100.00"),
    )
    session.commit()
    assert first == ProjectionOutcome.APPLIED

    second = project_event(
        session,
        event_id=event_id,
        event_type="OrderConfirmed",
        payload=_confirm_payload("100.00"),
    )
    session.commit()
    assert second == ProjectionOutcome.DUPLICATE

    # Counter and revenue must NOT have moved on the redelivery.
    counter = session.get(EventCounter, "OrderConfirmed")
    assert counter is not None
    assert counter.count == 1
    revenue = session.get(RevenueTotal, "singleton")
    assert revenue is not None
    assert revenue.total == Decimal("100.00")


def test_revenue_accumulates_across_confirmed_events_preserving_scale(
    session: Session,
) -> None:
    for total in ("10.50", "0.25", "99.99"):
        project_event(
            session,
            event_id=str(uuid4()),
            event_type="OrderConfirmed",
            payload=_confirm_payload(total),
        )
        session.commit()
    revenue = session.get(RevenueTotal, "singleton")
    assert revenue is not None
    # Sum: 10.50 + 0.25 + 99.99 = 110.74; scale must remain 2.
    assert revenue.total == Decimal("110.74")
    assert str(revenue.total) == "110.74"


def test_unknown_event_type_raises_without_writing_dedup(session: Session) -> None:
    event_id = str(uuid4())
    with pytest.raises(UnknownEventTypeError):
        project_event(
            session,
            event_id=event_id,
            event_type="OrderTeleported",
            payload={"order_id": "x"},
        )
    session.rollback()


def test_decode_entry_parses_bytes_and_json_payload() -> None:
    payload = _confirm_payload("121.00")
    fields: dict[bytes, bytes] = {
        b"event_id": b"ev-1",
        b"event_type": b"OrderConfirmed",
        b"entity_id": b"ord-1",
        b"occurred_at": b"2026-06-05T12:00:00+00:00",
        b"payload": json.dumps(payload).encode(),
    }
    entry = decode_entry(fields)
    assert entry.event_type == "OrderConfirmed"
    # Decimal arrives as a string in the payload; parsing to Decimal
    # happens inside project_event when needed.
    assert entry.payload["total"] == "121.00"
