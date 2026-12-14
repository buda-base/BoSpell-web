"""Shared test fixtures.

Each test gets a DISPOSABLE database: a fresh in-memory SQLite engine with the
full v2 schema created on it, torn down afterwards. The v2 schema is portable
(plain types + ``JSON``), so SQLite behaviour is equivalent to Postgres for the
skeleton. The app is built through its factory with that disposable session
factory and the deterministic fake corrector injected — no real model, GPU or
network is touched.
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from tispell.app import create_app
from tispell.corrector import FakeCorrector
from tispell.db.engine import create_all, drop_all, make_engine, make_sessionmaker


@pytest.fixture(autouse=True)
def _clean_auth_env(monkeypatch):
    """Keep every test in a known auth state: dev-login fallback, no admins,
    unless the test opts in."""
    for var in ("AUTH0_DOMAIN", "AUTH0_CLIENT_ID", "AUTH0_CLIENT_SECRET",
                "TISPELL_ADMIN_EMAILS", "TISPELL_DEV_USER_EMAIL",
                "SESSION_SECRET", "TISPELL_SESSION_SECRET"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def engine():
    eng = make_engine("sqlite+pysqlite:///:memory:")
    create_all(eng)
    try:
        yield eng
    finally:
        drop_all(eng)
        eng.dispose()


@pytest.fixture
def session_factory(engine):
    return make_sessionmaker(engine)


@pytest.fixture
def corrector():
    return FakeCorrector()


@pytest.fixture
def app(session_factory, corrector):
    return create_app(session_factory=session_factory, corrector=corrector)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
