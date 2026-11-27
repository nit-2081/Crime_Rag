"""Human-readable plan summaries.

Shared by conversation persistence (Phase 4) and result analysis (Phase 6) so
both describe a plan the same way.
"""

from __future__ import annotations

from app.schemas.query_models import QueryPlan


def describe_plan(plan: QueryPlan) -> str:
    parts = [f"Planned {plan.intent} over {', '.join(plan.tables)}"]
    if plan.filters:
        described = ", ".join(
            f"{item.table}.{item.column} {item.operator} {item.value or item.values}"
            for item in plan.filters
        )
        parts.append(f"filtered by {described}")
    if plan.group_by:
        parts.append(
            "grouped by "
            + ", ".join(f"{item.table}.{item.column}" for item in plan.group_by)
        )
    if plan.limit is not None:
        parts.append(f"limited to {plan.limit} rows")
    return ". ".join(parts) + "."
