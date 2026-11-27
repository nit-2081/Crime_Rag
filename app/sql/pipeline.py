"""SQL pipeline (Phase 5).

One call, end to end:

    build (deterministic) -> validate (deterministic) -> execute (read-only)

The builder cannot be prompted into a different query: it renders exactly the
validated plan. The validator is the safety gate before execution. Failures
raise; nothing is substituted.
"""

from __future__ import annotations

import time

from app.database.sql_executor import execute_statements
from app.database.sql_validator import validate_statements
from app.knowledge.schema_catalog import SchemaCatalog, get_catalog
from app.schemas.query_models import QueryPlan
from app.schemas.sql_models import QueryResult
from app.sql.builder import build_sql


def execute_plan(
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
) -> QueryResult:
    started = time.perf_counter()
    catalog = catalog or get_catalog()

    statements = build_sql(plan, catalog)
    validate_statements(statements, plan, catalog)
    result = execute_statements(statements)

    result.elapsed_ms = int((time.perf_counter() - started) * 1000)
    return result
