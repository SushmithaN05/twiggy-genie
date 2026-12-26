"""SQLAlchemy engine and session helpers."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine, event, text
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

    # Avoid pool_pre_ping's extra SELECT 1 round trip on every checkout against
    # remote Neon Postgres; pool_recycle=240 refreshes connections before Neon's
    # ~5 minute idle timeout.
    return create_engine(
        database_url,
        pool_pre_ping=False,
        pool_recycle=240,
        pool_size=5,
        max_overflow=10,
        future=True,
    )


def get_engine() -> Engine:
    settings = get_settings()
    return create_engine_from_url(settings.database_url)


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    target_engine = engine if engine is not None else get_engine()
    return sessionmaker(bind=target_engine, expire_on_commit=False, future=True)


def init_db(engine: Engine) -> None:
    """Create all tables if they do not already exist and apply lightweight migrations."""
    from app import models  # noqa: F401 - ensures metadata is populated

    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations(engine)


def ensure_schema_migrations(engine: Engine) -> None:
    """Idempotently add columns introduced after Phase 1 on existing databases."""
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE confirmations "
                    "ADD COLUMN IF NOT EXISTS allergens_hash VARCHAR(64) NOT NULL DEFAULT ''"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE chat_sessions "
                    "ADD COLUMN IF NOT EXISTS active_budget INTEGER"
                )
            )
    elif engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            conf_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(confirmations)")).all()
            }
            if conf_cols and "allergens_hash" not in conf_cols:
                conn.execute(
                    text(
                        "ALTER TABLE confirmations "
                        "ADD COLUMN allergens_hash VARCHAR(64) NOT NULL DEFAULT ''"
                    )
                )
            chat_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(chat_sessions)")).all()
            }
            if chat_cols and "active_budget" not in chat_cols:
                conn.execute(
                    text("ALTER TABLE chat_sessions ADD COLUMN active_budget INTEGER")
                )
