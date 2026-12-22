"""SQLAlchemy engine and session helpers."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def create_engine_from_url(database_url: str) -> Engine:
    """Create a SQLAlchemy 2.0 engine configured for Postgres or SQLite."""
    if database_url.startswith("sqlite"):
        engine = create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            future=True,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine

    return create_engine(database_url, pool_pre_ping=True, future=True)


def get_engine() -> Engine:
    settings = get_settings()
    return create_engine_from_url(settings.database_url)


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    target_engine = engine if engine is not None else get_engine()
    return sessionmaker(bind=target_engine, expire_on_commit=False, future=True)


def init_db(engine: Engine) -> None:
    """Create all tables if they do not already exist."""
    from app import models  # noqa: F401 - ensures metadata is populated

    Base.metadata.create_all(bind=engine)
