"""Deterministic plan validation (Phase 4).

The architecture requires this step to be deterministic, and it is: no model is
involved. It either accepts the plan or raises ``PlanValidationError``. There is
no repair here and no substitution - the planner gets one chance to fix the
error, and a second failure propagates.

Checks mirror section 6.4: tables and columns exist, joins are declared,
filters are well formed, aggregation matches grouping, and the output structure
is internally consistent.
"""

from __future__ import annotations

from app.knowledge.schema_catalog import CatalogTable, SchemaCatalog, get_catalog
from app.schemas.query_models import (
    JoinPair,
    PlanColumn,
    PlanFilter,
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    UnderstandOutput,
)

MAX_LIMIT = 1000
_RANGE_OPERATORS = {"between"}
_LIST_OPERATORS = {"in", "not_in"}
_NULL_OPERATORS = {"is_null", "is_not_null"}


def _fail(message: str) -> None:
    raise PlanValidationError(message)


def _column_key(column: PlanColumn) -> tuple[str, str]:
    return (column.table.lower(), column.column.lower())


def _check_column(
    column: PlanColumn, tables: dict[str, CatalogTable], context: str
) -> None:
    table = tables.get(column.table.lower())
    if table is None:
        _fail(f"{context}: table {column.table!r} is not part of the plan")
    if table.get_column(column.column) is None:
        _fail(
            f"{context}: column {column.column!r} does not exist on {table.name}"
        )


def _check_filter(
    item: PlanFilter,
    tables: dict[str, CatalogTable],
    catalog: SchemaCatalog,
) -> None:
    table = tables.get(item.table.lower())
    if table is None:
        _fail(f"filter: table {item.table!r} is not part of the plan")
    if table.get_column(item.column) is None:
        _fail(f"filter: column {item.column!r} does not exist on {table.name}")

    if item.operator in _RANGE_OPERATORS:
        if not item.value or not item.value_to:
            _fail(
                f"filter on {table.name}.{item.column}: 'between' needs "
                "both value and value_to"
            )
    elif item.operator in _LIST_OPERATORS:
        if not item.values:
            _fail(
                f"filter on {table.name}.{item.column}: '{item.operator}' "
                "needs values"
            )
    elif item.operator in _NULL_OPERATORS:
        if item.value or item.values:
            _fail(
                f"filter on {table.name}.{item.column}: '{item.operator}' "
                "takes no value"
            )
    elif not item.value:
        _fail(
            f"filter on {table.name}.{item.column}: '{item.operator}' needs a value"
        )

    lookup_fields = (
        item.lookup_table,
        item.lookup_code_column,
        item.lookup_label_column,
    )
    if any(lookup_fields):
        if not all(lookup_fields):
            _fail(
                f"filter on {table.name}.{item.column}: lookup needs table, "
                "code column and label column together"
            )
        lookup = catalog.get_table(item.lookup_table or "")
        if lookup is None:
            _fail(f"filter: lookup table {item.lookup_table!r} does not exist")
        if lookup.get_column(item.lookup_code_column or "") is None:
            _fail(
                f"filter: lookup code column {item.lookup_code_column!r} "
                f"does not exist on {lookup.name}"
            )
        if lookup.get_column(item.lookup_label_column or "") is None:
            _fail(
                f"filter: lookup label column {item.lookup_label_column!r} "
                f"does not exist on {lookup.name}"
            )


def _single_edge_matches(
    catalog: SchemaCatalog,
    from_table: str,
    to_table: str,
    pair: JoinPair,
) -> bool:
    wanted = (
        from_table.lower(),
        pair.from_column.lower(),
        to_table.lower(),
        pair.to_column.lower(),
    )
    reversed_wanted = (wanted[2], wanted[3], wanted[0], wanted[1])
    for rel in catalog.relationships:
        if rel.key() in (wanted, reversed_wanted):
            return True
    return False


def _composite_edge_matches(
    catalog: SchemaCatalog,
    from_table: str,
    to_table: str,
    pairs: list[JoinPair],
) -> bool:
    wanted = {
        (pair.from_column.lower(), pair.to_column.lower()) for pair in pairs
    }
    for rel in catalog.composite_relationships:
        same_direction = (
            rel.from_table.lower() == from_table.lower()
            and rel.to_table.lower() == to_table.lower()
        )
        reverse = (
            rel.from_table.lower() == to_table.lower()
            and rel.to_table.lower() == from_table.lower()
        )
        if not (same_direction or reverse):
            continue
        declared = {(a.lower(), b.lower()) for a, b in rel.pairs}
        if reverse:
            declared = {(b, a) for a, b in declared}
        if declared == wanted:
            return True
    return False


def _check_join(
    plan: QueryPlan, catalog: SchemaCatalog, tables: dict[str, CatalogTable]
) -> None:
    selected = {name.lower() for name in plan.tables}

    for join in plan.joins:
        if join.from_table.lower() not in selected:
            _fail(f"join: table {join.from_table!r} is not part of the plan")
        if join.to_table.lower() not in selected:
            _fail(f"join: table {join.to_table!r} is not part of the plan")
        if not join.pairs:
            _fail(
                f"join {join.from_table} -> {join.to_table}: no column pairs given"
            )

        if len(join.pairs) == 1:
            pair = join.pairs[0]
            from_table = tables[join.from_table.lower()]
            to_table = tables[join.to_table.lower()]
            if from_table.get_column(pair.from_column) is None:
                _fail(
                    f"join: column {pair.from_column!r} does not exist on "
                    f"{from_table.name}"
                )
            if to_table.get_column(pair.to_column) is None:
                _fail(
                    f"join: column {pair.to_column!r} does not exist on "
                    f"{to_table.name}"
                )
            if _single_edge_matches(
                catalog, join.from_table, join.to_table, pair
            ):
                continue

        if _composite_edge_matches(
            catalog, join.from_table, join.to_table, join.pairs
        ):
            continue

        _fail(
            f"join {join.from_table} -> {join.to_table} is not a declared "
            "relationship"
        )

    # Every table must be reachable from the first one.
    if len(plan.tables) > 1:
        adjacency: dict[str, set[str]] = {
            name.lower(): set() for name in plan.tables
        }
        for join in plan.joins:
            left, right = join.from_table.lower(), join.to_table.lower()
            adjacency[left].add(right)
            adjacency[right].add(left)
        start = next(iter(adjacency))
        seen = {start}
        stack = [start]
        while stack:
            node = stack.pop()
            for neighbour in adjacency[node]:
                if neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        unreachable = set(adjacency) - seen
        if unreachable:
            _fail(
                "plan is not connected: "
                + ", ".join(sorted(unreachable))
                + " cannot be reached through joins"
            )


def _check_understanding(plan: QueryPlan, understanding: UnderstandOutput) -> None:
    """The plan must do what the interpretation says, no more and no less."""
    if understanding.intent == "retrieve" and plan.aggregation is not None:
        _fail(
            "intent is retrieve but the plan aggregates; a list query must not "
            "count or aggregate"
        )
    if understanding.intent == "retrieve" and plan.group_by:
        _fail("intent is retrieve but the plan groups rows; a list must not group")
    if understanding.intent == "retrieve" and not plan.columns:
        _fail("intent is retrieve but the plan selects no columns to show")
    if understanding.intent == "count" and plan.group_by:
        _fail(
            "intent is count but the plan groups rows; a grouped count is intent "
            "aggregate"
        )
    if understanding.intent == "count":
        if plan.aggregation is None or plan.aggregation.function != "count":
            _fail("intent is count but the plan does not count rows")
    if understanding.intent == "aggregate":
        if plan.aggregation is None:
            _fail("intent is aggregate but the plan has no aggregation")
        if understanding.group_by and not plan.group_by:
            _fail(
                "the interpretation groups by "
                + ", ".join(understanding.group_by)
                + " but the plan has no group_by"
            )

    if understanding.filters and not plan.filters:
        _fail(
            "the interpretation has filters ("
            + ", ".join(item.concept for item in understanding.filters)
            + ") but the plan has none"
        )
    if not understanding.filters and plan.filters:
        _fail(
            "the plan adds filters the interpretation does not contain: "
            + ", ".join(f"{item.table}.{item.column}" for item in plan.filters)
        )
    if understanding.limit is None and plan.limit is not None:
        _fail(
            f"the plan sets limit {plan.limit} but the interpretation has none"
        )


def validate_plan(
    plan: QueryPlan,
    retrieval: RetrievalResult,
    catalog: SchemaCatalog | None = None,
    understanding: UnderstandOutput | None = None,
) -> None:
    catalog = catalog or get_catalog()

    if not plan.tables:
        _fail("plan selects no tables")

    retrieved = {table.name.lower() for table in retrieval.tables}
    tables: dict[str, CatalogTable] = {}
    for name in plan.tables:
        table = catalog.get_table(name)
        if table is None:
            _fail(f"plan uses unknown table {name!r}")
        if name.lower() not in retrieved:
            _fail(
                f"plan uses table {name!r} that retrieval did not provide; "
                "the planner may only bind to retrieved tables"
            )
        tables[name.lower()] = table

    for column in plan.columns:
        _check_column(column, tables, "column")

    for item in plan.filters:
        _check_filter(item, tables, catalog)

    _check_join(plan, catalog, tables)

    for column in plan.group_by:
        _check_column(column, tables, "group_by")

    for order in plan.order_by:
        _check_column(order.column, tables, "order_by")

    for column in plan.distinct_on:
        _check_column(column, tables, "distinct_on")

    if plan.aggregation is not None:
        if plan.aggregation.function != "count" and plan.aggregation.column is None:
            _fail(
                f"aggregation {plan.aggregation.function!r} needs a column"
            )
        if plan.aggregation.column is not None:
            _check_column(
                plan.aggregation.column, tables, "aggregation"
            )
        aggregated = (
            {_column_key(plan.aggregation.column)}
            if plan.aggregation.column is not None
            else set()
        )
        grouped = {_column_key(column) for column in plan.group_by}
        ungrouped = [
            column
            for column in plan.columns
            if _column_key(column) not in grouped
            and _column_key(column) not in aggregated
        ]
        if ungrouped and not plan.group_by:
            names = ", ".join(
                f"{column.table}.{column.column}" for column in ungrouped[:3]
            )
            _fail(
                f"aggregation is used but {names} is neither aggregated nor "
                "grouped"
            )

    if plan.limit is not None and not 1 <= plan.limit <= MAX_LIMIT:
        _fail(f"limit {plan.limit} is outside 1..{MAX_LIMIT}")

    if plan.output_structure == "both":
        if not plan.primary_entity:
            _fail("output_structure 'both' requires primary_entity")
        if plan.primary_entity.lower() not in {name.lower() for name in plan.tables}:
            _fail(
                f"primary_entity {plan.primary_entity!r} is not one of the plan tables"
            )

    if understanding is not None:
        _check_understanding(plan, understanding)
