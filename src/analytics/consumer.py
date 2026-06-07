"""Redis Streams consumer for the sales.order outbox (analytics group).

Same shape as the notifications consumer: own group, XREADGROUP with
pending-recovery on startup, XACK only after the DB commit succeeds.
The loop lives in the entry point (api.py); this module exposes the
two pure-ish primitives (``ensure_group``, ``consume_once``) so the
behaviour can be unit-tested with fakeredis.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import redis
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from analytics.config import Settings
from analytics.projection import (
    ProjectionOutcome,
    UnknownEventTypeError,
    decode_entry,
    project_event,
)


def stream_name(settings: Settings) -> str:
    return f"{settings.outbox_stream_prefix}.order"


def ensure_group(redis_client: redis.Redis, settings: Settings) -> None:
    try:
        redis_client.xgroup_create(
            name=stream_name(settings),
            groupname=settings.consumer_group,
            id="0",
            mkstream=True,
        )
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def _is_nogroup(exc: redis.ResponseError) -> bool:
    """redis-py has no dedicated exception type for NOGROUP; match by prefix."""
    return str(exc).startswith("NOGROUP")


@dataclass(frozen=True)
class ConsumeStats:
    applied: int
    duplicate: int


def _process_messages(
    session_factory: sessionmaker[Session],
    redis_client: redis.Redis,
    settings: Settings,
    messages: list[tuple[bytes, dict[bytes, bytes]]],
) -> ConsumeStats:
    applied = 0
    duplicate = 0
    for message_id, fields in messages:
        entry = decode_entry(fields)
        session = session_factory()
        try:
            try:
                outcome = project_event(
                    session,
                    event_id=entry.event_id,
                    event_type=entry.event_type,
                    payload=entry.payload,
                )
            except UnknownEventTypeError:
                session.rollback()
                continue
            session.commit()
        finally:
            session.close()
        redis_client.xack(stream_name(settings), settings.consumer_group, message_id)
        if outcome == ProjectionOutcome.APPLIED:
            applied += 1
        else:
            duplicate += 1
    return ConsumeStats(applied=applied, duplicate=duplicate)


def consume_once(
    session_factory: sessionmaker[Session],
    redis_client: redis.Redis,
    settings: Settings,
) -> ConsumeStats:
    """One pass of: drain pending messages, then read new messages.

    NOGROUP self-heal: if the consumer group disappears at runtime
    (Redis FLUSHALL, restart without persistence, failover to an empty
    replica, manual XGROUP DESTROY), XREADGROUP raises a ResponseError
    whose message starts with "NOGROUP". We catch it, recreate the
    group via ``ensure_group`` (id 0, so we do not skip pending
    messages), and return an empty pass; the next cycle reads with the
    fresh group. Recreating from id 0 is safe because consumption is
    idempotent (dedup by event_id).
    """
    name = stream_name(settings)
    group = settings.consumer_group
    consumer = settings.consumer_name

    stats = ConsumeStats(applied=0, duplicate=0)

    # Drain own pending entries first (id="0").
    try:
        pending_response = redis_client.xreadgroup(
            groupname=group,
            consumername=consumer,
            streams={name: "0"},
            count=settings.batch_size,
            block=None,
        )
    except redis.ResponseError as exc:
        if _is_nogroup(exc):
            ensure_group(redis_client, settings)
            return stats
        raise
    pending = _flatten_response(pending_response)
    if pending:
        s = _process_messages(session_factory, redis_client, settings, pending)
        stats = ConsumeStats(
            applied=stats.applied + s.applied,
            duplicate=stats.duplicate + s.duplicate,
        )

    # Then read new messages (id=">").
    try:
        new_response = redis_client.xreadgroup(
            groupname=group,
            consumername=consumer,
            streams={name: ">"},
            count=settings.batch_size,
            block=settings.block_ms,
        )
    except redis.ResponseError as exc:
        if _is_nogroup(exc):
            ensure_group(redis_client, settings)
            return stats
        raise
    new_msgs = _flatten_response(new_response)
    if new_msgs:
        s = _process_messages(session_factory, redis_client, settings, new_msgs)
        stats = ConsumeStats(
            applied=stats.applied + s.applied,
            duplicate=stats.duplicate + s.duplicate,
        )

    return stats


def _flatten_response(
    response: object,
) -> list[tuple[bytes, dict[bytes, bytes]]]:
    """Flatten XREADGROUP's `[[stream, [(id, fields), ...]]]` into messages.

    Returns ``[]`` when redis-py returned ``None`` (no messages within block).
    """
    if not response:
        return []
    streams = cast(list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]], response)
    out: list[tuple[bytes, dict[bytes, bytes]]] = []
    for _stream, entries in streams:
        for message_id, fields in entries:
            out.append((message_id, fields))
    return out
