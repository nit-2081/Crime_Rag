"""LLM SQL generation from a validated logical query plan.

The model writes T-SQL, but it never supplies parameter values. Each planned
filter value is assigned a backend-owned ``__P<n>__`` token; the backend checks
that every token is used and replaces it with a pyodbc ``?`` binding. The normal
SQL safety validator still runs before execution. There is no builder fallback.
"""

from __future__ import annotations

import json
import re

import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp

from app.config.settings import Settings, get_settings
from app.database.sql_validator import validate_statements
from app.knowledge.schema_catalog import CatalogTable, SchemaCatalog, get_catalog
from app.llm.provider_manager import get_manager
from app.prompts.sql_prompt import build_messages
from app.schemas.query_models import QueryPlan
from app.schemas.sql_models import SQLGenerationError, SQLStatement, SQLValidationError

_INTEGER_TYPES = {"bigint", "int", "smallint", "tinyint", "bit"}
_FLOAT_TYPES = {"decimal", "numeric", "money", "smallmoney", "float", "real"}

_TOKEN_RE = re.compile(r"__P(\d+)__")
_ANY_TOKEN_RE = re.compile(r"__[A-Z]+\d+__", re.IGNORECASE)


class SQLDraft(BaseModel):
    """Structured SQL strings returned by the SQL-generation agent."""

    statements: list[str] = Field(min_length=1)


def _allowed_tables(plan: QueryPlan, catalog: SchemaCatalog) -> dict[str, CatalogTable]:
    tables: dict[str, CatalogTable] = {}
    for name in plan.tables:
        table = catalog.get_table(name)
        if table is None:
            raise SQLGenerationError(f"plan table {name!r} is not in the catalog")
        tables[table.name.lower()] = table
    for item in plan.filters:
        if item.lookup_table:
            table = catalog.get_table(item.lookup_table)
            if table is None:
                raise SQLGenerationError(
                    f"lookup table {item.lookup_table!r} is not in the catalog"
                )
            tables[table.name.lower()] = table
    return tables


def _filter_bindings(
    plan: QueryPlan, tables: dict[str, CatalogTable]
) -> tuple[dict[str, object], list[dict[str, object]]]:
    values: dict[str, object] = {}
    descriptions: list[dict[str, object]] = []
    for index, item in enumerate(plan.filters):
        if item.operator in {"is_null", "is_not_null"}:
            raw_values: list[str] = []
        elif item.operator == "between":
            raw_values = [item.value or "", item.value_to or ""]
        elif item.operator in {"in", "not_in"}:
            raw_values = item.values
        elif item.operator == "contains":
            raw_values = [f"%{item.value or ''}%"]
        elif item.operator == "starts_with":
            raw_values = [f"{item.value or ''}%"]
        else:
            raw_values = [item.value or ""]

        if item.lookup_table:
            table = tables.get(item.lookup_table.lower())
            column = table.get_column(item.lookup_label_column or "") if table else None
        else:
            table = tables.get(item.table.lower())
            column = table.get_column(item.column) if table else None
        if column is None:
            raise SQLGenerationError(
                f"cannot bind filter on {item.table}.{item.column}: column not found"
            )
        coerced = [_coerce_parameter(value, column.data_type) for value in raw_values]
        tokens: list[str] = []
        for value in coerced:
            token = f"__P{len(values)}__"
            values[token] = value
            tokens.append(token)
        descriptions.append(
            {
                "filter_index": index,
                "table": item.table,
                "column": item.column,
                "operator": item.operator,
                "lookup_table": item.lookup_table,
                "lookup_label_column": item.lookup_label_column,
                "tokens_in_order": tokens,
            }
        )
    return values, descriptions


def _coerce_parameter(value: str, data_type: str) -> object:
    """Bind filter data according to catalog type; never interpolate values."""
    base = data_type.split("(")[0].strip().lower()
    if base in _INTEGER_TYPES:
        try:
            return int(value)
        except (TypeError, ValueError):
            raise SQLGenerationError(
                f"filter value {value!r} is not a valid {data_type} value"
            ) from None
    if base in _FLOAT_TYPES:
        try:
            return float(value)
        except (TypeError, ValueError):
            raise SQLGenerationError(
                f"filter value {value!r} is not a valid {data_type} value"
            ) from None
    return str(value)


def _expected_labels(plan: QueryPlan, catalog: SchemaCatalog) -> list[str]:
    if plan.output_structure == "both" and plan.aggregation is None:
        core_tables = []
        seen: set[str] = set()
        for name in plan.tables:
            table = catalog.get_table(name)
            if table and table.is_core and table.name.lower() not in seen:
                core_tables.append(table)
                seen.add(table.name.lower())
        if len(core_tables) == 2:
            return [table.name for table in core_tables]
    return ["result"]


def _context(
    plan: QueryPlan,
    catalog: SchemaCatalog,
    settings: Settings,
    expected_labels: list[str],
    binding_descriptions: list[dict[str, object]],
) -> str:
    tables = _allowed_tables(plan, catalog)
    table_blocks = []
    for table in tables.values():
        columns = [
            {
                "name": column.name,
                "type": column.data_type,
                "primary_key": column.is_primary_key,
                "description": column.description,
            }
            for column in table.columns.values()
        ]
        table_blocks.append(
            {
                "name": table.name,
                "description": table.description,
                "indexes": table.indexes,
                "columns": columns,
            }
        )

    row_cap = plan.limit or settings.sql_max_rows
    top = row_cap if plan.limit is not None else row_cap + 1
    plan_payload = plan.model_dump(mode="json", exclude={"notes"})
    return "\n".join(
        [
            "QUESTION\n" + plan.resolved_query,
            "VALIDATED PLAN\n" + json.dumps(plan_payload, ensure_ascii=False),
            "ALLOWED TABLES AND COLUMNS\n"
            + json.dumps(table_blocks, ensure_ascii=False),
            "JOIN PAIRS\n"
            + json.dumps(
                [join.model_dump(mode="json") for join in plan.joins],
                ensure_ascii=False,
            ),
            "FILTER PLACEHOLDERS\n"
            + json.dumps(binding_descriptions, ensure_ascii=False),
            f"REQUIRED RESULT LABELS\n{json.dumps(expected_labels)}",
            f"REQUIRED TOP\n{top}",
            "Return one SELECT string per required result label, in that order. "
            "Use every listed token in each statement where its filter applies.",
        ]
    )


def _apply_top_cap(sql: str, expected_top: int) -> str:
    """Enforce the configured/user TOP limit on LLM SQL before safety checks."""
    try:
        statements = [tree for tree in sqlglot.parse(sql, dialect="tsql") if tree is not None]
    except sqlglot.errors.ParseError as exc:
        raise SQLGenerationError(f"generated SQL does not parse: {exc}") from exc
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union)):
        raise SQLGenerationError("SQL generation must return exactly one SELECT per statement")
    tree = statements[0]
    # Row limiting is a backend policy, not a model decision. Replace a missing
    # or incorrect TOP with the exact validated limit before SQL safety checks.
    tree.set("limit", exp.Limit(expression=exp.Literal.number(expected_top)))
    return tree.sql(dialect="tsql")


def _check_parameterized_predicates(sql: str) -> None:
    """Reject literal values in predicates; user data must use bound tokens."""
    try:
        tree = sqlglot.parse_one(sql, dialect="tsql")
    except sqlglot.errors.ParseError as exc:
        raise SQLGenerationError(f"generated SQL does not parse: {exc}") from exc
    predicate_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.In, exp.Between)
    for node in tree.walk():
        if not isinstance(node, predicate_types):
            continue
        for child in node.walk():
            if not isinstance(child, exp.Literal):
                continue
            # Numeric lengths inside CAST/CONVERT type declarations are SQL
            # syntax, not user filter values.
            if isinstance(child.parent, exp.DataTypeParam):
                continue
            raise SQLGenerationError(
                "generated SQL contains a literal predicate value; use the supplied parameter tokens"
            )


def _check_filter_tokens(
    sql: str, binding_descriptions: list[dict[str, object]]
) -> None:
    """Require every planned filter and its tokens in the matching predicate."""
    try:
        tree = sqlglot.parse_one(sql, dialect="tsql")
    except sqlglot.errors.ParseError as exc:
        raise SQLGenerationError(f"generated SQL does not parse: {exc}") from exc

    predicates = (
        exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like,
        exp.In, exp.Between, exp.Is,
    )
    for binding in binding_descriptions:
        lookup_table = binding.get("lookup_table")
        lookup_column = binding.get("lookup_label_column")
        table = str(lookup_table or binding["table"]).lower()
        column = str(lookup_column if lookup_table else binding["column"]).lower()
        expected_tokens = set(binding["tokens_in_order"])
        found = False
        for predicate in tree.walk():
            if not isinstance(predicate, predicates):
                continue
            columns = {
                ((item.table or "").lower(), (item.name or "").lower())
                for item in predicate.find_all(exp.Column)
            }
            tokens = {
                f"__P{match.group(1)}__"
                for match in _TOKEN_RE.finditer(predicate.sql(dialect="tsql"))
            }
            if (table, column) in columns and expected_tokens <= tokens:
                found = True
                break
        if not found:
            raise SQLGenerationError(
                f"generated SQL omitted or misbound filter "
                f"{binding['table']}.{binding['column']}"
            )


def _check_aggregation_grain(sql: str, plan: QueryPlan) -> None:
    if plan.aggregation is None or plan.aggregation.function != "count":
        return
    if plan.result_granularity == "unique_person":
        try:
            tree = sqlglot.parse_one(sql, dialect="tsql")
        except sqlglot.errors.ParseError as exc:
            raise SQLGenerationError(f"generated SQL does not parse: {exc}") from exc
        aliases = {}
        for table_node in tree.find_all(exp.Table):
            table = table_node.name.lower()
            if table_node.alias:
                aliases[table_node.alias.lower()] = table
            aliases[table] = table
        expected_tables = {
            item.table.lower()
            for item in plan.distinct_on
            if item.column.lower() == "pid"
        }
        has_distinct_pid = any(
            isinstance(count.this, exp.Distinct)
            and any(
                column.name.lower() == "pid"
                and aliases.get((column.table or "").lower()) in expected_tables
                for column in count.this.find_all(exp.Column)
            )
            for count in tree.find_all(exp.Count)
        )
        if not has_distinct_pid:
            raise SQLGenerationError(
                "unique-person counts must use COUNT(DISTINCT <planned PID>)"
            )
    elif plan.result_granularity in {"fir", "person_fir"}:
        expected = {
            (column.table.lower(), column.column.lower())
            for column in plan.distinct_on
        }
        if not {("tblcadb_pci", "pid"), ("tblcadb_pci", "sno")} <= expected:
            raise SQLGenerationError("FIR count plan is missing its composite key")
        try:
            tree = sqlglot.parse_one(sql, dialect="tsql")
        except sqlglot.errors.ParseError as exc:
            raise SQLGenerationError(f"generated SQL does not parse: {exc}") from exc
        aliases = {}
        for table_node in tree.find_all(exp.Table):
            table = table_node.name.lower()
            if table_node.alias:
                aliases[table_node.alias.lower()] = table
            aliases[table] = table
        has_case_key_distinct = False
        for select in tree.find_all(exp.Select):
            if not select.args.get("distinct"):
                continue
            projected = {
                (aliases.get((column.table or "").lower(), (column.table or "").lower()), column.name.lower())
                for expression in select.expressions
                for column in expression.find_all(exp.Column)
            }
            if {("tblcadb_pci", "pid"), ("tblcadb_pci", "sno")} <= projected:
                has_case_key_distinct = True
                break
        if not has_case_key_distinct:
            raise SQLGenerationError(
                "FIR counts must count rows from a DISTINCT (PID, SNo) subquery"
            )


def _bind_tokens(sql: str, token_values: dict[str, object]) -> tuple[str, list[object]]:
    found = [f"__P{match.group(1)}__" for match in _TOKEN_RE.finditer(sql)]
    found_set = set(found)
    unknown = sorted({token for token in found if token not in token_values})
    missing = sorted(set(token_values) - found_set)
    malformed = sorted(set(_ANY_TOKEN_RE.findall(_TOKEN_RE.sub("", sql))))
    if unknown or missing or malformed:
        problems = []
        if missing:
            problems.append("missing supplied token(s): " + ", ".join(missing))
        if unknown:
            problems.append("unexpected token(s): " + ", ".join(unknown))
        if malformed:
            problems.append("malformed token-like text: " + ", ".join(malformed))
        raise SQLGenerationError(
            "generated SQL parameter-token mismatch; "
            + "; ".join(problems)
            + ". Use each supplied token only for its matching filter."
        )

    params: list[object] = []

    def replace(match: re.Match[str]) -> str:
        token = f"__P{match.group(1)}__"
        params.append(token_values[token])
        return "?"

    return _TOKEN_RE.sub(replace, sql), params


def generate_sql(
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
    settings: Settings | None = None,
) -> list[SQLStatement]:
    """Generate SQL with the LLM, bind values, validate, and return statements.

    There is one bounded SQL repair attempt after validation failure. This
    function never executes SQL and never falls back to the deterministic renderer.
    """
    catalog = catalog or get_catalog()
    settings = settings or get_settings()
    tables = _allowed_tables(plan, catalog)
    token_values, binding_descriptions = _filter_bindings(plan, tables)
    expected_labels = _expected_labels(plan, catalog)
    context = _context(
        plan,
        catalog,
        settings,
        expected_labels,
        binding_descriptions,
    )
    row_cap = plan.limit or settings.sql_max_rows
    expected_top = row_cap if plan.limit is not None else row_cap + 1
    messages = build_messages(context)
    manager = get_manager()
    for attempt in range(2):
        draft = manager.complete_structured(
            messages,
            SQLDraft,
            agent="sql_generator",
            temperature=0.0,
            max_tokens=3000,
        )
        try:
            if len(draft.statements) != len(expected_labels):
                raise SQLGenerationError(
                    f"SQL model returned {len(draft.statements)} statements; "
                    f"expected {len(expected_labels)}"
                )

            statements: list[SQLStatement] = []
            for label, raw_sql in zip(expected_labels, draft.statements):
                if not isinstance(raw_sql, str) or not raw_sql.strip():
                    raise SQLGenerationError("SQL model returned an empty statement")
                raw_sql = _apply_top_cap(raw_sql, expected_top)
                _check_parameterized_predicates(raw_sql)
                _check_filter_tokens(raw_sql, binding_descriptions)
                _check_aggregation_grain(raw_sql, plan)
                sql, params = _bind_tokens(raw_sql, token_values)
                statements.append(
                    SQLStatement(
                        label=label,
                        sql=sql,
                        params=params,
                        row_cap=row_cap,
                        explicit_limit=plan.limit is not None,
                    )
                )
            # Validate here to give the SQL agent one correction opportunity.
            # execute_plan validates again immediately before execution.
            validate_statements(statements, plan, catalog, settings.sql_hard_max_rows)
            return statements
        except (SQLGenerationError, SQLValidationError) as exc:
            if attempt:
                raise
            token_repair = ""
            if "token" in str(exc).lower():
                allowed_tokens = sorted(token_values)
                token_repair = (
                    " Parameter-token correction: use exactly these token names "
                    f"{allowed_tokens}; use each only in its matching filter "
                    "predicate, do not invent or renumber tokens, and do not "
                    "quote token names."
                )
            messages = messages + [
                {"role": "assistant", "content": draft.model_dump_json()},
                {
                    "role": "user",
                    "content": (
                        "The generated SQL was rejected: " + str(exc) + ". "
                        "Return corrected T-SQL using the same supplied parameter "
                        "tokens and exact validated joins. Do not change the plan."
                        + token_repair
                    ),
                },
            ]
    raise SQLGenerationError("SQL generation failed")
