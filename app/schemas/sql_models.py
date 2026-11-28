"""SQL generation, validation and execution contracts (Phase 5).

A validated ``QueryPlan`` is rendered into one or more parameterised statements,
checked by the deterministic validator, then executed read-only. Every value the
user supplied travels as a bound parameter; identifiers come only from the
schema catalog.

Failures raise. There is no fallback SQL and no silent empty result: a query the
validator rejects or the database refuses is reported, not replaced.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SQLGenerationError(RuntimeError):
    """The plan could not be rendered into SQL."""


class SQLValidationError(RuntimeError):
    """Generated SQL failed the deterministic safety checks."""


class SQLExecutionError(RuntimeError):
    """The database rejected or failed the query."""


class SQLStatement(BaseModel):
    """One single-statement, parameterised query ready for validation."""

    label: str = Field(description="Which result set this statement produces.")
    sql: str
    params: list[Any] = Field(default_factory=list)
    row_cap: int = Field(
        default=0, description="Maximum rows the statement was limited to."
    )
    explicit_limit: bool = Field(
        default=False,
        description=(
            "True when the cap came from the user's requested limit rather "
            "than the safety default, so reaching it is not truncation."
        ),
    )


class ResultColumn(BaseModel):
    name: str
    type: str = ""


class ResultSet(BaseModel):
    label: str
    columns: list[ResultColumn] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False


class QueryResult(BaseModel):
    statements: list[str] = Field(default_factory=list)
    params: list[list[Any]] = Field(default_factory=list)
    result_sets: list[ResultSet] = Field(default_factory=list)
    diagnostics: list[str] = Field(
        default_factory=list,
        description=(
            "Read-only checks run only when the requested query returned no rows; "
            "these never replace or relax the user query."
        ),
    )
    elapsed_ms: int = 0
    attempts: int = 1
