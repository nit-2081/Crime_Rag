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

from app.database.sql_executor import execute_statements
from app.database.sql_validator import validate_statements
from app.agents.sql_generator import generate_sql
from app.knowledge.schema_catalog import SchemaCatalog, get_catalog
from app.schemas.query_models import QueryPlan
from app.schemas.sql_models import QueryResult


def execute_plan(
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
) -> QueryResult:
    started = time.perf_counter()
    catalog = catalog or get_catalog()

    statements = generate_sql(plan, catalog)
    validate_statements(statements, plan, catalog)
    result = execute_statements(statements)

    result.elapsed_ms = int((time.perf_counter() - started) * 1000)
    return result
