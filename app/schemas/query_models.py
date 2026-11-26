"""Retrieval contract (Phase 3) handed to the query planner.

``RetrievalResult`` is the boundary between retrieval and reasoning: it carries
only knowledge that was checked against the schema catalog. If the LLM names a
table, column or join that does not exist, ``RetrievalValidationError`` is
raised and the request fails - there is no fallback path and no silent repair.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class RetrievalValidationError(RuntimeError):
    """The LLM returned knowledge that does not exist in the schema catalog."""


class RetrievedColumn(BaseModel):
    name: str
    data_type: str = ""
    is_primary_key: bool = False
    description: str = ""
    null_pct: float | None = None
    example: str | None = None


class RetrievedTable(BaseModel):
    name: str
    description: str = ""
    row_count: int = 0
    is_lookup: bool = False
    reason: str = Field(
        default="",
        description="Why the retrieval agent selected this table.",
    )
    columns: list[RetrievedColumn] = Field(default_factory=list)


class RetrievedRelationship(BaseModel):
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    source: Literal["analyst", "inferred"]
    confidence: float


class RetrievalResult(BaseModel):
    original_question: str
    tables: list[RetrievedTable] = Field(default_factory=list)
    relationships: list[RetrievedRelationship] = Field(default_factory=list)
    business_rules: list[str] = Field(default_factory=list)
    domain_terms: dict[str, str] = Field(default_factory=dict)
    ambiguity: str | None = Field(
        default=None,
        description=(
            "What the agent found unclear, or None. The retrieval agent still "
            "returns its best selection when this is set."
        ),
    )
    debug: dict[str, Any] = Field(
        default_factory=dict,
        description="Candidate ranks and timings. Never shown to the user.",
    )
