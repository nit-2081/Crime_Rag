"""Structured outputs produced by LLM agents.

These are the *requested* shapes sent to the model. Everything here is
untrusted until validated against the schema catalog; see
``app/agents/retrieval_agent.py``. Frontend-facing models live in
``api_models.py``; the validated retrieval contract lives in
``query_models.py``.

The retrieval agent deliberately returns tables and joins only. Asked for
columns as well, a 4B model enumerates whole column lists and mixes columns
between tables; column-level choice is the planner's job in Phase 4, where the
candidate set is already small.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.query_models import (
    OutputStructure,
    PlanAggregation,
    PlanColumn,
    PlanFilter,
    PlanJoin,
    PlanOrder,
)


class SelectedTable(BaseModel):
    table: str = Field(
        description="Exact table name copied from the catalog, including case."
    )
    reason: str = Field(
        default="",
        description="One short sentence on why this table is needed.",
    )


class RetrievalSelection(BaseModel):
    """What the retrieval agent asks for, before validation."""

    tables: list[SelectedTable] = Field(
        description="Tables needed to answer the question, most important first."
    )
    ambiguity: str | None = Field(
        default=None,
        description=(
            "Anything genuinely unclear about the question. Null when the "
            "request is unambiguous."
        ),
    )


class PlanDraft(BaseModel):
    """The planner's answer, before the pipeline stamps question and intent on it."""

    tables: list[str] = Field(
        description="Tables needed, copied exactly from the catalog block."
    )
    columns: list[PlanColumn] = Field(
        default_factory=list,
        description="Columns needed for filters, grouping, ordering and output.",
    )
    joins: list[PlanJoin] = Field(
        default_factory=list,
        description="Joins between the selected tables, taken from RELATIONSHIPS.",
    )
    filters: list[PlanFilter] = Field(default_factory=list)
    group_by: list[PlanColumn] = Field(default_factory=list)
    order_by: list[PlanOrder] = Field(default_factory=list)
    limit: int | None = Field(
        default=None, ge=1, le=1000, description="Row limit, if requested."
    )
    distinct_on: list[PlanColumn] = Field(
        default_factory=list,
        description="Columns that identify one output row, when a join could duplicate it.",
    )
    aggregation: PlanAggregation | None = None
    output_structure: OutputStructure = Field(
        default="combined",
        description=(
            "'both' when the user wants two entities listed (for example "
            "persons and their cases), otherwise 'combined'."
        ),
    )
    primary_entity: str | None = Field(
        default=None,
        description="Table whose rows one output row represents.",
    )
    notes: str = ""
