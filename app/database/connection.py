"""SQL Server connectivity.

Builds an ODBC connection string from settings, exposes a lazily created
SQLAlchemy engine and a session factory, and provides a light connectivity
check.

Credentials stay in ``.env``; nothing here is written to disk or logged.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import Settings, get_settings

TRUSTED_VALUES = {"yes", "true", "1", "y"}


def _use_trusted_connection(settings: Settings) -> bool:
    return settings.sql_trusted_connection.strip().lower() in TRUSTED_VALUES


def build_odbc_connection_string(settings: Settings | None = None) -> str:
    """Build a pyodbc connection string from application settings."""
    settings = settings or get_settings()

    if not settings.sql_server_db:
        raise ValueError("SQL_SERVER_DB is not configured in .env")

    parts = [
        f"DRIVER={{{settings.sql_odbc_driver}}}",
        f"SERVER={settings.sql_server_host}",
        f"DATABASE={settings.sql_server_db}",
    ]

    if _use_trusted_connection(settings):
        parts.append("Trusted_Connection=yes")
    else:
        if not settings.sql_server_user:
            raise ValueError(
                "SQL_SERVER_USER is required when SQL_TRUSTED_CONNECTION is disabled"
            )
        parts.append(f"UID={settings.sql_server_user}")
        parts.append(f"PWD={settings.sql_server_password.get_secret_value()}")

    return ";".join(parts) + ";"


def build_sqlalchemy_url(settings: Settings | None = None) -> str:
    """Return a SQLAlchemy URL that delegates authentication to the ODBC driver."""
    return "mssql+pyodbc:///?odbc_connect=" + quote_plus(
        build_odbc_connection_string(settings)
    )


@lru_cache
def get_engine() -> Engine:
    """Return the shared SQLAlchemy engine (created on first use)."""
    return create_engine(
        build_sqlalchemy_url(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_recycle=1800,
        future=True,
    )


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


@contextmanager
def get_session() -> Iterator[Session]:
    """Yield a session that is always closed afterwards."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def check_database_connection() -> dict[str, Any]:
    """Open a connection and read basic server/database information."""
    settings = get_settings()
    with get_engine().connect() as connection:
        row = (
            connection.execute(
                text("SELECT DB_NAME() AS database_name, @@VERSION AS version")
            )
            .mappings()
            .one()
        )

    version = (row["version"] or "").strip().splitlines()
    return {
        "server": settings.sql_server_host,
        "database": row["database_name"],
        "driver": settings.sql_odbc_driver,
        "version": version[0].strip() if version else "",
    }
