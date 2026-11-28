"""Read-only SQL Server regressions for verified CrimeKundli relationships.

These checks use live metadata and aggregate counts only. They do not mutate
production data or hard-code query-result counts.
"""

from __future__ import annotations

import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.agents.query_planner import _spanning_joins  # noqa: E402
from app.config.llm_config import available_llm_models, use_llm_model  # noqa: E402
from app.database.connection import get_engine  # noqa: E402
from app.knowledge.schema_catalog import get_catalog  # noqa: E402
from app.knowledge.knowledge_retriever import augment_with_tables  # noqa: E402
from app.planning.plan_validator import validate_plan  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    PlanAggregation,
    PlanColumn,
    PlanFilter,
    QueryPlan,
    RetrievalResult,
    RetrievedTable,
    RouterAggregation,
    RouterFilter,
    UnderstandOutput,
)
from app.sql.pipeline import execute_plan  # noqa: E402


def check_case_child_join_grain() -> None:
    pairs = {
        "tblCADB_PCI_ActSection": "c.PID=p.PID AND c.PCI_SNo=p.SNo",
        "tblCADB_PCI_MajorMinorHead": "c.PID=p.PID AND c.PCI_SNo=p.SNo",
    }
    with get_engine().connect() as connection:
        for child, pair in pairs.items():
            sql = text(
                f"SELECT (SELECT COUNT_BIG(*) FROM dbo.[{child}]) AS child_rows, "
                f"(SELECT COUNT_BIG(*) FROM dbo.[{child}] c JOIN dbo.tblCADB_PCI p "
                f"ON {pair}) AS case_join_rows, "
                f"(SELECT COUNT_BIG(*) FROM dbo.[{child}] c JOIN dbo.tblCADB_PCI p "
                "ON c.PID=p.PID) AS pid_only_rows"
            )
            row = connection.execute(sql).one()
            assert row.case_join_rows <= row.child_rows, (child, tuple(row))
            assert row.pid_only_rows > row.case_join_rows, (child, tuple(row))
            print(
                f"  {child}: rows={row.child_rows}, case-key matches="
                f"{row.case_join_rows}, PID-only fanout={row.pid_only_rows}"
            )


def check_district_code_is_state_scoped() -> None:
    with get_engine().connect() as connection:
        duplicate_codes = connection.execute(
            text(
                "SELECT COUNT_BIG(*) FROM ("
                "SELECT District_Code FROM dbo.District "
                "GROUP BY District_Code HAVING COUNT(DISTINCT State_Code)>1"
                ") d"
            )
        ).scalar_one()
        assert duplicate_codes > 0, "expected district codes reused across states"

        delhi = connection.execute(
            text(
                "SELECT s.State_Code,d.District_Code,d.District_Name "
                "FROM dbo.State s JOIN dbo.District d ON d.State_Code=s.State_Code "
                "WHERE s.State_Name=:state AND d.District_Name=:district"
            ),
            {"state": "Delhi", "district": "New Delhi"},
        ).fetchall()
        assert delhi, "verified Delhi/New Delhi master mapping was not found"
        print("  duplicate district codes:", duplicate_codes)
        print("  Delhi/New Delhi master key(s):", [tuple(row) for row in delhi])


def check_rape_is_crime_major_not_occurrence_major() -> None:
    with get_engine().connect() as connection:
        crime_rows = connection.execute(
            text("SELECT MajorCode FROM dbo.CrimeMajor WHERE MajorDetail=:label"),
            {"label": "Rape"},
        ).fetchall()
        occurrence_rows = connection.execute(
            text("SELECT MajorCode FROM dbo.OccurrenceMajor WHERE MajorDetail=:label"),
            {"label": "Rape"},
        ).fetchall()
    assert crime_rows, "CrimeMajor has no Rape classification"
    assert not occurrence_rows, "Rape unexpectedly appears as an occurrence-location type"


def check_catalog_verified_joins_match_live_keys() -> None:
    catalog = get_catalog()
    expected = {
        ("tblCADB_PCI_ActSection", "tblCADB_PCI"),
        ("tblCADB_PCI_MajorMinorHead", "tblCADB_PCI"),
        ("tblCADB_PCI", "District"),
        ("tblCADB_PCI", "PS"),
    }
    actual = {
        (rel.from_table, rel.to_table)
        for rel in catalog.composite_relationships
        if rel.source == "analyst"
    }
    missing = expected - actual
    assert not missing, f"verified composite relationships missing: {sorted(missing)}"


def check_person_physical_gender_key_coverage() -> None:
    """Check PID and gender-code matches against live rows; FK constraints are absent."""
    with get_engine().connect() as connection:
        row = connection.execute(text("""
            SELECT
              (SELECT COUNT_BIG(*)
               FROM dbo.tblCADB_Physical ph
               LEFT JOIN dbo.tblCADB_Personal p ON p.PID=ph.PID
               WHERE p.PID IS NULL) AS orphan_physical_people,
              (SELECT COUNT_BIG(*)
               FROM dbo.tblCADB_Physical ph
               LEFT JOIN dbo.Gender g ON g.GenderCode=ph.GenderCode
               WHERE g.GenderCode IS NULL) AS missing_gender_mappings,
              (SELECT COUNT_BIG(*) FROM sys.foreign_keys
               WHERE OBJECT_NAME(parent_object_id) IN
                 ('tblCADB_Physical','tblCADB_Personal')) AS declared_foreign_keys
        """)).one()
    print(
        "  orphan Physical PID rows:", int(row.orphan_physical_people),
        "unmapped/missing gender rows:", int(row.missing_gender_mappings),
        "declared FK constraints:", int(row.declared_foreign_keys),
    )


def check_robbery_delhi_gender_grains_and_missing_gender() -> None:
    """Check unique accused counts, case involvement counts and optional gender."""
    sql = text("""
        WITH target AS (
          SELECT DISTINCT pci.PID, pci.SNo
          FROM dbo.tblCADB_PCI pci
          JOIN dbo.tblCADB_PCI_MajorMinorHead mm
            ON mm.PID=pci.PID AND mm.PCI_SNo=pci.SNo
          JOIN dbo.CrimeMajor cm ON cm.MajorCode=mm.MajorCode
          JOIN dbo.State st ON st.State_Code=pci.FIR_State
          WHERE cm.MajorDetail=:crime
            AND st.State_Name=:state
            AND pci.FIR_Year=:year
        )
        SELECT COALESCE(g.GenderName, 'Unrecorded/Unknown') AS gender,
               COUNT(DISTINCT p.PID) AS unique_people,
               COUNT(DISTINCT CONCAT(target.PID, ':', target.SNo)) AS person_fir_rows
        FROM target
        JOIN dbo.tblCADB_Personal p ON p.PID=target.PID
        LEFT JOIN dbo.tblCADB_Physical ph ON ph.PID=p.PID
        LEFT JOIN dbo.Gender g ON g.GenderCode=ph.GenderCode
        GROUP BY COALESCE(g.GenderName, 'Unrecorded/Unknown')
    """)
    reference = text("""
        WITH target AS (
          SELECT DISTINCT pci.PID, pci.SNo
          FROM dbo.tblCADB_PCI pci
          JOIN dbo.tblCADB_PCI_MajorMinorHead mm
            ON mm.PID=pci.PID AND mm.PCI_SNo=pci.SNo
          JOIN dbo.CrimeMajor cm ON cm.MajorCode=mm.MajorCode
          JOIN dbo.State st ON st.State_Code=pci.FIR_State
          WHERE cm.MajorDetail=:crime
            AND st.State_Name=:state
            AND pci.FIR_Year=:year
        )
        SELECT COUNT(DISTINCT PID) AS unique_people,
               COUNT_BIG(*) AS person_fir_rows
        FROM target
    """)
    params = {"crime": "Robbery", "state": "Delhi", "year": 2021}
    with get_engine().connect() as connection:
        groups = connection.execute(sql, params).fetchall()
        totals = connection.execute(reference, params).one()
    assert groups, "case-level robbery reference returned no gender groups"
    assert sum(int(row.unique_people) for row in groups) == int(totals.unique_people), (
        "LEFT gender joins must not drop accused from unique-person totals"
    )
    assert sum(int(row.person_fir_rows) for row in groups) == int(totals.person_fir_rows), (
        "gender grouping must preserve distinct person-FIR involvements"
    )
    print(
        "  unique accused:", int(totals.unique_people),
        "person-FIR involvements:", int(totals.person_fir_rows),
        "gender groups:", [tuple(row) for row in groups],
    )


def check_llm_generated_rape_case_count_against_reference() -> None:
    """Use an explicit plan and compare LLM SQL to an independent read-only query."""
    question = "How many accused were in rape FIRs registered in Delhi in 2023?"
    retrieval = augment_with_tables(
        RetrievalResult(
            original_question=question,
            tables=[RetrievedTable(name="tblCADB_PCI")],
        ),
        ["tblCADB_Personal", "tblCADB_PCI_MajorMinorHead", "CrimeMajor", "State"],
    )
    names = [table.name for table in retrieval.tables]
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query=question,
        intent="count",
        filters=[
            RouterFilter(concept="crime type", value="Rape"),
            RouterFilter(concept="state", value="Delhi"),
            RouterFilter(concept="year", value="2023"),
        ],
        aggregation=RouterAggregation(function="count", concept="accused"),
        location_type="fir_registration_location",
        person_role="accused",
        date_type="fir_registration_date",
        result_granularity="unique_person",
    )
    plan = QueryPlan(
        original_question=question,
        resolved_query=question,
        intent="count",
        tables=names,
        joins=_spanning_joins(retrieval, names),
        filters=[
            PlanFilter(table="CrimeMajor", column="MajorDetail", operator="equals", value="Rape"),
            PlanFilter(table="State", column="State_Name", operator="equals", value="Delhi"),
            PlanFilter(table="tblCADB_PCI", column="FIR_Year", operator="equals", value="2023"),
        ],
        aggregation=PlanAggregation(
            function="count", column=PlanColumn(table="tblCADB_Personal", column="PID")
        ),
        distinct_on=[PlanColumn(table="tblCADB_Personal", column="PID")],
        location_type="fir_registration_location",
        person_role="accused",
        date_type="fir_registration_date",
        result_granularity="unique_person",
    )
    validate_plan(plan, retrieval, understanding=understanding)

    model = next(
        (item["id"] for item in available_llm_models() if item["provider"] == "openai"),
        None,
    )
    if model is None:
        raise AssertionError("configure an OpenAI model to run this live SQL-generation regression")
    with use_llm_model(model):
        generated = execute_plan(plan)

    reference = text("""
        SELECT COUNT(DISTINCT person.PID) AS people_count
        FROM dbo.tblCADB_PCI p
        JOIN dbo.tblCADB_Personal person ON person.PID = p.PID
        JOIN dbo.tblCADB_PCI_MajorMinorHead mm
          ON mm.PID = p.PID AND mm.PCI_SNo = p.SNo
        JOIN dbo.CrimeMajor cm ON cm.MajorCode = mm.MajorCode
        JOIN dbo.State s ON s.State_Code = p.FIR_State
        WHERE cm.MajorDetail = :crime
          AND s.State_Name = :state
          AND p.FIR_Year = :year
    """)
    with get_engine().connect() as connection:
        expected = connection.execute(
            reference, {"crime": "Rape", "state": "Delhi", "year": 2023}
        ).scalar_one()

    actual = next(iter(generated.result_sets[0].rows[0].values()))
    assert actual == expected, f"LLM SQL returned {actual}; reference query returned {expected}"
    sql = generated.statements[0]
    assert "PCI_SNo" in sql and "SNo" in sql
    assert "FIR_State" in sql
    assert "PresentDistrictCode" not in sql
    assert "OccurrenceMajor" not in sql
    print(f"  OpenAI model: {model}; live/reference unique-person counts: {actual}")


def check_llm_generated_male_female_robbery_delhi_query() -> None:
    question = (
        "How many male and female accused were involved in robbery cases "
        "registered in Delhi in 2021?"
    )
    retrieval = augment_with_tables(
        RetrievalResult(
            original_question=question,
            tables=[RetrievedTable(name="tblCADB_PCI")],
        ),
        [
            "tblCADB_Personal",
            "tblCADB_Physical",
            "Gender",
            "tblCADB_PCI_MajorMinorHead",
            "CrimeMajor",
            "State",
        ],
    )
    names = [table.name for table in retrieval.tables]
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query=question,
        intent="aggregate",
        filters=[
            RouterFilter(concept="crime type", value="Robbery"),
            RouterFilter(concept="district", value="Delhi"),
            RouterFilter(concept="year", value="2021"),
        ],
        group_by=["gender"],
        location_type="fir_registration_location",
        person_role="accused",
        date_type="fir_registration_date",
        result_granularity="unique_person",
    )
    plan = QueryPlan(
        original_question=question,
        resolved_query=question,
        intent="aggregate",
        tables=names,
        joins=_spanning_joins(retrieval, names, preserve_gender_rows=True),
        filters=[
            PlanFilter(
                table="CrimeMajor",
                column="MajorDetail",
                operator="equals",
                value="Robbery",
            ),
            PlanFilter(
                table="State",
                column="State_Name",
                operator="equals",
                value="Delhi",
            ),
            PlanFilter(
                table="tblCADB_PCI",
                column="FIR_Year",
                operator="equals",
                value="2021",
            ),
        ],
        group_by=[PlanColumn(table="Gender", column="GenderName")],
        aggregation=PlanAggregation(
            function="count",
            column=PlanColumn(table="tblCADB_Personal", column="PID"),
        ),
        distinct_on=[PlanColumn(table="tblCADB_Personal", column="PID")],
        location_type="fir_registration_location",
        person_role="accused",
        date_type="fir_registration_date",
        result_granularity="unique_person",
    )
    validate_plan(plan, retrieval, understanding=understanding)

    model = next(
        (item["id"] for item in available_llm_models() if item["provider"] == "openai"),
        None,
    )
    if model is None:
        raise AssertionError("configure an OpenAI model for the live generated-SQL regression")
    with use_llm_model(model):
        generated = execute_plan(plan)

    reference = text("""
        WITH target AS (
          SELECT DISTINCT pci.PID, pci.SNo
          FROM dbo.tblCADB_PCI pci
          JOIN dbo.tblCADB_PCI_MajorMinorHead mm
            ON mm.PID=pci.PID AND mm.PCI_SNo=pci.SNo
          JOIN dbo.CrimeMajor cm ON cm.MajorCode=mm.MajorCode
          JOIN dbo.State st ON st.State_Code=pci.FIR_State
          WHERE cm.MajorDetail=:crime
            AND st.State_Name=:state
            AND pci.FIR_Year=:year
        )
        SELECT COALESCE(g.GenderName, 'Unrecorded/Unknown') AS gender,
               COUNT(DISTINCT person.PID) AS unique_people
        FROM target
        JOIN dbo.tblCADB_Personal person ON person.PID=target.PID
        LEFT JOIN dbo.tblCADB_Physical ph ON ph.PID=person.PID
        LEFT JOIN dbo.Gender g ON g.GenderCode=ph.GenderCode
        GROUP BY COALESCE(g.GenderName, 'Unrecorded/Unknown')
    """)
    with get_engine().connect() as connection:
        expected_rows = connection.execute(
            reference, {"crime": "Robbery", "state": "Delhi", "year": 2021}
        ).fetchall()
    expected = {str(row.gender): int(row.unique_people) for row in expected_rows}

    actual = {}
    output_columns = [column.name for column in generated.result_sets[0].columns]
    assert len(output_columns) == 2, output_columns
    gender_column, count_column = output_columns
    for row in generated.result_sets[0].rows:
        label = row[gender_column] or "Unrecorded/Unknown"
        actual[str(label)] = int(row[count_column])

    assert actual == expected, f"generated SQL returned {actual}; reference returned {expected}"
    sql = generated.statements[0].lower()
    assert "fir_state" in sql and "state_name" in sql
    assert "pci_sno" in sql and "count(distinct" in sql
    assert sql.count("left join") >= 2
    assert "statusaccusedcode" not in sql
    print(f"  OpenAI model: {model}; unique accused by gender: {actual}")


CHECKS = [
    ("case child joins avoid PID fanout", check_case_child_join_grain),
    ("district codes are state scoped", check_district_code_is_state_scoped),
    ("rape classification source is CrimeMajor", check_rape_is_crime_major_not_occurrence_major),
    ("catalog exposes verified composite joins", check_catalog_verified_joins_match_live_keys),
    ("Physical/Personal/Gender key coverage", check_person_physical_gender_key_coverage),
    ("Robbery/Delhi gender grains preserve missing gender", check_robbery_delhi_gender_grains_and_missing_gender),
    ("LLM SQL matches Robbery/Delhi gender reference", check_llm_generated_male_female_robbery_delhi_query),
    ("LLM SQL matches verified FIR/case reference", check_llm_generated_rape_case_count_against_reference),
]


def main() -> int:
    passed = failed = 0
    for name, check in CHECKS:
        started = perf_counter()
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - show each read-only check
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            passed += 1
            print(f"PASS  {name} ({perf_counter() - started:.1f}s)")
    print(f"\n{passed}/{passed + failed} live semantic checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
