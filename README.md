# analytics

Downstream consumer of the Sales outbox. Reads the `sales.order` Redis
Stream and projects events into aggregate metrics:

- per-`event_type` counters (`OrderConfirmed`, `OrderCancelled`,
  `ShippingArranged`)
- confirmed-order revenue total: sum of `total` across `OrderConfirmed`
  payloads, parsed as `Decimal` (never `float`)

In a real e-commerce, `analytics` is its own attributive totality
(dashboards, reporting, recommendations, ML pipelines, its own consistency
model — eventual, aggregated — and its own stack). **This repository
implements only the projection slice needed to make the `place_order` flow
demonstrable end-to-end** — the rest is out of scope of the reference. The
state of the projection that *is* implemented is a function of the *set* of
`event_id`s it has seen, not of how many times each was delivered.

## About this reference

This repository is part of a reference implementation accompanying a
six-article series on distributed systems architecture by Alberto Casado
Martin. The series argues that most distributed systems are *attributive
totalities* — their parts only acquire meaning in relation to the whole — and
that the canonical microservices reparto routinely confuses them with
*distributive totalities* (sets of independent peers). The full list of
articles is at the bottom of this README; the fifth and sixth articles in
particular give the framing for the boundary mechanics this repo exhibits.

### Where this repo sits in that frame

`analytics` is its **own attributive totality** when analyzed on its own
terms. From the cut of the e-commerce as a whole, it is a **formal part** —
constitutive of the e-commerce's identity, not a third-party we determine
from outside. It lives downstream of Sales: Sales publishes domain events to
the broker at the boundary with notifications and analytics; this repo
consumes that boundary.

That boundary is the canonical example the sixth article points to:
*"where Sales publishes to another totality — across the broker, to
notifications and analytics — the consumers deduplicate by event id, so an
event delivered twice is projected once."* The deduplication-by-`event_id`
pattern implemented here is the read-side mirror of the write-side
`Idempotency-Key` pattern in the payment/shipping fakes. Both are the
**same mechanism in two directions**: at-least-once delivery on the wire,
exactly-once *effect* in the projected state. Counters and the revenue
aggregate move strictly with the set of `event_id`s seen, not with the
number of redeliveries; that is what makes the projection well-defined under
at-least-once delivery.

The self-healing behaviour the consumer exhibits when it loses its place in
the stream is a corollary of the same idempotency: rebuilding from the start
and re-reading already-seen events is safe precisely because the projection
is `event_id`-deduplicated. The property that lets the system tolerate
at-least-once delivery is the same property that lets the boundary itself
survive losing its bookkeeping.

## Stream contract

- **Stream:** `f"{prefix}.order"` where `prefix` comes from
  `SALES_OUTBOX_STREAM_PREFIX` (default `"sales"`). Consumers must read
  the **same** prefix as Sales.
- **Entry fields** (redis-py returns bytes; decode and parse):
  ```
  event_id    : str  (UUID)        # the dedup key
  event_type  : str                # OrderConfirmed | OrderCancelled | ShippingArranged
  entity_id   : str                # str(order.id)
  occurred_at : str  (ISO-8601)
  payload     : str  (JSON)        # json.loads to hydrate
  ```

Decimal values in `payload` arrive as strings; parse to `Decimal`.

## Idempotency — exactly-once effect on at-least-once delivery

1. Within **one DB transaction**: `INSERT` the `event_id` into
   `processed_events` (PK = `event_id`). PK conflict → duplicate →
   **do not project**. New → insert dedup row **and** apply the
   projection (counter increment / revenue add). Commit.
2. **Only after commit**, `XACK` the stream entry.

## Consumer group

- This service uses its own group (`analytics`) on `sales.order` so it
  does not steal messages from notifications -- fan-out, not work-stealing.
- Created with `XGROUP CREATE … 0 MKSTREAM`.

## Read API

```
GET /v1/metrics
  200 -> {
    "counts": { "OrderConfirmed": <int>, "OrderCancelled": <int>, "ShippingArranged": <int> },
    "revenue_total": "<decimal-string>"
  }
```

`revenue_total` is returned as a decimal string preserving scale, like
the upstream `amount` field in the Sales contracts.

## Layout

```
src/analytics/
  config.py
  db.py
  models.py      ProcessedEvent + EventCounter + RevenueTotal
  projection.py  pure project_event
  consumer.py    ensure_group + consume_once
  api.py         FastAPI app + GET /v1/metrics + background consume loop
migrations/      alembic
tests/           pytest
```

## Running

```
uv sync
uv run alembic upgrade head
uv run uvicorn analytics.api:app --host 0.0.0.0 --port 8006
```

## Validation

```
uv run ruff check .
uv run mypy src
uv run pytest
```

## Article series

1. [The Illusion of Microservices Independence](https://www.linkedin.com/pulse/illusion-microservices-independence-alberto-casado-martin-9kwue/)
2. [Is Going Back to Monoliths Really the Solution?](https://www.linkedin.com/pulse/going-back-monoliths-really-solution-alberto-casado-martin-qlqxe/)
3. [The Forgotten Transition: From Analysis to Design, in a Field That Stopped Asking](https://www.linkedin.com/pulse/forgotten-transition-from-analysis-design-field-alberto-casado-martin-fiwle/)
4. [The Illusion of Method: How Domain-Driven Design Hides the Question It Claims to Answer](https://www.linkedin.com/pulse/illusion-method-how-domain-driven-design-hides-claims-casado-martin-sk5ee/)
5. [Place Order: Anatomy of a Bad Cut](https://www.linkedin.com/pulse/place-order-anatomy-bad-cut-alberto-casado-martin-9wz8e/)
6. [Place Order: A Cut That Holds](https://www.linkedin.com/pulse/place-order-cut-holds-alberto-casado-martin-escve/)
