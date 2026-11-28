"""Focused checks for LLM-generated SQL and mandatory validation."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents import sql_generator  # noqa: E402
from app.database.sql_validator import validate_statements  # noqa: E402
from app.knowledge.schema_catalog import get_catalog  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    JoinPair,
    PlanAggregation,
    PlanColumn,
    PlanFilter,
    PlanJoin,
    QueryPlan,
)
from app.schemas.sql_models import SQLGenerationError, SQLStatement, SQLValidationError  # noqa: E402
from app.sql import pipeline  # noqa: E402


class _FakeManager:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements
        self.messages = []

    def complete_structured(self, messages, output_model, **kwargs):
        self.messages = messages
        return output_model(statements=self.statements)


class _SequenceManager:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements
        self.messages: list[list[dict[str, str]]] = []

    def complete_structured(self, messages, output_model, **kwargs):
        self.messages.append(messages)
        statement = self.statements[min(len(self.messages) - 1, len(self.statements) - 1)]
        return output_model(statements=[statement])


def _count_plan() -> QueryPlan:
    return QueryPlan(
        original_question="count people aged 25",
        resolved_query="count people aged 25",
        intent="count",
        tables=["tblCADB_Personal"],
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="Age",
                operator="equals",
                value="25",
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )


def check_llm_generates_template_and_backend_binds_value() -> None:
    manager = _FakeManager(
        [
            "SELECT TOP (201) COUNT(*) AS [count] "
            "FROM [dbo].[tblCADB_Personal] "
            "WHERE [tblCADB_Personal].[Age] = __P0__"
        ]
    )
    plan = _count_plan()
    with patch.object(sql_generator, "get_manager", return_value=manager):
        statements = sql_generator.generate_sql(plan)

    statement = statements[0]
    assert statement.sql.endswith("= ?"), statement.sql
    assert statement.params == [25], statement.params
    assert "= 25" not in statement.sql
    assert "__P0__" in manager.messages[-1]["content"]
    validate_statements(statements, plan, get_catalog())


def check_validator_blocks_unsafe_llm_sql_before_execution() -> None:
    plan = _count_plan()
    unsafe = SQLStatement(
        label="result",
        sql=(
            "SELECT TOP (201) COUNT(*) AS [count] "
            "FROM [dbo].[tblCADB_Personal]; DROP TABLE [dbo].[tblCADB_Personal]"
        ),
        params=[],
        row_cap=200,
    )
    with (
        patch.object(pipeline, "generate_sql", return_value=[unsafe]),
        patch.object(pipeline, "execute_statements") as execute,
    ):
        try:
            pipeline.execute_plan(plan)
        except SQLValidationError:
            pass
        else:
            raise AssertionError("unsafe generated SQL was accepted")
        execute.assert_not_called()


def check_multivalue_join_uses_split_not_numeric_conversion() -> None:
    plan = QueryPlan(
        original_question="count major crime categories",
        resolved_query="count major crime categories",
        intent="count",
        tables=["tblCADB_ModusOperandi", "CrimeMajor"],
        joins=[
            PlanJoin(
                from_table="tblCADB_ModusOperandi",
                to_table="CrimeMajor",
                pairs=[JoinPair(from_column="CrimeMajorCodes", to_column="MajorCode")],
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    manager = _FakeManager(
        [
            "SELECT TOP (201) COUNT(*) AS [count] "
            "FROM [dbo].[tblCADB_ModusOperandi] "
            "JOIN [dbo].[CrimeMajor] ON EXISTS (SELECT 1 FROM "
            "STRING_SPLIT([tblCADB_ModusOperandi].[CrimeMajorCodes], '$') "
            "AS [split_code] WHERE [split_code].[value] = "
            "CONVERT(nvarchar(100), [CrimeMajor].[MajorCode]))"
        ]
    )
    with patch.object(sql_generator, "get_manager", return_value=manager):
        statements = sql_generator.generate_sql(plan)
    validate_statements(statements, plan, get_catalog())
    sql = statements[0].sql
    assert "STRING_SPLIT" in sql
    assert "CrimeMajorCodes] = [CrimeMajor].[MajorCode]" not in sql


def check_unique_person_count_uses_distinct_pid() -> None:
    plan = QueryPlan(
        original_question="count unique people",
        resolved_query="count unique people",
        intent="count",
        tables=["tblCADB_Personal"],
        aggregation=PlanAggregation(
            function="count", column=PlanColumn(table="tblCADB_Personal", column="PID")
        ),
        distinct_on=[PlanColumn(table="tblCADB_Personal", column="PID")],
        result_granularity="unique_person",
    )
    good = _FakeManager(
        [
            "SELECT TOP (201) COUNT(DISTINCT [tblCADB_Personal].[PID]) AS [count] "
            "FROM [dbo].[tblCADB_Personal]"
        ]
    )
    with patch.object(sql_generator, "get_manager", return_value=good):
        generated = sql_generator.generate_sql(plan)
    validate_statements(generated, plan, get_catalog())

    bad = _FakeManager(
        ["SELECT TOP (201) COUNT(*) AS [count] FROM [dbo].[tblCADB_Personal]"]
    )
    with patch.object(sql_generator, "get_manager", return_value=bad):
        try:
            sql_generator.generate_sql(plan)
        except SQLGenerationError:
            pass
        else:
            raise AssertionError("unique-person count accepted COUNT(*)")


def check_backend_enforces_exact_top_cap() -> None:
    plan = _count_plan()
    manager = _FakeManager(
        [
            "SELECT COUNT(*) AS [count] FROM [dbo].[tblCADB_Personal] "
            "WHERE [tblCADB_Personal].[Age] = __P0__"
        ]
    )
    with patch.object(sql_generator, "get_manager", return_value=manager):
        statement = sql_generator.generate_sql(plan)[0]
    assert "TOP 201" in statement.sql
    validate_statements([statement], plan, get_catalog())

    explicit_plan = plan.model_copy(update={"limit": 10})
    explicit_manager = _FakeManager(
        [
            "SELECT TOP (1000000) COUNT(*) AS [count] "
            "FROM [dbo].[tblCADB_Personal] WHERE [tblCADB_Personal].[Age] = __P0__"
        ]
    )
    with patch.object(sql_generator, "get_manager", return_value=explicit_manager):
        explicit = sql_generator.generate_sql(explicit_plan)[0]
    assert "TOP 10" in explicit.sql
    assert explicit.explicit_limit is True


def check_token_mismatch_gets_specific_repair() -> None:
    manager = _SequenceManager(
        [
            "SELECT COUNT(*) AS [count] FROM [dbo].[tblCADB_Personal] "
            "WHERE [tblCADB_Personal].[Age] = __P0__ "
            "AND [tblCADB_Personal].[Age] = __P9__",
            "SELECT COUNT(*) AS [count] FROM [dbo].[tblCADB_Personal] "
            "WHERE [tblCADB_Personal].[Age] = __P0__",
        ]
    )
    with patch.object(sql_generator, "get_manager", return_value=manager):
        statements = sql_generator.generate_sql(_count_plan())

    assert len(manager.messages) == 2, len(manager.messages)
    repair = manager.messages[-1][-1]["content"]
    assert "unexpected token(s): __P9__" in repair, repair
    assert "['__P0__']" in repair, repair
    assert statements[0].params == [25]


CHECKS = [
    ("LLM SQL uses backend-bound parameters", check_llm_generates_template_and_backend_binds_value),
    ("unsafe SQL is rejected before execution", check_validator_blocks_unsafe_llm_sql_before_execution),
    ("multi-value code join is safe", check_multivalue_join_uses_split_not_numeric_conversion),
    ("unique-person count requires distinct PID", check_unique_person_count_uses_distinct_pid),
    ("backend enforces exact TOP row cap", check_backend_enforces_exact_top_cap),
    ("token mismatch is explained and repaired", check_token_mismatch_gets_specific_repair),
]


def main() -> int:
    failed = 0
    for name, check in CHECKS:
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - report individual checks
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS  {name}")
    print(f"\n{len(CHECKS) - failed}/{len(CHECKS)} SQL-generator checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
