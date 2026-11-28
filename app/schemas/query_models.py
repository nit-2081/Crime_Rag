"""Retrieval and planning contracts.

``RetrievalResult`` (Phase 3) is the knowledge handed to the planner.
``UnderstandOutput`` and ``QueryPlan`` (Phase 4) are the reasoning chain:
understand what the user means, then bind it to real schema objects.

Everything the LLM returns is untrusted. Retrieval and plan validation both
raise rather than substitute, so a wrong answer fails loudly instead of
producing SQL against the wrong column.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

QueryIntent = Literal["retrieve", "count", "aggregate", "compare", "other"]
QueryType = Literal[
    "new_question", "follow_up", "clarification_answer", "out_of_scope"
]
OutputStructure = Literal["combined", "both"]
FilterOperator = Literal[
    "equals",
    "not_equals",
    "in",
    "not_in",
    "contains",
    "starts_with",
    "greater_than",
    "greater_or_equal",
    "less_than",
    "less_or_equal",
    "between",
    "is_null",
    "is_not_null",
]
AggregateFunction = Literal["count", "sum", "avg", "min", "max"]
LocationType = Literal[
    "fir_registration_location",
    "crime_occurrence_location",
    "present_residence",
    "permanent_residence",
    "unspecified",
]
PersonRole = Literal["accused", "victim", "complainant", "witness", "unspecified"]
DateType = Literal[
    "fir_registration_date",
    "crime_occurrence_date",
    "arrest_date",
    "unspecified",
]
ResultGranularity = Literal["unique_person", "fir", "person_fir", "record", "unspecified"]


class RetrievalValidationError(RuntimeError):
    """The LLM returned knowledge that does not exist in the schema catalog."""


class PlanValidationError(RuntimeError):
    """A query plan references schema objects or combinations that are invalid."""


class UnderstandingError(RuntimeError):
    """The understanding step returned an unusable interpretation."""


# ---- Phase 3: retrieval ---------------------------------------------------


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
    is_bridge: bool = Field(
        default=False,
        description=(
            "True when the table was added only to connect the selected "
            "tables, because they share no direct join."
        ),
    )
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


class JoinPair(BaseModel):
    from_column: str
    to_column: str


class RetrievedCompositeRelationship(BaseModel):
    """A join needing several column pairs, e.g. State_Code + District_Code."""

    from_table: str
    to_table: str
    pairs: list[JoinPair] = Field(default_factory=list)
    source: Literal["analyst", "inferred"]
    confidence: float


class RetrievalResult(BaseModel):
    original_question: str
    tables: list[RetrievedTable] = Field(default_factory=list)
    relationships: list[RetrievedRelationship] = Field(default_factory=list)
    composite_relationships: list[RetrievedCompositeRelationship] = Field(
        default_factory=list
    )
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


# ---- Phase 4: understanding ----------------------------------------------


class RouterFilter(BaseModel):
    """A filter as the user means it, before it is bound to a column."""

    concept: str = Field(
        description="What is being filtered, e.g. gender, age, crime type."
    )
    operator: FilterOperator = "equals"
    value: str | None = Field(default=None, description="Single value.")
    value_to: str | None = Field(
        default=None, description="Upper bound when operator is 'between'."
    )
    values: list[str] = Field(
        default_factory=list, description="Values for 'in' and 'not_in'."
    )


class RouterOrder(BaseModel):
    concept: str
    direction: Literal["asc", "desc"] = "asc"


class RouterAggregation(BaseModel):
    function: AggregateFunction
    concept: str | None = Field(
        default=None, description="What is aggregated; null means row count."
    )


class UnderstandOutput(BaseModel):
    """One turn resolved and interpreted: context plus semantic intent."""

    query_type: QueryType = Field(
        description=(
            "new_question for a standalone question about the crime records, "
            "follow_up when it depends on the previous turn, "
            "clarification_answer when it answers the pending clarification. "
            "Use out_of_scope only for greetings, thanks, small talk, or a "
            "question about a different domain."
        )
    )
    resolved_query: str = Field(
        description="The question rewritten as a standalone sentence."
    )
    intent: QueryIntent = "retrieve"
    entities: list[str] = Field(
        default_factory=list,
        description="Things the user wants, e.g. accused, cases, police stations.",
    )
    attributes: list[str] = Field(
        default_factory=list,
        description="Fields asked for, e.g. name, age, address.",
    )
    filters: list[RouterFilter] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    order_by: list[RouterOrder] = Field(default_factory=list)
    limit: int | None = Field(
        default=None,
        ge=1,
        le=1000,
        description=(
            "Row limit only when the user asks to see a number of rows "
            "('top 10'). Null for counts, aggregates and everything else."
        ),
    )
    aggregation: RouterAggregation | None = None
    location_type: LocationType | None = Field(
        default=None,
        description=(
            "Semantic location requested: FIR registration, crime occurrence, "
            "present residence, permanent residence, or unspecified."
        ),
    )
    person_role: PersonRole | None = Field(
        default=None,
        description="Role of the people asked about; do not assume when ambiguous.",
    )
    date_type: DateType | None = Field(
        default=None,
        description="Whether dates refer to FIR registration, crime occurrence, or arrest.",
    )
    result_granularity: ResultGranularity | None = Field(
        default=None,
        description="Whether the result counts unique people, FIRs, person-FIR links, or records.",
    )
    needs_clarification: bool = False
    clarification_question: str | None = None
    notes: str = ""


# ---- Phase 4: plan --------------------------------------------------------


class PlanColumn(BaseModel):
    table: str
    column: str


class PlanJoin(BaseModel):
    from_table: str
    to_table: str
    pairs: list[JoinPair] = Field(default_factory=list)
    join_type: Literal["inner", "left"] = Field(
        default="inner",
        description=(
            "Join semantics. A left join preserves rows from the already-joined "
            "side when an optional dimension has no matching record."
        ),
    )


class PlanFilter(BaseModel):
    table: str
    column: str
    operator: FilterOperator
    value: str | None = None
    value_to: str | None = None
    values: list[str] = Field(default_factory=list)
    lookup_table: str | None = Field(
        default=None,
        description="Lookup table holding readable values for a coded column.",
    )
    lookup_code_column: str | None = None
    lookup_label_column: str | None = None


class PlanAggregation(BaseModel):
    function: AggregateFunction
    column: PlanColumn | None = None


class PlanOrder(BaseModel):
    column: PlanColumn
    direction: Literal["asc", "desc"] = "asc"


class QueryPlan(BaseModel):
    original_question: str
    resolved_query: str
    intent: QueryIntent
    tables: list[str] = Field(default_factory=list)
    columns: list[PlanColumn] = Field(default_factory=list)
    joins: list[PlanJoin] = Field(default_factory=list)
    filters: list[PlanFilter] = Field(default_factory=list)
    group_by: list[PlanColumn] = Field(default_factory=list)
    order_by: list[PlanOrder] = Field(default_factory=list)
    limit: int | None = Field(default=None, ge=1, le=1000)
    distinct_on: list[PlanColumn] = Field(default_factory=list)
    aggregation: PlanAggregation | None = None
    output_structure: OutputStructure = "combined"
    primary_entity: str | None = Field(
        default=None,
        description="Table whose rows one output row represents, when relevant.",
    )
    location_type: LocationType | None = None
    person_role: PersonRole | None = None
    date_type: DateType | None = None
    result_granularity: ResultGranularity | None = None
    notes: str = ""
