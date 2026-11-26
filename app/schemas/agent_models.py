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
