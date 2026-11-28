"""Deterministic reference SQL renderer (Phase 5).

Renders a validated ``QueryPlan`` into parameterised T-SQL. No model is
involved: the plan already fixes tables, joins, filters, grouping and ordering,
so rendering is mechanical. This renderer remains for focused verification and
comparison; the runtime SQL pipeline now uses ``app.agents.sql_generator``.
Every user value here becomes a bound ``?`` parameter; every identifier is
checked against the schema catalog before it is written.

``output_structure="both"`` produces two single-statement queries, one per core
entity, because T-SQL cannot return two result sets from one statement and the
validator only accepts one statement at a time.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config.settings import Settings, get_settings
from app.knowledge.schema_catalog import (
    CatalogColumn,
    CatalogTable,
    SchemaCatalog,
    get_catalog,
)
from app.schemas.query_models import (
    PlanColumn,
    PlanFilter,
    PlanJoin,
    QueryPlan,
)
from app.schemas.sql_models import SQLGenerationError, SQLStatement

_INT_TYPES = {
    "bigint",
    "int",
    "smallint",
    "tinyint",
    "bit",
}
_FLOAT_TYPES = {
    "decimal",
    "numeric",
    "money",
    "smallmoney",
    "float",
    "real",
}
_TEXT_TYPES = {
    "char",
    "varchar",
    "nchar",
    "nvarchar",
    "text",
    "ntext",
}
_AGG_SQL = {
    "count": "COUNT",
    "sum": "SUM",
    "avg": "AVG",
    "min": "MIN",
    "max": "MAX",
}


@dataclass
class _QuerySpec:
    label: str
    columns: list[PlanColumn]
    distinct_on: list[PlanColumn]


def _q(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _table(name: str) -> str:
    return f"[dbo].{_q(name)}"


def _col(table: str, column: str) -> str:
    return f"{_q(table)}.{_q(column)}"


def _base_type(data_type: str) -> str:
    return data_type.split("(")[0].strip().lower()


def _coerce(value: str, column: CatalogColumn, context: str) -> object:
    """Bind a user value as the column's type, or fail loudly."""
    base = _base_type(column.data_type)
    if base in _INT_TYPES:
        try:
            return int(value)
        except (TypeError, ValueError):
            raise SQLGenerationError(
                f"{context}: {value!r} is not a valid {column.data_type} value"
            ) from None
    if base in _FLOAT_TYPES:
        try:
            return float(value)
        except (TypeError, ValueError):
            raise SQLGenerationError(
                f"{context}: {value!r} is not a valid {column.data_type} value"
            ) from None
    return str(value)


def _resolve(
    column: PlanColumn, plan_tables: dict[str, CatalogTable]
) -> tuple[CatalogTable, CatalogColumn]:
    table = plan_tables.get(column.table.lower())
    if table is None:
        raise SQLGenerationError(
            f"table {column.table!r} is not part of the plan"
        )
    found = table.get_column(column.column)
    if found is None:
        raise SQLGenerationError(
            f"column {column.column!r} does not exist on {table.name}"
        )
    return table, found


def _unique_alias(base: str, used: set[str]) -> str:
    alias = base
    counter = 2
    while alias.lower() in used:
        alias = f"{base}_{counter}"
        counter += 1
    used.add(alias.lower())
    return alias


def _column_alias(column: CatalogColumn, table: str, used: set[str]) -> str:
    if column.name.lower() not in used:
        return _unique_alias(column.name, used)
    return _unique_alias(f"{table}_{column.name}", used)


# ---- joins ----------------------------------------------------------------


def _join_sql(
    join: PlanJoin,
    plan_tables: dict[str, CatalogTable],
    connected_table: str,
    new_table: str,
) -> str:
    if join.from_table.lower() == connected_table.lower():
        pairs = [(pair.from_column, pair.to_column) for pair in join.pairs]
    else:
        pairs = [(pair.to_column, pair.from_column) for pair in join.pairs]
    conditions = []
    for left, right in pairs:
        left_column = plan_tables[connected_table.lower()].get_column(left)
        right_column = plan_tables[new_table.lower()].get_column(right)
        if left_column is None or right_column is None:
            raise SQLGenerationError("join references an unknown column")

        # Some NVARCHAR columns contain '$'-separated codes (e.g. "30$54").
        # Split the values and compare text-to-text; never ask SQL Server to
        # convert the entire multi-value field to the lookup's numeric type.
        if "multi-valued" in left_column.description.lower():
            conditions.append(
                "EXISTS (SELECT 1 FROM STRING_SPLIT("
                f"{_col(connected_table, left)}, '$') AS [split_code] "
                "WHERE [split_code].[value] = "
                f"CONVERT(nvarchar(100), {_col(new_table, right)}))"
            )
        elif "multi-valued" in right_column.description.lower():
            conditions.append(
                "EXISTS (SELECT 1 FROM STRING_SPLIT("
                f"{_col(new_table, right)}, '$') AS [split_code] "
                "WHERE [split_code].[value] = "
                f"CONVERT(nvarchar(100), {_col(connected_table, left)}))"
            )
        else:
            conditions.append(
                f"{_col(connected_table, left)} = {_col(new_table, right)}"
            )
    if not conditions:
        raise SQLGenerationError(
            f"join {join.from_table} -> {join.to_table} has no column pairs"
        )
    keyword = "LEFT JOIN" if join.join_type == "left" else "JOIN"
    return f"{keyword} {_table(new_table)} ON " + " AND ".join(conditions)


def _ordered_joins(
    plan: QueryPlan, plan_tables: dict[str, CatalogTable]
) -> tuple[list[str], set[str]]:
    base = plan_tables[plan.tables[0].lower()]
    connected = {base.name.lower()}
    remaining = {name.lower() for name in plan.tables} - connected
    pending = list(plan.joins)
    clauses: list[str] = []

    def actual(name: str) -> str:
        table = plan_tables.get(name.lower())
        return table.name if table is not None else name

    while remaining:
        progress = False
        for join in list(pending):
            left = actual(join.from_table)
            right = actual(join.to_table)
            if left.lower() in connected and right.lower() in remaining:
                clauses.append(_join_sql(join, plan_tables, left, right))
                connected.add(right.lower())
                remaining.discard(right.lower())
                pending.remove(join)
                progress = True
            elif right.lower() in connected and left.lower() in remaining:
                clauses.append(_join_sql(join, plan_tables, right, left))
                connected.add(left.lower())
                remaining.discard(left.lower())
                pending.remove(join)
                progress = True
        if not progress:
            raise SQLGenerationError(
                "plan joins do not connect all tables: "
                + ", ".join(sorted(remaining))
            )

    # Leftover edges are cycles; both endpoints are already connected.
    for join in pending:
        clauses.append(
            _join_sql(join, plan_tables, actual(join.from_table), actual(join.to_table))
        )
    return clauses, connected


def _lookup_joins(
    plan: QueryPlan,
    all_tables: dict[str, CatalogTable],
    joined: set[str],
) -> list[str]:
    clauses: list[str] = []
    for item in plan.filters:
        if not item.lookup_table:
            continue
        lookup = all_tables.get(item.lookup_table.lower())
        if lookup is None:
            raise SQLGenerationError(
                f"lookup table {item.lookup_table!r} is not in the catalog"
            )
        if lookup.name.lower() in joined:
            continue
        source = all_tables.get(item.table.lower())
        if source is None:
            raise SQLGenerationError(
                f"filter table {item.table!r} is not part of the plan"
            )
        clauses.append(
            f"JOIN {_table(lookup.name)} ON "
            f"{_col(source.name, item.column)} = "
            f"{_col(lookup.name, item.lookup_code_column or '')}"
        )
        joined.add(lookup.name.lower())
    return clauses


# ---- filters --------------------------------------------------------------


def _filter_clause(
    item: PlanFilter, all_tables: dict[str, CatalogTable]
) -> tuple[str, list[object]]:
    if item.lookup_table:
        table = all_tables.get(item.lookup_table.lower())
        if table is None:
            raise SQLGenerationError(
                f"lookup table {item.lookup_table!r} is not in the catalog"
            )
        column_name = item.lookup_label_column or ""
        column = table.get_column(column_name)
    else:
        table = all_tables.get(item.table.lower())
        if table is None:
            raise SQLGenerationError(
                f"filter table {item.table!r} is not part of the plan"
            )
        column_name = item.column
        column = table.get_column(column_name)

    if column is None:
        raise SQLGenerationError(
            f"filter column {column_name!r} does not exist on {table.name}"
        )

    expression = _col(table.name, column.name)
    operator = item.operator
    context = f"filter {table.name}.{column.name}"

    if operator == "is_null":
        return f"{expression} IS NULL", []
    if operator == "is_not_null":
        return f"{expression} IS NOT NULL", []
    if operator == "between":
        return (
            f"{expression} BETWEEN ? AND ?",
            [
                _coerce(item.value or "", column, context),
                _coerce(item.value_to or "", column, context),
            ],
        )
    if operator in {"in", "not_in"}:
        keyword = "IN" if operator == "in" else "NOT IN"
        placeholders = ", ".join("?" for _ in item.values)
        return (
            f"{expression} {keyword} ({placeholders})",
            [_coerce(value, column, context) for value in item.values],
        )
    if operator == "contains":
        if _base_type(column.data_type) not in _TEXT_TYPES:
            raise SQLGenerationError(
                f"{context}: 'contains' needs a text column, not "
                f"{column.data_type}"
            )
        return f"{expression} LIKE ?", [f"%{item.value or ''}%"]
    if operator == "starts_with":
        if _base_type(column.data_type) not in _TEXT_TYPES:
            raise SQLGenerationError(
                f"{context}: 'starts_with' needs a text column, not "
                f"{column.data_type}"
            )
        return f"{expression} LIKE ?", [f"{item.value or ''}%"]

    value = _coerce(item.value or "", column, context)
    comparisons = {
        "equals": "=",
        "not_equals": "<>",
        "greater_than": ">",
        "greater_or_equal": ">=",
        "less_than": "<",
        "less_or_equal": "<=",
    }
    symbol = comparisons.get(operator)
    if symbol is None:
        raise SQLGenerationError(f"unsupported filter operator {operator!r}")
    return f"{expression} {symbol} ?", [value]


def _where(
    plan: QueryPlan, all_tables: dict[str, CatalogTable]
) -> tuple[str, list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    for item in plan.filters:
        clause, values = _filter_clause(item, all_tables)
        clauses.append(clause)
        params.extend(values)
    if not clauses:
        return "", []
    return " AND ".join(clauses), params


# ---- output specs ---------------------------------------------------------


def _core_tables(
    plan: QueryPlan, catalog: SchemaCatalog
) -> list[CatalogTable]:
    seen: set[str] = set()
    tables: list[CatalogTable] = []
    for name in plan.tables:
        table = catalog.get_table(name)
        if table is None or table.is_lookup or not table.is_core:
            continue
        if table.name.lower() in seen:
            continue
        seen.add(table.name.lower())
        tables.append(table)
    return tables


def _query_specs(plan: QueryPlan, catalog: SchemaCatalog) -> list[_QuerySpec]:
    if plan.output_structure != "both" or plan.aggregation is not None:
        return [
            _QuerySpec(
                label="result",
                columns=list(plan.columns),
                distinct_on=list(plan.distinct_on),
            )
        ]

    core = _core_tables(plan, catalog)
    if len(core) < 2:
        return [
            _QuerySpec(
                label="result",
                columns=list(plan.columns),
                distinct_on=list(plan.distinct_on),
            )
        ]
    if len(core) > 2:
        raise SQLGenerationError(
            "'both' output supports exactly two core entities; the plan has "
            + ", ".join(table.name for table in core)
        )

    primary = (plan.primary_entity or "").lower()
    if primary not in {table.name.lower() for table in core}:
        raise SQLGenerationError(
            f"primary_entity {plan.primary_entity!r} is not one of the plan's "
            "core tables"
        )

    shared: list[PlanColumn] = []
    for column in plan.columns:
        table = catalog.get_table(column.table)
        if table is not None and not table.is_core:
            shared.append(column)

    specs: list[_QuerySpec] = []
    for table in core:
        own = [
            column
            for column in plan.columns
            if column.table.lower() == table.name.lower()
        ]
        if not own:
            own = [
                PlanColumn(table=table.name, column=pk)
                for pk in table.primary_key_columns
            ]
        columns = own + shared
        distinct = [
            column
            for column in plan.distinct_on
            if column.table.lower() == table.name.lower()
        ]
        if not distinct:
            distinct = [
                PlanColumn(table=table.name, column=pk)
                for pk in table.primary_key_columns
            ]
        specs.append(
            _QuerySpec(label=table.name, columns=columns, distinct_on=distinct)
        )
    return specs


# ---- rendering ------------------------------------------------------------


def _render(
    plan: QueryPlan,
    spec: _QuerySpec,
    plan_tables: dict[str, CatalogTable],
    lookup_tables: dict[str, CatalogTable],
    settings: Settings,
) -> SQLStatement:
    all_tables = {**plan_tables, **lookup_tables}
    base = plan_tables[plan.tables[0].lower()]

    join_clauses, joined = _ordered_joins(plan, plan_tables)
    join_clauses.extend(_lookup_joins(plan, all_tables, joined))

    used_aliases: set[str] = set()
    key_to_alias: dict[tuple[str, str], str] = {}
    select_items: list[str] = []
    output_aliases: list[str] = []

    aggregation = plan.aggregation
    aggregate_expression: str | None = None
    aggregate_alias: str | None = None

    if aggregation is not None:
        function = _AGG_SQL.get(aggregation.function)
        if function is None:
            raise SQLGenerationError(
                f"unsupported aggregation {aggregation.function!r}"
            )
        if aggregation.column is None:
            if aggregation.function != "count":
                raise SQLGenerationError(
                    f"aggregation {aggregation.function!r} needs a column"
                )
            aggregate_expression = "COUNT(*)"
        else:
            table, column = _resolve(aggregation.column, plan_tables)
            expression = _col(table.name, column.name)
            if (
                aggregation.function == "count"
                and plan.result_granularity == "unique_person"
            ):
                if column.name.lower() != "pid":
                    raise SQLGenerationError(
                        "unique-person counts must aggregate the planned PID"
                    )
                aggregate_expression = f"COUNT(DISTINCT {expression})"
            else:
                aggregate_expression = f"{function}({expression})"
        aggregate_alias = _unique_alias(aggregation.function, used_aliases)

        grouped_keys: set[tuple[str, str]] = set()
        for column in plan.group_by:
            table, found = _resolve(column, plan_tables)
            key = (table.name.lower(), found.name.lower())
            grouped_keys.add(key)
            alias = _unique_alias(found.name, used_aliases)
            key_to_alias[key] = alias
            select_items.append(f"{_col(table.name, found.name)} AS {_q(alias)}")
            output_aliases.append(alias)

        select_items.append(f"{aggregate_expression} AS {_q(aggregate_alias)}")
        output_aliases.append(aggregate_alias)

        allowed_keys = set(grouped_keys)
        if aggregation.column is not None:
            allowed_keys.add(
                (
                    aggregation.column.table.lower(),
                    aggregation.column.column.lower(),
                )
            )
        for column in spec.columns:
            key = (column.table.lower(), column.column.lower())
            if key not in allowed_keys:
                raise SQLGenerationError(
                    f"column {column.table}.{column.column} is neither grouped "
                    "nor aggregated"
                )
    else:
        seen_output: set[tuple[str, str]] = set()
        for column in spec.columns:
            table, found = _resolve(column, plan_tables)
            key = (table.name.lower(), found.name.lower())
            if key in seen_output:
                continue
            seen_output.add(key)
            alias = _column_alias(found, table.name, used_aliases)
            key_to_alias[key] = alias
            select_items.append(f"{_col(table.name, found.name)} AS {_q(alias)}")
            output_aliases.append(alias)

    if not select_items:
        raise SQLGenerationError("the plan selects no output columns")

    where_sql, params = _where(plan, all_tables)

    group_sql = ""
    if aggregation is not None and plan.group_by:
        group_sql = " GROUP BY " + ", ".join(
            _col(table.name, found.name)
            for table, found in (
                _resolve(column, plan_tables) for column in plan.group_by
            )
        )

    # Order expressions. The aggregate column is ordered by the aggregate
    # itself, which is what "most often" means once a count is planned.
    order_expressions: list[tuple[str, str, tuple[str, str] | None]] = []
    for order in plan.order_by:
        key = (order.column.table.lower(), order.column.column.lower())
        direction = order.direction.upper()
        if (
            aggregation is not None
            and aggregation.column is not None
            and key
            == (
                aggregation.column.table.lower(),
                aggregation.column.column.lower(),
            )
        ):
            order_expressions.append(
                (aggregate_expression or "", direction, key)
            )
            continue
        table, found = _resolve(order.column, plan_tables)
        order_expressions.append(
            (_col(table.name, found.name), direction, key)
        )

    explicit_limit = plan.limit is not None
    cap = min(plan.limit or settings.sql_max_rows, settings.sql_hard_max_rows)
    top = cap if explicit_limit else min(cap + 1, settings.sql_hard_max_rows)

    partition_columns = [
        _col(table.name, found.name)
        for table, found in (
            _resolve(column, plan_tables) for column in spec.distinct_on
        )
    ]

    if partition_columns and aggregation is None:
        inner_items = list(select_items)
        for expression, _direction, key in order_expressions:
            if key is None or key in key_to_alias:
                continue
            table, found = _resolve(
                PlanColumn(table=key[0], column=key[1]), plan_tables
            )
            alias = _unique_alias(found.name, used_aliases)
            key_to_alias[key] = alias
            inner_items.append(f"{_col(table.name, found.name)} AS {_q(alias)}")

        if order_expressions:
            inner_order = ", ".join(
                f"{expression} {direction}"
                for expression, direction, _key in order_expressions
            )
        else:
            inner_order = ", ".join(f"{column} ASC" for column in partition_columns)

        inner_items.append(
            "ROW_NUMBER() OVER (PARTITION BY "
            + ", ".join(partition_columns)
            + " ORDER BY "
            + inner_order
            + ") AS [_rn]"
        )

        inner = (
            f"SELECT {', '.join(inner_items)} FROM {_table(base.name)}"
            + (" " + " ".join(join_clauses) if join_clauses else "")
            + (f" WHERE {where_sql}" if where_sql else "")
            + group_sql
        )
        outer_columns = ", ".join(_q(alias) for alias in output_aliases)
        outer_order = ""
        if order_expressions:
            outer_order = " ORDER BY " + ", ".join(
                f"{_q(key_to_alias[key])} {direction}"
                for _expression, direction, key in order_expressions
                if key is not None and key in key_to_alias
            )
        sql = (
            f"WITH [_ranked] AS ({inner}) "
            f"SELECT TOP ({top}) {outer_columns} FROM [_ranked] "
            f"WHERE [_rn] = 1{outer_order}"
        )
    else:
        order_sql = ""
        if order_expressions:
            order_sql = " ORDER BY " + ", ".join(
                f"{expression} {direction}"
                for expression, direction, _key in order_expressions
            )
        sql = (
            f"SELECT TOP ({top}) {', '.join(select_items)} "
            f"FROM {_table(base.name)}"
            + (" " + " ".join(join_clauses) if join_clauses else "")
            + (f" WHERE {where_sql}" if where_sql else "")
            + group_sql
            + order_sql
        )

    return SQLStatement(
        label=spec.label,
        sql=sql,
        params=params,
        row_cap=cap,
        explicit_limit=explicit_limit,
    )


def build_sql(
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
    settings: Settings | None = None,
) -> list[SQLStatement]:
    """Render a validated plan into one or two parameterised statements."""
    catalog = catalog or get_catalog()
    settings = settings or get_settings()

    if not plan.tables:
        raise SQLGenerationError("the plan selects no tables")

    plan_tables: dict[str, CatalogTable] = {}
    for name in plan.tables:
        table = catalog.get_table(name)
        if table is None:
            raise SQLGenerationError(f"table {name!r} is not in the catalog")
        plan_tables[name.lower()] = table

    lookup_tables: dict[str, CatalogTable] = {}
    for item in plan.filters:
        if not item.lookup_table:
            continue
        table = catalog.get_table(item.lookup_table)
        if table is None:
            raise SQLGenerationError(
                f"lookup table {item.lookup_table!r} is not in the catalog"
            )
        lookup_tables[table.name.lower()] = table

    return [
        _render(plan, spec, plan_tables, lookup_tables, settings)
        for spec in _query_specs(plan, catalog)
    ]
