"""SQL pipeline (Phase 5).

One call, end to end:

    generate with LLM -> validate deterministically -> execute read-only

The SQL agent receives a validated logical plan and produces parameterized
T-SQL. The backend binds values from that plan, then the deterministic validator
is a mandatory safety gate before execution. Invalid output fails; there is no
deterministic-builder fallback.
"""

from __future__ import annotations

import time

from app.agents.sql_generator import generate_sql
from app.database.sql_executor import execute_statements
from app.database.sql_validator import validate_sql, validate_statements
from app.knowledge.place_resolver import resolve_place
from app.knowledge.schema_catalog import SchemaCatalog, get_catalog
from app.schemas.query_models import JoinPair, PlanColumn, PlanJoin, QueryPlan
from app.schemas.sql_models import QueryResult, SQLStatement
from app.sql.builder import build_sql


def _result_is_empty(result: QueryResult) -> bool:
    if not result.result_sets or all(
        result_set.row_count == 0 for result_set in result.result_sets
    ):
        return True
    for result_set in result.result_sets:
        if result_set.row_count != 1 or len(result_set.rows) != 1:
            return False
        values = list(result_set.rows[0].values())
        if len(values) != 1 or values[0] != 0:
            return False
    return True


def _diagnose_empty_result(
    plan: QueryPlan, catalog: SchemaCatalog
) -> list[str]:
    """Run capped, read-only checks without changing the user's final query."""
    person = catalog.get_table("tblCADB_Personal")
    if plan.person_role == "accused" and person and person.get_column("PID"):
        probe_key = PlanColumn(table=person.name, column="PID")
    else:
        probe_key = None
        for name in plan.tables:
            table = catalog.get_table(name)
            if table and table.primary_key_columns:
                probe_key = PlanColumn(
                    table=table.name, column=table.primary_key_columns[0]
                )
                break
    if probe_key is None:
        return [
            "The result was empty; no catalog primary key was available for a "
            "safe filter-isolation check."
        ]

    diagnostics: list[str] = []
    for index, item in enumerate(plan.filters[:8]):
        probe = plan.model_copy(
            update={
                "columns": [probe_key],
                "filters": [
                    filter_item
                    for filter_index, filter_item in enumerate(plan.filters)
                    if filter_index != index
                ],
                "group_by": [],
                "order_by": [],
                "limit": 1,
                "distinct_on": [],
                "aggregation": None,
                "output_structure": "combined",
                "primary_entity": None,
            }
        )
        try:
            statement = build_sql(probe, catalog)[0]
            validate_statements([statement], probe, catalog)
            probe_result = execute_statements([statement])
        except Exception:  # noqa: BLE001 - diagnostics must not mask the real result
            continue
        if probe_result.result_sets and probe_result.result_sets[0].rows:
            values = item.values or [
                value for value in (item.value, item.value_to) if value
            ]
            value_text = ", ".join(values)
            diagnostics.append(
                f"Rows appear when filter {item.table}.{item.column} "
                f"({value_text or item.operator}) is removed; check that filter "
                "and its master mapping."
            )

    for item in plan.filters:
        if item.table.lower() not in {"state", "district"}:
            continue
        for value in (item.value, *item.values):
            if resolve_place(value) is None:
                diagnostics.append(
                    f"Place value {value!r} has no unique State/District master "
                    "mapping; clarify its jurisdiction."
                )

    if not diagnostics:
        diagnostics.extend(_diagnose_join_coverage(plan, catalog))

    if not diagnostics:
        diagnostics.append(
            "Removing any one filter still returned no rows. The planned join "
            "pairs passed catalog validation; review multi-filter interaction "
            "and source-data coverage. No filters were relaxed in the answer."
        )
    return diagnostics


def _quote_identifier(identifier: str) -> str:
    return "[" + identifier.replace("]", "]]") + "]"


def _diagnose_join_coverage(
    plan: QueryPlan, catalog: SchemaCatalog
) -> list[str]:
    """Count unmatched source keys for catalog-validated joins, read-only."""
    diagnostics: list[str] = []
    for join in plan.joins[:8]:
        source = catalog.get_table(join.from_table)
        target = catalog.get_table(join.to_table)
        if source is None or target is None or not join.pairs:
            continue
        if any(
            column is not None and "multi-valued" in column.description.lower()
            for column in (
                source.get_column(pair.from_column) for pair in join.pairs
            )
        ):
            continue

        on = " AND ".join(
            f"[src].{_quote_identifier(pair.from_column)} = "
            f"[dst].{_quote_identifier(pair.to_column)}"
            for pair in join.pairs
        )
        target_key = (
            target.primary_key_columns[0]
            if target.primary_key_columns
            else join.pairs[0].to_column
        )
        sql = (
            "SELECT TOP (1) COUNT_BIG(*) AS [unmatched] "
            f"FROM [dbo].{_quote_identifier(source.name)} AS [src] "
            f"LEFT JOIN [dbo].{_quote_identifier(target.name)} AS [dst] ON {on} "
            f"WHERE [dst].{_quote_identifier(target_key)} IS NULL"
        )
        diagnostic_plan = QueryPlan(
            original_question="read-only join coverage diagnostic",
            resolved_query="read-only join coverage diagnostic",
            intent="count",
            tables=[source.name, target.name],
            joins=[
                PlanJoin(
                    from_table=source.name,
                    to_table=target.name,
                    pairs=[
                        JoinPair(
                            from_column=pair.from_column,
                            to_column=pair.to_column,
                        )
                        for pair in join.pairs
                    ],
                    join_type="left",
                )
            ],
        )
        statement = SQLStatement(
            label="diagnostic",
            sql=sql,
            row_cap=1,
            explicit_limit=True,
        )
        try:
            validate_sql(statement, diagnostic_plan, catalog)
            result = execute_statements([statement])
        except Exception:  # noqa: BLE001 - diagnostics must not mask the real result
            continue
        if not result.result_sets or not result.result_sets[0].rows:
            continue
        unmatched = next(iter(result.result_sets[0].rows[0].values()), 0)
        if int(unmatched or 0) > 0:
            diagnostics.append(
                f"{int(unmatched)} source rows in {source.name} have no matching "
                f"{target.name} row on the planned relationship."
            )
    return diagnostics


def execute_plan(
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
) -> QueryResult:
    started = time.perf_counter()
    catalog = catalog or get_catalog()

    statements = generate_sql(plan, catalog)
    validate_statements(statements, plan, catalog)
    result = execute_statements(statements)
    if _result_is_empty(result):
        result.diagnostics = _diagnose_empty_result(plan, catalog)

    result.elapsed_ms = int((time.perf_counter() - started) * 1000)
    return result
