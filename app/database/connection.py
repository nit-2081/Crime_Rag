"""Read-only SQL Server access through SQLAlchemy and pyodbc.

Connection details come from the existing ``sql_server_*`` settings. Every
statement is validated as a single read-only ``SELECT`` and executed inside a
transaction that is always rolled back.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import sqlglot
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL
from sqlalchemy.exc import SQLAlchemyError
from sqlglot import exp

from app.config.settings import get_settings


class DatabaseError(RuntimeError):
    """A SQL Server operation could not be completed."""


class DatabaseConnectionError(DatabaseError):
    """SQL Server is unreachable or its configuration is invalid."""


class ReadOnlyViolation(DatabaseError):
    """A statement was rejected because database access is read-only."""


def _is_trusted() -> bool:
    value = get_settings().sql_trusted_connection.strip().lower()
    return value in {"1", "true", "yes", "y"}


def _credentials() -> tuple[str, str]:
    """Prefer the reserved read-only login, falling back to the main login."""
    settings = get_settings()
    readonly_user = settings.sql_readonly_user.strip()
    readonly_password = settings.sql_readonly_password.get_secret_value()
    if readonly_user and readonly_password:
        return readonly_user, readonly_password

    user = settings.sql_server_user.strip()
    password = settings.sql_server_password.get_secret_value()
    if not user:
        raise DatabaseConnectionError(
            "SQL authentication is enabled but no SQL Server user is configured."
        )
    return user, password


def _connection_url() -> URL:
    settings = get_settings()
    host = settings.sql_server_host.strip()
    database = settings.sql_server_db.strip()
    if not host or not database:
        raise DatabaseConnectionError(
            "SQL Server host and database must be configured."
        )

    query = {"driver": settings.sql_odbc_driver}
    if _is_trusted():
        return URL.create(
            "mssql+pyodbc",
            host=host,
            database=database,
            query=query,
        )

    user, password = _credentials()
    return URL.create(
        "mssql+pyodbc",
        host=host,
        database=database,
        username=user,
        password=password,
        query=query,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the cached SQLAlchemy engine for the configured database."""
    settings = get_settings()
    url = _connection_url()
    try:
        return create_engine(url, pool_pre_ping=True)
    except Exception as exc:  # noqa: BLE001 - driver/config errors vary by platform
        raise DatabaseConnectionError(
            f"Could not create a connection to '{settings.sql_server_db}' on "
            f"'{settings.sql_server_host}' using driver "
            f"'{settings.sql_odbc_driver}': {exc}"
        ) from exc


def _ensure_read_only(sql: str) -> None:
    """Reject anything that is not a single read-only query."""
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item]
    except sqlglot.errors.SqlglotError as exc:
        raise ReadOnlyViolation(
            "Only a single read-only SELECT statement is allowed."
        ) from exc

    if len(statements) != 1:
        raise ReadOnlyViolation(
            "Only a single read-only SELECT statement is allowed."
        )

    statement = statements[0]
    if not isinstance(statement, (exp.Select, exp.SetOperation)):
        raise ReadOnlyViolation(
            "Only SELECT statements are allowed; write operations are disabled."
        )
    if isinstance(statement, exp.Select) and statement.args.get("into"):
        raise ReadOnlyViolation("SELECT INTO is not allowed.")


def fetch_all(
    sql: str,
    params: dict[str, Any] | None = None,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Run a read-only query and return its rows as dictionaries."""
    _ensure_read_only(sql)

    settings = get_settings()
    limit = max_rows if max_rows is not None else settings.sql_max_rows
    limit = max(1, min(int(limit), settings.sql_hard_max_rows))

    try:
        with get_engine().connect() as connection:
            transaction = connection.begin()
            try:
                result = connection.execute(text(sql), params or {})
                rows = [dict(row) for row in result.mappings().fetchmany(limit)]
            finally:
                if transaction.is_active:
                    transaction.rollback()
    except DatabaseError:
        raise
    except SQLAlchemyError as exc:
        raise DatabaseError(
            f"SQL query failed on database '{settings.sql_server_db}': {exc}"
        ) from exc

    return rows


def check_connection() -> bool:
    """Verify that SQL Server is reachable with a simple SELECT."""
    settings = get_settings()
    try:
        rows = fetch_all("SELECT 1 AS ok")
    except DatabaseError as exc:
        raise DatabaseConnectionError(
            f"Could not connect to database '{settings.sql_server_db}' on "
            f"'{settings.sql_server_host}': {exc}"
        ) from exc

    if not rows:
        raise DatabaseConnectionError(
            f"Connection to database '{settings.sql_server_db}' returned no result."
        )
    return True
