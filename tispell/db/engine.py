"""Engine, session factory, schema creation and a connection health check.

``DATABASE_URL`` is read from the environment only (never hard-coded). In prod
it points at managed Postgres, e.g.::

    postgresql+psycopg2://user:pass@host:5432/tispell

A bare ``postgres://`` / ``postgresql://`` URL (as most hosts hand out) is
accepted and normalised to the psycopg2 driver.

For tests, build a disposable engine with :func:`make_engine` pointed at an
in-memory SQLite URL (``sqlite+pysqlite:///:memory:``) — the v2 schema is
portable across both backends (plain types + ``JSON``), so SQLite behaviour is
equivalent for the skeleton.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import Base

DATABASE_URL_ENV = "DATABASE_URL"

_engine: Optional[Engine] = None
_Session: Optional[sessionmaker] = None


def _normalise(url: str) -> str:
    """Pin the psycopg2 driver for bare postgres URLs (what hosts hand out)."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


def get_database_url() -> str:
    """The configured ``DATABASE_URL`` or raise if it is unset."""
    url = os.environ.get(DATABASE_URL_ENV)
    if not url:
        raise RuntimeError(
            "%s is not set. Point it at managed Postgres (prod) or a local "
            "postgres container (dev)." % DATABASE_URL_ENV)
    return _normalise(url)


def make_engine(url: Optional[str] = None, echo: bool = False) -> Engine:
    """A fresh engine. ``url`` defaults to ``DATABASE_URL`` from the env.

    An in-memory SQLite URL is given a :class:`StaticPool` and a disabled
    same-thread check, so a single in-memory database is shared across the
    connections a :class:`~fastapi.testclient.TestClient` opens.
    """
    url = url or get_database_url()
    if url.startswith("sqlite") and ":memory:" in url:
        return create_engine(
            url, echo=echo, future=True,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool)
    return create_engine(url, echo=echo, pool_pre_ping=True, future=True)


def get_engine() -> Engine:
    """A process-wide lazily-created engine bound to ``DATABASE_URL``."""
    global _engine
    if _engine is None:
        _engine = make_engine()
    return _engine


def make_sessionmaker(engine: Engine) -> sessionmaker:
    """A session factory bound to a specific engine (used by tests + the app)."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True,
                        class_=Session)


def get_sessionmaker() -> sessionmaker:
    """A process-wide session factory bound to :func:`get_engine`."""
    global _Session
    if _Session is None:
        _Session = make_sessionmaker(get_engine())
    return _Session


@contextmanager
def session_scope(factory: Optional[sessionmaker] = None) -> Iterator[Session]:
    """A transactional session: commit on success, rollback on error."""
    factory = factory or get_sessionmaker()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# Columns added after a table first shipped. ``create_all`` never alters an
# existing table, so these are added by hand if missing (idempotent).
_ADDED_COLUMNS = (
    ("segments", "stage_outputs", "JSON"),
    ("documents", "status_detail", "TEXT"),
    ("reviews", "suggestion_feedback", "JSON"),
    ("segments", "scored_at", "TIMESTAMP"),
)


def _ensure_columns(engine: Engine) -> None:
    from sqlalchemy import inspect
    insp = inspect(engine)
    for table, column, ddl_type in _ADDED_COLUMNS:
        if not insp.has_table(table):
            continue
        if column in {c["name"] for c in insp.get_columns(table)}:
            continue
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE %s ADD COLUMN %s %s"
                              % (table, column, ddl_type)))


def create_all(engine: Optional[Engine] = None) -> None:
    """Create any missing tables/columns. Idempotent; the stand-in for Alembic."""
    eng = engine or get_engine()
    Base.metadata.create_all(eng)
    _ensure_columns(eng)


def drop_all(engine: Optional[Engine] = None) -> None:
    """Drop every table. For dev/test resets only."""
    Base.metadata.drop_all(engine or get_engine())


def health_check(engine: Optional[Engine] = None) -> bool:
    """True when a trivial ``SELECT 1`` round-trips to the database."""
    try:
        with (engine or get_engine()).connect() as conn:
            return conn.execute(text("SELECT 1")).scalar() == 1
    except Exception:
        return False
