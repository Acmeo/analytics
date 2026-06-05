"""Models for the analytics consumer.

ProcessedEvent is the dedup table guarding the projection (PK = event_id).
EventCounter holds per-event_type counts; RevenueTotal is a single-row
table holding the running sum of OrderConfirmed totals as Decimal.

We store revenue in a one-row table (PK = ``id="singleton"``) rather
than a counter expression because Decimal precision matters and SQL
UPDATE on a known PK is the simplest atomic primitive available.

Construction invariants are enforced in an explicit __init__ because
SQLModel table=True classes bypass pydantic's validation chain.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlmodel import Field, Session, SQLModel


class CounterInvariantError(Exception):
    """Raised when an EventCounter would be constructed with invalid data."""


class RevenueInvariantError(Exception):
    """Raised when a RevenueTotal mutation would violate its invariants."""


class ProcessedEvent(SQLModel, table=True):
    """Dedup record: presence means the event has been projected."""

    __tablename__ = "processed_events"

    event_id: str = Field(primary_key=True)
    processed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class EventCounter(SQLModel, table=True):
    __tablename__ = "event_counters"

    event_type: str = Field(primary_key=True)
    count: int = Field(default=0)

    def __init__(self, **data: Any) -> None:
        event_type = data.get("event_type", "")
        if not (isinstance(event_type, str) and event_type.strip()):
            raise CounterInvariantError("event_type must be non-empty")
        count = data.get("count", 0)
        if count < 0:
            raise CounterInvariantError("count must be non-negative")
        super().__init__(**data)

    def increment(self) -> None:
        self.count += 1


REVENUE_SINGLETON_ID = "singleton"


class RevenueTotal(SQLModel, table=True):
    """Single-row revenue accumulator (PK = REVENUE_SINGLETON_ID)."""

    __tablename__ = "revenue_total"

    id: str = Field(primary_key=True)
    total: Decimal = Field(
        sa_column=sa.Column(
            "total",
            sa.Numeric(precision=18, scale=2),
            nullable=False,
            default=Decimal("0.00"),
        ),
    )

    def __init__(self, **data: Any) -> None:
        # Default the PK so callers can construct with no args.
        data.setdefault("id", REVENUE_SINGLETON_ID)
        if data.get("id") != REVENUE_SINGLETON_ID:
            raise RevenueInvariantError(
                f"RevenueTotal is a singleton; id must be {REVENUE_SINGLETON_ID!r}"
            )
        total = data.get("total")
        if total is None:
            data["total"] = Decimal("0.00")
        elif not isinstance(total, Decimal):
            data["total"] = Decimal(str(total))
        super().__init__(**data)

    def add(self, amount: Decimal) -> None:
        if amount < 0:
            raise RevenueInvariantError("amount must be non-negative")
        self.total = (self.total + amount).quantize(Decimal("0.01"))


def get_or_create_counter(session: Session, event_type: str) -> EventCounter:
    counter = session.get(EventCounter, event_type)
    if counter is None:
        counter = EventCounter(event_type=event_type, count=0)
        session.add(counter)
        session.flush()
    return counter


def get_or_create_revenue(session: Session) -> RevenueTotal:
    revenue = session.get(RevenueTotal, REVENUE_SINGLETON_ID)
    if revenue is None:
        revenue = RevenueTotal(id=REVENUE_SINGLETON_ID, total=Decimal("0.00"))
        session.add(revenue)
        session.flush()
    return revenue
