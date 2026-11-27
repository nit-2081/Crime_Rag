"""Deterministic SQL validation (Phase 5).

Runs before execution and is the safety gate, since the application currently
uses the same database login for reads. It parses the statement with sqlglot's
T-SQL dialect rather than trusting a string prefix, then enforces:

* exactly one statement, and it must be ``SELECT`` (including ``WITH ... SELECT``);
* no data-changing or schema-changing construct, and no ``SELECT ... INTO``;
* no system catalogs, cross-database references or ``xp_``/``sp_`` calls;
* every table is one the plan (or its lookup joins) introduced;
* every column exists on an allowed table or is a generated alias;
* a ``TOP`` row cap no larger than the configured hard maximum.

A violation raises ``SQLValidationError``. Nothing is rewritten or dropped.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

from app.config.settings import get_settings
from app.knowledge.schema_catalog import SchemaCatalog, get_catalog
from app.schemas.query_models import QueryPlan
from app.schemas.sql_models import SQLStatement, SQLValidationError

_ALLOWED_SCHEMAS = {"dbo"}
_SYSTEM_SCHEMAS = {"sys", "information_schema"}
_FORBIDDEN_PREFIXES = ("xp_", "sp_")


def _fail(message: str) -> None:
    raise SQLValidationError(message)


def _allowed_tables(plan: QueryPlan) -> set[str]:
    allowed = {name.lower() for name in plan.tables}
    for item in plan.filters:
        if item.lookup_table:
            allowed.add(item.lookup_table.lower())
    return allowed


def _check_root(tree: exp.Expression) -> None:
    if not isinstance(tree, (exp.Select, exp.Union)):
        _fail(
            "only SELECT statements are allowed; parsed "
            f"{type(tree).__name__}"
        )
    if any(isinstance(node, exp.Into) for node in tree.walk()):
        _fail("SELECT ... INTO is not allowed")
    if any(isinstance(node, exp.Command) for node in tree.walk()):
        _fail("command statements are not allowed")


def _check_tables(
    tree: exp.Expression,
    allowed: set[str],
    cte_names: set[str],
) -> set[str]:
    seen: set[str] = set()
    for node in tree.walk():
        if not isinstance(node, exp.Table):
            continue
        name = (node.name or "").lower()
        schema = (node.db or "").lower()
        catalog = (node.catalog or "").lower()

        if name in cte_names:
            continue
        if catalog:
            _fail(f"cross-database reference {catalog}.{schema}.{name} is not allowed")
        if schema in _SYSTEM_SCHEMAS or name in _SYSTEM_SCHEMAS:
            _fail(f"system catalog {schema}.{name} is not allowed")
        if schema and schema not in _ALLOWED_SCHEMAS:
            _fail(f"schema {schema!r} is not allowed")
        if name.startswith(_FORBIDDEN_PREFIXES):
            _fail(f"procedure-like name {name!r} is not allowed")
        if name not in allowed:
            _fail(f"table {name!r} is not part of the plan")
        seen.add(name)
    return seen


def _check_columns(
    tree: exp.Expression,
    catalog: SchemaCatalog,
    allowed: set[str],
    cte_names: set[str],
) -> None:
    aliases = {
        alias.alias.lower()
        for alias in tree.find_all(exp.Alias)
        if alias.alias
    }
    for node in tree.walk():
        if not isinstance(node, exp.Column):
            continue
        name = (node.name or "").lower()
        qualifier = (node.table or "").lower()

        if qualifier:
            if qualifier in cte_names:
                continue
            if qualifier not in allowed:
                _fail(
                    f"column {node.sql(dialect='tsql')} references unknown "
                    f"table {qualifier!r}"
                )
            table = catalog.get_table(qualifier)
            if table is None:
                _fail(f"table {qualifier!r} is not in the catalog")
            if table.get_column(name) is None:
                _fail(f"column {name!r} does not exist on {table.name}")
            continue

        if name in aliases or name == "_rn":
            continue
        if any(
            (catalog.get_table(table_name) is not None)
            and (catalog.get_table(table_name).get_column(name) is not None)
            for table_name in allowed
        ):
            continue
        _fail(f"unknown unqualified column {name!r}")


def _check_row_cap(tree: exp.Expression, max_rows: int) -> None:
    limit = tree.args.get("limit")
    if limit is None:
        _fail("statement has no TOP row cap")
    try:
        value = int(limit.expression.this)
    except (AttributeError, TypeError, ValueError):
        _fail("statement row cap is not an integer literal")
    if value > max_rows:
        _fail(f"row cap {value} exceeds the maximum of {max_rows}")


def validate_sql(
    statement: SQLStatement,
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
    max_rows: int | None = None,
) -> None:
    catalog = catalog or get_catalog()
    max_rows = max_rows or get_settings().sql_hard_max_rows
    allowed = _allowed_tables(plan)

    try:
        parsed = sqlglot.parse(statement.sql, dialect="tsql")
    except sqlglot.errors.ParseError as exc:
        _fail(f"SQL does not parse as T-SQL: {exc}")

    parsed = [tree for tree in parsed if tree is not None]
    if len(parsed) != 1:
        _fail(f"expected exactly one statement, parsed {len(parsed)}")

    tree = parsed[0]
    _check_root(tree)
    cte_names = {
        cte.alias.lower() for cte in tree.find_all(exp.CTE) if cte.alias
    }
    _check_tables(tree, allowed, cte_names)
    _check_columns(tree, catalog, allowed, cte_names)
    _check_row_cap(tree, max_rows)


def validate_statements(
    statements: list[SQLStatement],
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
    max_rows: int | None = None,
) -> None:
    if not statements:
        _fail("the builder produced no statements")
    for statement in statements:
        validate_sql(statement, plan, catalog=catalog, max_rows=max_rows)
