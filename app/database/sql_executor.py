"""Read-only SQL execution (Phase 5).

Each validated statement runs on its own connection with a query timeout and a
server-side lock timeout. Rows are fetched up to the statement's cap, and one
extra row is requested when the cap is the safety default so truncation is
detected exactly rather than guessed.

Errors are sanitized: the caller gets the SQLSTATE and a short message; the full
detail is logged. A transient failure (deadlock, timeout, dropped connection) is
retried once. Everything else raises, so a broken query is never reported as an
empty result.
"""

from __future__ import annotations

import base64
import logging
import time
from datetime import date, datetime, time as time_of_day
from decimal import Decimal
from typing import Any

import pyodbc

from app.config.settings import Settings, get_settings
from app.database.connection import get_engine
from app.schemas.sql_models import (
    QueryResult,
    ResultColumn,
    ResultSet,
    SQLExecutionError,
    SQLStatement,
)

logger = logging.getLogger(__name__)

_TRANSIENT_SQLSTATES = {"40001", "HYT00", "HYT01", "08S01", "08001", "08004"}
_TRANSIENT_WORDS = ("deadlock", "timeout", "connection is busy")


def _is_transient(sqlstate: str, message: str) -> bool:
    if sqlstate in _TRANSIENT_SQLSTATES:
        return True
    lowered = message.lower()
    return any(word in lowered for word in _TRANSIENT_WORDS)


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time_of_day)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


def _run_once(statement: SQLStatement, settings: Settings) -> ResultSet:
    connection = get_engine().raw_connection()
    cursor = None
    try:
        connection.timeout = settings.sql_timeout_seconds
        cursor = connection.cursor()
        cursor.execute(f"SET LOCK_TIMEOUT {settings.sql_timeout_seconds * 1000}")

        if statement.params:
            cursor.execute(statement.sql, *statement.params)
        else:
            cursor.execute(statement.sql)

        description = cursor.description or []
        names = [column[0] for column in description]
        fetch_rows = statement.row_cap + (
            0 if statement.explicit_limit else 1
        )
        raw = cursor.fetchmany(fetch_rows) if fetch_rows else cursor.fetchall()

        truncated = (
            not statement.explicit_limit
            and statement.row_cap > 0
            and len(raw) > statement.row_cap
        )
        if truncated:
            raw = raw[: statement.row_cap]

        rows = [
            {name: _json_value(row[index]) for index, name in enumerate(names)}
            for row in raw
        ]
        return ResultSet(
            label=statement.label,
            columns=[ResultColumn(name=name) for name in names],
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
        )
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()


def execute_statements(
    statements: list[SQLStatement],
    settings: Settings | None = None,
) -> QueryResult:
    settings = settings or get_settings()
    result_sets: list[ResultSet] = []
    attempts = 1

    for statement in statements:
        started = time.perf_counter()
        try:
            result_sets.append(_run_once(statement, settings))
        except pyodbc.Error as exc:
            sqlstate = str(exc.args[0]) if exc.args else ""
            message = str(exc.args[1]) if len(exc.args) > 1 else str(exc)
            logger.exception("SQL execution failed (%s)", sqlstate)

            if _is_transient(sqlstate, message):
                attempts = max(attempts, 2)
                logger.warning("Retrying transient SQL failure once")
                try:
                    result_sets.append(_run_once(statement, settings))
                except pyodbc.Error as retry_exc:
                    retry_state = str(retry_exc.args[0]) if retry_exc.args else ""
                    retry_message = (
                        str(retry_exc.args[1])
                        if len(retry_exc.args) > 1
                        else str(retry_exc)
                    )
                    logger.exception("SQL retry failed (%s)", retry_state)
                    raise SQLExecutionError(
                        f"SQLSTATE {retry_state}: {retry_message[:300]}"
                    ) from retry_exc
            else:
                raise SQLExecutionError(
                    f"SQLSTATE {sqlstate}: {message[:300]}"
                ) from exc

        logger.debug(
            "Statement %s returned %d rows in %.0f ms",
            statement.label,
            result_sets[-1].row_count,
            (time.perf_counter() - started) * 1000,
        )

    return QueryResult(
        statements=[statement.sql for statement in statements],
        params=[list(statement.params) for statement in statements],
        result_sets=result_sets,
        attempts=attempts,
    )
