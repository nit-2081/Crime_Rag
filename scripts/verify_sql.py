"""Verify Phase 5 SQL generation, validation and execution.

The builder and validator are deterministic, so these checks use explicit
``QueryPlan`` objects rather than the LLM. That keeps the suite fast and makes a
failure point at the SQL layer, not at planning variance. One integration check
runs a real ``plan_turn`` through execution to prove the two phases connect.

Every check asserts real data against a direct SQL comparison where possible.
There is no fallback: a validation or execution failure is reported as a failure.

Usage:
    python scripts/verify_sql.py
"""

from __future__ import annotations

import logging
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.database.connection import get_engine  # noqa: E402
from app.database.sql_executor import _is_transient, execute_statements  # noqa: E402
from app.database.sql_validator import validate_sql  # noqa: E402
from app.config.settings import get_settings  # noqa: E402
from app.memory.conversation_memory import SqliteConversationStore  # noqa: E402
from app.planning.pipeline import plan_turn  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    JoinPair,
    PlanAggregation,
    PlanColumn,
    PlanFilter,
    PlanJoin,
    PlanOrder,
    QueryPlan,
    RetrievalResult,
    RetrievedCompositeRelationship,
    RetrievedRelationship,
    RetrievedTable,
)
from app.schemas.sql_models import (  # noqa: E402
    SQLExecutionError,
    SQLStatement,
    SQLValidationError,
)
from app.sql.builder import build_sql  # noqa: E402
from app.sql.pipeline import execute_plan  # noqa: E402


# ---- helpers --------------------------------------------------------------


def _direct(query: str, **params) -> list[dict]:
    with get_engine().connect() as connection:
        return [
            dict(row)
            for row in connection.execute(text(query), params).mappings().all()
        ]


def _single_value(query: str, **params):
    rows = _direct(query, **params)
    return next(iter(rows[0].values())) if rows else None


def _plan(**kwargs) -> QueryPlan:
    base = {
        "original_question": "verify",
        "resolved_query": "verify",
        "intent": "retrieve",
    }
    base.update(kwargs)
    return QueryPlan(**base)


def _expect_validation_error(sql: str, plan: QueryPlan, reason: str) -> None:
    statement = SQLStatement(label="probe", sql=sql, row_cap=200)
    try:
        validate_sql(statement, plan)
    except SQLValidationError:
        return
    raise AssertionError(f"validator accepted {reason}")


# ---- plans used by the checks --------------------------------------------


def _gender_plan() -> QueryPlan:
    return _plan(
        intent="count",
        tables=["tblCADB_Personal", "Gender", "tblCADB_Physical"],
        joins=[
            PlanJoin(
                from_table="tblCADB_Physical",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            ),
            PlanJoin(
                from_table="tblCADB_Physical",
                to_table="Gender",
                pairs=[
                    JoinPair(from_column="GenderCode", to_column="GenderCode")
                ],
            ),
        ],
        filters=[
            PlanFilter(
                table="Gender",
                column="GenderName",
                operator="equals",
                value="Female",
            )
        ],
        aggregation=PlanAggregation(
            function="count",
            column=PlanColumn(table="tblCADB_Personal", column="PID"),
        ),
    )


def _per_station_plan() -> QueryPlan:
    return _plan(
        intent="aggregate",
        tables=["PS", "tblCADB_PCI"],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI",
                to_table="PS",
                pairs=[
                    JoinPair(from_column="FIR_State", to_column="State_Code"),
                    JoinPair(
                        from_column="FIR_District", to_column="District_Code"
                    ),
                    JoinPair(from_column="FIR_PS", to_column="PS_Code"),
                ],
            )
        ],
        group_by=[PlanColumn(table="PS", column="PS_Name")],
        aggregation=PlanAggregation(
            function="count",
            column=PlanColumn(table="tblCADB_PCI", column="PID"),
        ),
    )


def _arms_plan() -> QueryPlan:
    return _plan(
        intent="aggregate",
        tables=["tblCADB_PCI_ActSection", "SectionDetails"],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI_ActSection",
                to_table="SectionDetails",
                pairs=[
                    JoinPair(from_column="SectionID", to_column="Section_ID")
                ],
            )
        ],
        group_by=[PlanColumn(table="SectionDetails", column="Section")],
        order_by=[
            PlanOrder(
                column=PlanColumn(
                    table="tblCADB_PCI_ActSection", column="PCI_SNo"
                ),
                direction="desc",
            )
        ],
        aggregation=PlanAggregation(
            function="count",
            column=PlanColumn(
                table="tblCADB_PCI_ActSection", column="PCI_SNo"
            ),
        ),
    )


def _simple_plan(**kwargs) -> QueryPlan:
    defaults = dict(
        tables=["tblCADB_Personal"],
        columns=[
            PlanColumn(table="tblCADB_Personal", column="PID"),
            PlanColumn(table="tblCADB_Personal", column="FirstName"),
            PlanColumn(table="tblCADB_Personal", column="LastName"),
        ],
    )
    defaults.update(kwargs)
    return _plan(**defaults)


def _both_plan() -> QueryPlan:
    return _plan(
        tables=["tblCADB_Personal", "tblCADB_PCI"],
        columns=[
            PlanColumn(table="tblCADB_Personal", column="PID"),
            PlanColumn(table="tblCADB_Personal", column="FullName"),
            PlanColumn(table="tblCADB_PCI", column="FIR_No"),
            PlanColumn(table="tblCADB_PCI", column="FIR_Date"),
        ],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            )
        ],
        distinct_on=[PlanColumn(table="tblCADB_Personal", column="PID")],
        output_structure="both",
        primary_entity="tblCADB_Personal",
    )


# ---- checks ---------------------------------------------------------------


def check_count_with_gender_filter() -> None:
    result = execute_plan(_gender_plan())
    assert len(result.result_sets) == 1, "count produced multiple result sets"
    rows = result.result_sets[0].rows
    assert len(rows) == 1, f"count returned {len(rows)} rows"
    actual = rows[0]["count"]

    expected = _single_value(
        "SELECT COUNT(*) AS n FROM dbo.tblCADB_Personal p "
        "JOIN dbo.tblCADB_Physical ph ON p.PID = ph.PID "
        "JOIN dbo.Gender g ON ph.GenderCode = g.GenderCode "
        "WHERE g.GenderName = 'Female'"
    )
    assert actual == expected, f"count {actual} != direct query {expected}"
    assert result.params[0] == ["Female"], "filter value was not parameterised"


def check_group_by_police_station() -> None:
    result = execute_plan(_per_station_plan())
    rows = result.result_sets[0].rows
    assert rows, "per-station query returned no rows"

    statement = result.statements[0]
    for column in ("FIR_State", "FIR_District", "FIR_PS"):
        assert column in statement, (
            "per-station join did not use the composite police-station key; "
            f"missing {column}"
        )

    top = rows[0]
    expected = _single_value(
        "SELECT COUNT(*) AS n FROM dbo.tblCADB_PCI pci "
        "JOIN dbo.PS ps ON pci.FIR_State = ps.State_Code "
        "AND pci.FIR_District = ps.District_Code "
        "AND pci.FIR_PS = ps.PS_Code "
        "WHERE ps.PS_Name = :name",
        name=top["PS_Name"],
    )
    assert top["count"] == expected, (
        f"top station {top['PS_Name']!r} count {top['count']} != {expected}"
    )


def check_two_entity_output() -> None:
    result = execute_plan(_both_plan())
    assert len(result.result_sets) == 2, (
        f"expected two result sets, got {len(result.result_sets)}"
    )
    person, cases = result.result_sets
    assert person.label == "tblCADB_Personal"
    assert cases.label == "tblCADB_PCI"
    assert [column.name for column in person.columns] == ["PID", "FullName"]
    assert [column.name for column in cases.columns] == ["FIR_No", "FIR_Date"]
    assert person.row_count > 0 and cases.row_count > 0


def check_arms_sections_ordered() -> None:
    result = execute_plan(_arms_plan())
    rows = result.result_sets[0].rows
    assert rows, "Arms Act query returned no rows"
    counts = [row["count"] for row in rows]
    assert counts == sorted(counts, reverse=True), "sections are not ordered by use"
    assert all("Section" in row for row in rows)


def check_simple_list() -> None:
    result = execute_plan(_simple_plan())
    result_set = result.result_sets[0]
    assert result_set.row_count > 0, "simple list returned no rows"
    assert [column.name for column in result_set.columns] == [
        "PID",
        "FirstName",
        "LastName",
    ]
    assert all("PID" in row for row in result_set.rows)


def check_empty_result() -> None:
    plan = _simple_plan(
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="FullName",
                operator="equals",
                value="__no_such_person__",
            )
        ]
    )
    result = execute_plan(plan)
    assert result.result_sets[0].row_count == 0, "expected an empty result"
    assert result.result_sets[0].truncated is False


def check_injection_is_parameterised() -> None:
    payload = "'; DROP TABLE dbo.tblCADB_Personal; --"
    plan = _simple_plan(
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="FullName",
                operator="equals",
                value=payload,
            )
        ]
    )
    result = execute_plan(plan)
    assert result.params[0] == [payload], "payload was not bound as a parameter"
    assert "DROP TABLE" not in result.statements[0], "payload reached the SQL text"
    assert result.result_sets[0].row_count == 0

    still_there = _single_value(
        "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.TABLES "
        "WHERE TABLE_NAME = 'tblCADB_Personal'"
    )
    assert still_there == 1, "injection payload damaged the table"


def check_validator_rejections() -> None:
    plan = _simple_plan()
    rejects = {
        "DROP": "DROP TABLE dbo.tblCADB_Personal",
        "DELETE": "DELETE FROM dbo.tblCADB_Personal",
        "EXEC": "EXEC sp_who",
        "system catalog": "SELECT TOP (10) * FROM sys.tables",
        "multi-statement": (
            "SELECT TOP (10) [PID] FROM dbo.tblCADB_Personal; "
            "SELECT TOP (10) [PID] FROM dbo.tblCADB_Personal"
        ),
        "SELECT INTO": (
            "SELECT TOP (10) [PID] INTO dbo.copy FROM dbo.tblCADB_Personal"
        ),
        "unknown table": "SELECT TOP (10) * FROM dbo.OtherTable",
        "unknown column": (
            "SELECT TOP (10) [NoSuchColumn] FROM dbo.tblCADB_Personal"
        ),
        "no row cap": "SELECT [PID] FROM dbo.tblCADB_Personal",
        "row cap too high": (
            "SELECT TOP (5000) [PID] FROM dbo.tblCADB_Personal"
        ),
    }
    for reason, sql in rejects.items():
        _expect_validation_error(sql, plan, reason)


def check_row_cap_and_truncation() -> None:
    result = execute_plan(_simple_plan())
    result_set = result.result_sets[0]
    cap = result_set.row_count
    expected = get_settings().sql_max_rows
    assert result_set.truncated is True, "a full page was not flagged as truncated"
    assert cap == expected, f"default cap is {cap}, expected {expected}"


def check_explicit_limit_is_not_truncation() -> None:
    plan = _simple_plan(limit=10)
    result = execute_plan(plan)
    result_set = result.result_sets[0]
    assert result_set.row_count == 10, f"limit 10 returned {result_set.row_count}"
    assert result_set.truncated is False, "an explicit limit was flagged truncated"


def check_spanning_joins_prefer_composite() -> None:
    from app.agents.query_planner import _spanning_joins

    retrieval = RetrievalResult(
        original_question="cases per police station",
        tables=[RetrievedTable(name="PS"), RetrievedTable(name="tblCADB_PCI")],
        relationships=[
            RetrievedRelationship(
                from_table="tblCADB_PCI",
                from_column="FIR_PS",
                to_table="PS",
                to_column="PS_Code",
                source="analyst",
                confidence=0.95,
            )
        ],
        composite_relationships=[
            RetrievedCompositeRelationship(
                from_table="tblCADB_PCI",
                to_table="PS",
                pairs=[
                    JoinPair(from_column="FIR_State", to_column="State_Code"),
                    JoinPair(
                        from_column="FIR_District", to_column="District_Code"
                    ),
                    JoinPair(from_column="FIR_PS", to_column="PS_Code"),
                ],
                source="inferred",
                confidence=0.7,
            )
        ],
    )
    joins = _spanning_joins(retrieval, ["PS", "tblCADB_PCI"])
    assert len(joins) == 1, f"expected one join, got {len(joins)}"
    assert len(joins[0].pairs) == 3, (
        "spanning tree chose the non-unique single-column police-station join"
    )


def check_schema_error_raises() -> None:
    statement = SQLStatement(
        label="probe",
        sql="SELECT TOP (10) [NoSuchColumn] FROM [dbo].[tblCADB_Personal]",
        row_cap=10,
    )
    logging.disable(logging.CRITICAL)
    try:
        execute_statements([statement])
    except SQLExecutionError as exc:
        assert "SQLSTATE" in str(exc), f"error was not sanitized: {exc}"
        return
    finally:
        logging.disable(logging.NOTSET)
    raise AssertionError("a schema error did not raise SQLExecutionError")


def check_transient_retry() -> None:
    assert _is_transient("40001", "deadlock victim"), "deadlock not transient"
    assert _is_transient("HYT00", "timeout"), "timeout not transient"
    assert not _is_transient("42S22", "invalid column"), (
        "a schema error was classified as transient"
    )

    import app.database.sql_executor as executor

    original = executor._run_once
    calls = {"n": 0}

    def flaky(statement, settings):
        calls["n"] += 1
        if calls["n"] == 1:
            raise executor.pyodbc.Error("40001", "deadlock victim")
        return original(statement, settings)

    executor._run_once = flaky
    logging.disable(logging.CRITICAL)
    try:
        result = execute_statements(build_sql(_simple_plan())[:1])
    finally:
        executor._run_once = original
        logging.disable(logging.NOTSET)

    assert calls["n"] == 2, f"retry ran {calls['n']} times, expected 2"
    assert result.attempts == 2, f"attempts recorded as {result.attempts}"
    assert result.result_sets[0].row_count > 0


def check_plan_turn_integration() -> None:
    store = SqliteConversationStore(
        Path(tempfile.gettempdir()) / f"verify_sql_{uuid.uuid4().hex}.db"
    )
    outcome = plan_turn("how many accused are female", store=store)
    assert outcome.plan is not None, "planning produced no plan"
    result = execute_plan(outcome.plan)
    rows = result.result_sets[0].rows
    assert len(rows) == 1, "integration count returned no single row"
    expected = _single_value(
        "SELECT COUNT(*) AS n FROM dbo.tblCADB_Personal p "
        "JOIN dbo.tblCADB_Physical ph ON p.PID = ph.PID "
        "JOIN dbo.Gender g ON ph.GenderCode = g.GenderCode "
        "WHERE g.GenderName = 'Female'"
    )
    assert rows[0]["count"] == expected, (
        f"integration count {rows[0]['count']} != direct query {expected}"
    )


def check_lookup_filter_join() -> None:
    plan = _plan(
        intent="count",
        tables=["tblCADB_Personal", "tblCADB_Physical"],
        joins=[
            PlanJoin(
                from_table="tblCADB_Physical",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            )
        ],
        filters=[
            PlanFilter(
                table="tblCADB_Physical",
                column="GenderCode",
                operator="equals",
                value="Female",
                lookup_table="Gender",
                lookup_code_column="GenderCode",
                lookup_label_column="GenderName",
            )
        ],
        aggregation=PlanAggregation(
            function="count",
            column=PlanColumn(table="tblCADB_Personal", column="PID"),
        ),
    )
    result = execute_plan(plan)
    statement = result.statements[0]
    assert "JOIN [dbo].[Gender]" in statement, "lookup join was not added"
    assert "[Gender].[GenderName] = ?" in statement, (
        "filter did not bind to the lookup label column"
    )
    assert result.params[0] == ["Female"], "lookup value was not parameterised"

    expected = _single_value(
        "SELECT COUNT(*) AS n FROM dbo.tblCADB_Personal p "
        "JOIN dbo.tblCADB_Physical ph ON p.PID = ph.PID "
        "JOIN dbo.Gender g ON ph.GenderCode = g.GenderCode "
        "WHERE g.GenderName = 'Female'"
    )
    assert result.result_sets[0].rows[0]["count"] == expected


CHECKS = [
    ("count + gender filter", check_count_with_gender_filter),
    ("lookup filter join", check_lookup_filter_join),
    ("group by police station", check_group_by_police_station),
    ("two-entity output", check_two_entity_output),
    ("Arms Act sections ordered", check_arms_sections_ordered),
    ("simple list", check_simple_list),
    ("empty result", check_empty_result),
    ("injection stays a parameter", check_injection_is_parameterised),
    ("validator rejections", check_validator_rejections),
    ("row cap and truncation", check_row_cap_and_truncation),
    ("explicit limit", check_explicit_limit_is_not_truncation),
    ("composite join preferred", check_spanning_joins_prefer_composite),
    ("schema error raises", check_schema_error_raises),
    ("transient retry once", check_transient_retry),
    ("plan_turn integration", check_plan_turn_integration),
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
