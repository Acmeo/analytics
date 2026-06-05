"""Shared fixtures for analytics tests.

In-memory SQLite per-test wired into the FastAPI app via
``dependency_overrides``. The lifespan that spawns the consumer thread
is skipped here -- tests drive the projection directly.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, StaticPool, create_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session, SQLModel

from analytics import models  # noqa: F401  register tables on metadata
from analytics.api import app, get_session


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(eng)
    try:
        yield eng
    finally:
        SQLModel.metadata.drop_all(eng)
        eng.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    s = session_factory()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def client(session_factory: sessionmaker[Session]) -> Generator[TestClient, None, None]:
    def _override() -> Iterator[Session]:
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    api: FastAPI = app
    api.dependency_overrides[get_session] = _override
    # NOTE: TestClient is *not* used as a context manager; that skips
    # the lifespan which would otherwise spawn the consumer thread.
    try:
        yield TestClient(api)
    finally:
        api.dependency_overrides.pop(get_session, None)
