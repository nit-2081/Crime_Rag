"""Verify Phase 4 context resolution and query planning end-to-end.

Each case runs a full turn through ``plan_turn`` (understand -> retrieve ->
plan -> validate) against a temporary SQLite store and asserts on the plan it
produces: intent, filters, grouping, aggregation, out-of-scope handling and
multi-turn filter inheritance. One case drives a known ``PlanValidationError``
through the planner directly to prove validation raises rather than substitutes.

There is no fallback anywhere: a provider or validation failure is reported as a
failure, exactly as it would be at runtime.

Usage:
    python scripts/verify_planning.py
"""

from __future__ import annotations

import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.context_classifier import understand  # noqa: E402
from app.agents.query_planner import plan  # noqa: E402
from app.knowledge.knowledge_retriever import retrieve  # noqa: E402
from app.memory.conversation_memory import SqliteConversationStore  # noqa: E402
from app.planning.pipeline import plan_turn  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    PlanValidationError,
    QueryPlan,
    UnderstandOutput,
)


def _store() -> SqliteConversationStore:
    path = Path(tempfile.gettempdir()) / f"verify_planning_{uuid.uuid4().hex}.db"
    return SqliteConversationStore(path)


def _tables(plan: QueryPlan) -> set[str]:
    return {name.lower() for name in plan.tables}


def _filter_columns(plan: QueryPlan) -> set[str]:
    return {f.column.lower() for f in plan.filters}


def _group_columns(plan: QueryPlan) -> set[str]:
    return {c.column.lower() for c in plan.group_by}


# ---- checks ---------------------------------------------------------------


def check_count_with_gender_filter() -> None:
    out = plan_turn("how many accused are female", store=_store())
    assert out.query_type != "out_of_scope", "gender count flagged out of scope"
    assert out.plan is not None, "no plan produced for gender count"
    assert out.plan.intent == "count", f"intent is {out.plan.intent}, expected count"
    assert out.plan.aggregation is not None, "count query has no aggregation"
    assert out.plan.aggregation.function == "count"
    # The gender value lives in the Gender lookup's label column, reached only
    # through the physical-description bridge table.
    assert "gender" in _tables(out.plan), f"Gender missing from {out.plan.tables}"
    assert any(
        f.column.lower() == "gendername" for f in out.plan.filters
    ), f"filter not bound to GenderName: {out.plan.filters}"


def check_two_entity_list() -> None:
    out = plan_turn("list the accused with their cases", store=_store())
    assert out.plan is not None, "no plan for two-entity list"
    assert out.plan.intent == "retrieve", f"intent is {out.plan.intent}"
    assert out.plan.aggregation is None, "a list query must not aggregate"
    assert out.plan.columns, "a list query must select columns"
    tables = _tables(out.plan)
    assert "tblcadb_personal" in tables, f"person table missing: {out.plan.tables}"
    assert "tblcadb_pci" in tables, f"PCI table missing: {out.plan.tables}"
    assert out.plan.joins, "two tables but no join computed"


def check_group_by_police_station() -> None:
    out = plan_turn(
        "how many cases are registered per police station", store=_store()
    )
    assert out.plan is not None, "no plan for per-station count"
    assert out.plan.intent == "aggregate", f"intent is {out.plan.intent}"
    assert out.plan.group_by, "per-station query has no group_by"
    assert out.plan.aggregation is not None, "grouped query has no aggregation"
    assert "ps" in _tables(out.plan), f"PS table missing: {out.plan.tables}"
    assert out.plan.joins, "two tables but no join computed"


def check_simple_list_no_filters() -> None:
    out = plan_turn("show me the accused", store=_store())
    assert out.plan is not None, "no plan for simple list"
    assert out.plan.intent == "retrieve", f"intent is {out.plan.intent}"
    assert not out.plan.filters, f"invented filters: {out.plan.filters}"
    assert out.plan.aggregation is None, "simple list must not aggregate"
    assert "tblcadb_personal" in _tables(out.plan)


def check_out_of_scope_greeting() -> None:
    out = plan_turn("hello there", store=_store())
    assert out.query_type == "out_of_scope", (
        f"greeting classified as {out.query_type}"
    )
    assert out.plan is None, "out-of-scope turn should not produce a plan"


def check_follow_up_no_inherited_filter() -> None:
    store = _store()
    first = plan_turn("how many accused are female", store=store, )
    assert first.plan is not None
    conversation = first.conversation_id
    second = plan_turn(
        "and how many are there in total",
        conversation_id=conversation,
        store=store,
    )
    assert second.plan is not None, "no plan for follow-up"
    # The follow-up drops gender entirely; no filter may be carried over.
    assert not any(
        f.column.lower() == "gendername" for f in second.plan.filters
    ), f"gender filter leaked into follow-up: {second.plan.filters}"


def check_plan_validation_raises() -> None:
    """A plan that references a wrong column must raise, never be silently fixed."""
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="how many accused are there",
        intent="count",
    )
    retrieval = retrieve("count accused")
    # Force a broken plan straight into validation by asking the planner with a
    # deliberately mismatched interpretation is unreliable, so build an invalid
    # plan object and validate it directly.
    from app.planning.plan_validator import validate_plan
    from app.schemas.query_models import PlanColumn

    first_table = retrieval.tables[0].name
    bad_plan = QueryPlan(
        original_question="x",
        resolved_query="x",
        intent="count",
        tables=[first_table],
        columns=[PlanColumn(table=first_table, column="ThisColumnDoesNotExist")],
        aggregation=None,
    )
    try:
        validate_plan(bad_plan, retrieval, understanding=understanding)
    except PlanValidationError:
        return
    raise AssertionError("validate_plan accepted a non-existent column")


CHECKS = [
    ("count + gender filter", check_count_with_gender_filter),
    ("two-entity list", check_two_entity_list),
    ("group by police station", check_group_by_police_station),
    ("simple list, no filters", check_simple_list_no_filters),
    ("out-of-scope greeting", check_out_of_scope_greeting),
    ("follow-up, no inherited filter", check_follow_up_no_inherited_filter),
    ("plan validation raises", check_plan_validation_raises),
]


def main() -> int:
    passed = 0
    failed = 0
    for name, check in CHECKS:
        started = time.time()
        try:
            check()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name}  ({time.time() - started:.1f}s)")
            print(f"      {exc}")
        except Exception as exc:  # noqa: BLE001 - report, do not mask
            failed += 1
            print(f"ERROR {name}  ({time.time() - started:.1f}s)")
            print(f"      {type(exc).__name__}: {exc}")
        else:
            passed += 1
            print(f"PASS  {name}  ({time.time() - started:.1f}s)")

    total = passed + failed
    print(f"\n{passed}/{total} checks passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
