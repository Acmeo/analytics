# analytics

Downstream consumer of the Sales outbox. Reads the `sales.order` Redis
Stream and projects events into aggregate metrics:

- per-`event_type` counters (`OrderConfirmed`, `OrderCancelled`,
  `ShippingArranged`)
- confirmed-order revenue total: sum of `total` across `OrderConfirmed`
  payloads, parsed as `Decimal` (never `float`)

This service is **not** a totality of its own: it is a *projection* of
Sales' decisions. Its state is a function of the *set* of `event_id`s
it has seen, not of how many times each was delivered. That is the
read-side mirror of the write-side `Idempotency-Key` pattern.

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
