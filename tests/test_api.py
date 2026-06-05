"""HTTP-level tests for the analytics read endpoint."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from analytics.projection import project_event


@pytest.fixture
def seeded(session: Session) -> None:
    for total in ("50.00", "75.00"):
        project_event(
            session,
            event_id=str(uuid4()),
            event_type="OrderConfirmed",
            payload={
                "order_id": str(uuid4()),
                "customer_id": "cust-1",
                "total": total,
                "currency": "EUR",
                "items": [{"product_id": "prod-001", "quantity": 1, "unit_price": total}],
                "confirmed_at": "2026-06-05T12:00:00+00:00",
            },
        )
    project_event(
        session,
        event_id=str(uuid4()),
        event_type="OrderCancelled",
        payload={
            "order_id": str(uuid4()),
            "customer_id": "cust-2",
            "reason": "payment_declined",
            "decline_reason": "insufficient_funds",
            "cancelled_at": "2026-06-05T12:00:00+00:00",
        },
    )
    session.commit()


def test_get_metrics_returns_counts_and_revenue(client: TestClient, seeded: None) -> None:
    response = client.get("/v1/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["counts"] == {
        "OrderConfirmed": 2,
        "OrderCancelled": 1,
        "ShippingArranged": 0,
    }
    # Revenue is transmitted as a decimal string preserving scale.
    assert body["revenue_total"] == "125.00"
    assert isinstance(body["revenue_total"], str)


def test_get_metrics_on_empty_state(client: TestClient) -> None:
    response = client.get("/v1/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["counts"] == {
        "OrderConfirmed": 0,
        "OrderCancelled": 0,
        "ShippingArranged": 0,
    }
    assert body["revenue_total"] == "0.00"
