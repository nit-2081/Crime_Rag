"""Query planner agent (Phase 4).

Binds the interpreted question to real schema objects: columns, filters,
grouping and aggregation. Table names are an enum of the retrieved tables, so
decoding cannot name a table retrieval never offered.

Joins are not asked of the model. Retrieval already fixed the table set and
every relationship between those tables, so the joins that connect them are a
spanning tree over known edges, computed in ``_spanning_joins``. This is the one
part of a plan the 4B model reliably got wrong, and it is deterministic anyway.

Validation is deterministic and separate (``app.planning.plan_validator``). The
planner gets exactly one repair attempt when validation fails: the model is shown
its own plan and the error, then asked to correct it. A second failure raises -
there is no fallback plan.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, create_model

from app.knowledge.schema_catalog import CatalogTable, get_catalog
from app.llm.provider_manager import get_manager
from app.planning.plan_validator import validate_plan
from app.prompts.planner_prompt import build_messages
from app.schemas.agent_models import PlanDraft
from app.schemas.query_models import (
    JoinPair,
    PlanAggregation,
    PlanColumn,
    PlanFilter,
    PlanJoin,
    PlanOrder,
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    UnderstandOutput,
)

DEFAULT_MAX_TOKENS = 1600


def _draft_model(tables: list[CatalogTable], understanding: UnderstandOutput):
    """PlanDraft with every table reference constrained to the retrieved names.

    Constraining only the top-level ``tables`` list still lets the model write a
    join or filter against a table it never selected. Constraining the nested
    models too means decoding cannot produce a foreign table name anywhere in
    the plan.

    The interpretation also constrains the shape: a list query cannot carry an
    aggregation, a counted query must, and a grouped query must have at least
    one group_by column. The decision itself was made by the understanding step;
    the schema only stops the planner from contradicting it.
    """
    names = tuple(table.name for table in tables)
    table_name = Literal.__getitem__(names)

    column = create_model(
        "PlanColumnDraft", __base__=PlanColumn, table=(table_name, ...)
    )
    filter_ = create_model(
        "PlanFilterDraft", __base__=PlanFilter, table=(table_name, ...)
    )
    order = create_model(
        "PlanOrderDraft", __base__=PlanOrder, column=(column, ...)
    )
    aggregation = create_model(
        "PlanAggregationDraft",
        __base__=PlanAggregation,
        column=(column | None, None),
    )

    if understanding.intent == "retrieve":
        aggregation_field = (None, None)
    else:
        aggregation_field = (aggregation, ...)

    if understanding.intent == "aggregate" and understanding.group_by:
        group_by_field = (
            list[column],
            Field(default_factory=list, min_length=1),
        )
    else:
        group_by_field = (list[column], Field(default_factory=list))

    if understanding.intent == "retrieve":
        columns_field = (
            list[column],
            Field(default_factory=list, min_length=1),
        )
    else:
        columns_field = (list[column], Field(default_factory=list))

    return create_model(
        "PlanDraft",
        __base__=PlanDraft,
        tables=(
            list[table_name],
            Field(
                default_factory=lambda: list(names),
                description="Tables needed, copied from the catalog block.",
            ),
        ),
        columns=columns_field,
        joins=(list[PlanJoin], Field(default_factory=list)),
        filters=(list[filter_], Field(default_factory=list)),
        group_by=group_by_field,
        order_by=(list[order], Field(default_factory=list)),
        distinct_on=(list[column], Field(default_factory=list)),
        aggregation=aggregation_field,
        primary_entity=(table_name | None, None),
    )


def _call(messages, model) -> PlanDraft:
    return get_manager().complete_structured(
        messages,
        model,
        agent="planner",
        temperature=0.0,
        max_tokens=DEFAULT_MAX_TOKENS,
    )


def _spanning_joins(
    retrieval: RetrievalResult, table_names: list[str]
) -> list[PlanJoin]:
    """Pick the joins that connect the plan's tables into one tree.

    Retrieval already fixed the table set and every relationship between those
    tables. Choosing which of those edges to use is a spanning-tree problem, not
    a reasoning one, so it is computed here instead of asked of the model, which
    is what the planner reliably got wrong.

    Composite edges are considered first. When a single-column edge and a
    composite edge connect the same pair, the composite one is the correct
    join: ``PS_Code`` alone is not unique, so joining on it multiplies rows.
    """
    if len(table_names) <= 1:
        return []

    edges: list[tuple[str, str, PlanJoin]] = []
    for rel in retrieval.composite_relationships:
        edges.append(
            (
                rel.from_table,
                rel.to_table,
                PlanJoin(
                    from_table=rel.from_table,
                    to_table=rel.to_table,
                    pairs=[
                        JoinPair(from_column=p.from_column, to_column=p.to_column)
                        for p in rel.pairs
                    ],
                ),
            )
        )
    for rel in retrieval.relationships:
        edges.append(
            (
                rel.from_table,
                rel.to_table,
                PlanJoin(
                    from_table=rel.from_table,
                    to_table=rel.to_table,
                    pairs=[JoinPair(from_column=rel.from_column, to_column=rel.to_column)],
                ),
            )
        )

    connected = {table_names[0].lower()}
    remaining = {name.lower() for name in table_names} - connected
    chosen: list[PlanJoin] = []

    progress = True
    while remaining and progress:
        progress = False
        for left, right, join in edges:
            left_l, right_l = left.lower(), right.lower()
            if left_l in connected and right_l in remaining:
                chosen.append(join)
                connected.add(right_l)
                remaining.discard(right_l)
                progress = True
            elif right_l in connected and left_l in remaining:
                chosen.append(join)
                connected.add(left_l)
                remaining.discard(left_l)
                progress = True

    if remaining:
        raise PlanValidationError(
            "retrieved tables cannot be connected: "
            + ", ".join(sorted(remaining))
            + " have no relationship to the rest"
        )
    return chosen


def _assemble(
    original_question: str,
    understanding: UnderstandOutput,
    draft: PlanDraft,
    table_names: list[str],
    joins: list[PlanJoin],
) -> QueryPlan:
    return QueryPlan(
        original_question=original_question,
        resolved_query=understanding.resolved_query,
        intent=understanding.intent,
        tables=list(table_names),
        columns=draft.columns,
        joins=joins,
        filters=draft.filters,
        group_by=draft.group_by,
        order_by=draft.order_by,
        limit=draft.limit,
        distinct_on=draft.distinct_on,
        aggregation=draft.aggregation,
        output_structure=draft.output_structure,
        primary_entity=(
            draft.primary_entity if draft.output_structure == "both" else None
        ),
        notes=draft.notes,
    )


def plan(
    original_question: str,
    understanding: UnderstandOutput,
    retrieval: RetrievalResult,
    *,
    allow_repair: bool = True,
) -> QueryPlan:
    catalog = get_catalog()
    tables = [
        table
        for table in (catalog.get_table(item.name) for item in retrieval.tables)
        if table is not None
    ]
    if not tables:
        raise PlanValidationError("retrieval produced no usable tables to plan against")

    messages = build_messages(understanding, retrieval, tables)
    model = _draft_model(tables, understanding)
    table_names = [table.name for table in tables]
    joins = _spanning_joins(retrieval, table_names)

    draft = _call(messages, model)
    plan_result = _assemble(
        original_question, understanding, draft, table_names, joins
    )

    try:
        validate_plan(plan_result, retrieval, understanding=understanding)
        return plan_result
    except PlanValidationError as exc:
        if not allow_repair:
            raise
        error_message = str(exc)

    repair_messages = messages + [
        {"role": "assistant", "content": draft.model_dump_json()},
        {
            "role": "user",
            "content": (
                f"That plan is invalid: {error_message}. "
                "Return a corrected plan as JSON."
            ),
        },
    ]
    repaired = _call(repair_messages, model)
    plan_result = _assemble(
        original_question, understanding, repaired, table_names, joins
    )
    validate_plan(plan_result, retrieval, understanding=understanding)
    return plan_result
