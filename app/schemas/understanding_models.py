"""Pydantic models for the Question Understanding component."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal[
    "general_chat",
    "database_query",
    "clarification_needed",
    "unsupported",
]

FilterOperator = Literal[
    "equals",
    "not_equals",
    "in",
    "between",
    "greater_than",
    "less_than",
    "contains",
]

Aggregation = Literal["none", "count", "sum", "avg", "min", "max"]

SortOrder = Literal["none", "asc", "desc"]


class ExtractedFilter(BaseModel):
    """One restriction extracted from a database question."""

    concept: str = Field(
        default="",
        description="Everyday concept name, e.g. gender, age, district, crime type.",
    )
    operator: FilterOperator = Field(
        default="equals",
        description="How the value(s) apply to the concept.",
    )
    value: str = Field(
        default="",
        description="Single filter value as written by the user.",
    )
    values: list[str] = Field(
        default_factory=list,
        description="Multiple allowed values for the in / not_in operators.",
    )
    value_to: str = Field(
        default="",
        description="Upper bound for the between operator.",
    )


class QuestionUnderstanding(BaseModel):
    """Classification and extracted details for the current user message."""

    intent: Intent = Field(description="The single intent for this message.")
    resolved_question: str = Field(
        default="",
        description="Standalone rewrite of the question using conversation history.",
    )
    entities: list[str] = Field(
        default_factory=list,
        description="Main subjects such as accused, FIR, case, victim or police station.",
    )
    filters: list[ExtractedFilter] = Field(
        default_factory=list,
        description="Named restrictions on the question.",
    )
    group_by: list[str] = Field(
        default_factory=list,
        description="Concepts the user wants results grouped by.",
    )
    aggregation: Aggregation = Field(
        default="none",
        description="Aggregate requested, if any.",
    )
    aggregation_target: str = Field(
        default="",
        description="What the aggregate is counted or calculated over.",
    )
    sort: SortOrder = Field(
        default="none",
        description="Requested sort direction.",
    )
    limit: int = Field(
        default=0,
        description="Requested row limit, or 0 when no limit was asked for.",
    )
    clarification_question: str = Field(
        default="",
        description="One short question when intent is clarification_needed.",
    )
    reason: str = Field(
        default="",
        description="Short explanation of the classification.",
    )
