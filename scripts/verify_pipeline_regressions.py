"""Focused regressions for retrieval JSON shape and multi-valued code joins."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents import retrieval_agent  # noqa: E402
from app.agents import query_planner  # noqa: E402
from app.agents.context_classifier import (  # noqa: E402
    _clarify_unresolved_scope,
    _drop_unrestated_followup_dimensions,
    _normalize_grouped_count,
)
from app.knowledge.schema_catalog import get_catalog  # noqa: E402
from app.knowledge.knowledge_retriever import (  # noqa: E402
    augment_with_lookups,
    augment_with_tables,
)
from app.llm.base import LLMResponse  # noqa: E402
from app.llm.provider_manager import ProviderManager  # noqa: E402
from app.prompts.retrieval_prompt import SYSTEM_PROMPT  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    JoinPair,
    PlanAggregation,
    PlanFilter,
    PlanJoin,
    PlanColumn,
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    RetrievedTable,
    RouterAggregation,
    RouterFilter,
    UnderstandOutput,
)
from app.database.sql_validator import validate_sql  # noqa: E402
from app.planning.plan_validator import validate_plan  # noqa: E402
from app.schemas.sql_models import SQLStatement, SQLValidationError  # noqa: E402
from app.schemas.agent_models import PlanDraft  # noqa: E402
from app.sql.builder import build_sql  # noqa: E402


class _SequenceProvider:
    """Return a malformed list once, then valid object JSON."""

    def __init__(self, table_name: str) -> None:
        self.table_name = table_name
        self.calls = 0

    def complete_structured(self, messages, schema, **kwargs):
        self.calls += 1
        assert schema["type"] == "object", schema
        assert {"tables", "ambiguity"} <= set(schema["properties"]), schema
        if self.calls == 1:
            text = json.dumps([{"table": self.table_name, "reason": "needed"}])
        else:
            text = json.dumps(
                {
                    "tables": [{"table": self.table_name, "reason": "needed"}],
                    "ambiguity": None,
                }
            )
        return LLMResponse(text, "test", "stub", 0)


def check_retrieval_object_contract() -> None:
    catalog = get_catalog()
    table = catalog.get_table("tblCADB_PCI")
    assert table is not None
    provider = _SequenceProvider(table.name)
    manager = ProviderManager.__new__(ProviderManager)
    manager._provider = provider

    assert "one JSON OBJECT" in SYSTEM_PROMPT
    assert "never a bare JSON array" in SYSTEM_PROMPT
    with patch.object(retrieval_agent, "get_manager", return_value=manager):
        result = retrieval_agent.select("FIR cases", [table], [], [], {})

    assert provider.calls == 2, provider.calls
    assert result.tables[0].table == table.name


def check_multivalue_join_splits_before_lookup() -> None:
    catalog = get_catalog()
    source = catalog.get_table("tblCADB_ModusOperandi")
    lookup = catalog.get_table("CrimeMajor")
    assert source is not None and lookup is not None
    plan = QueryPlan(
        original_question="count people by major crime code",
        resolved_query="count people by major crime code",
        intent="count",
        tables=[source.name, lookup.name],
        joins=[
            PlanJoin(
                from_table=source.name,
                to_table=lookup.name,
                pairs=[JoinPair(from_column="CrimeMajorCodes", to_column="MajorCode")],
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    statement = build_sql(plan, catalog)[0]
    sql = statement.sql
    validate_sql(statement, plan, catalog)

    assert "STRING_SPLIT([tblCADB_ModusOperandi].[CrimeMajorCodes], '$')" in sql
    assert "[split_code].[value] = CONVERT(nvarchar(100), [CrimeMajor].[MajorCode])" in sql
    assert "[tblCADB_ModusOperandi].[CrimeMajorCodes] = [CrimeMajor].[MajorCode]" not in sql


def check_planner_moves_name_filter_to_lookup_label() -> None:
    catalog = get_catalog()
    retrieval = RetrievalResult(
        original_question="count people of religion Hindu",
        tables=[RetrievedTable(name="tblCADB_Personal")],
    )
    draft = PlanDraft(
        tables=["tblCADB_Personal"],
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="ReligionCode",
                operator="equals",
                value="Hindu",
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="count people of religion Hindu",
        intent="count",
        filters=[RouterFilter(concept="religion", value="Hindu")],
    )
    with patch.object(query_planner, "_call", return_value=draft) as call:
        plan = query_planner.plan("count people of religion Hindu", understanding, retrieval)

    assert call.call_count == 1
    assert plan.filters[0].table == "Religion"
    assert plan.filters[0].column == "ReligionName"
    expanded = augment_with_lookups(retrieval, ["Religion"])
    validate_plan(plan, expanded, understanding=understanding)
    statement = build_sql(plan, catalog)[0]
    validate_sql(statement, plan, catalog)
    assert "[Religion].[ReligionName] = ?" in statement.sql
    assert "[tblCADB_Personal].[ReligionCode] = ?" not in statement.sql


def check_grouped_gender_uses_gender_lookup() -> None:
    understanding = _normalize_grouped_count(
        UnderstandOutput(
            query_type="new_question",
            resolved_query="count people by gender",
            intent="count",
            group_by=["gender"],
            filters=[RouterFilter(concept="gender", operator="in", values=["male", "female"])],
        )
    )
    assert understanding.intent == "aggregate"
    retrieval = RetrievalResult(
        original_question="count people by gender",
        tables=[
            RetrievedTable(name="tblCADB_Personal"),
            RetrievedTable(name="tblCADB_PCI"),
        ],
    )
    draft = PlanDraft(
        tables=["tblCADB_Personal", "tblCADB_PCI"],
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="GenderCode",
                operator="in",
                values=["male", "female"],
            )
        ],
        group_by=[PlanColumn(table="tblCADB_Personal", column="GenderCode")],
        aggregation=PlanAggregation(function="count"),
    )
    with patch.object(query_planner, "_call", return_value=draft):
        plan = query_planner.plan("count people by gender", understanding, retrieval)

    assert plan.group_by[0].table == "Gender"
    assert plan.group_by[0].column == "GenderName"
    assert plan.filters[0].table == "Gender"
    assert plan.filters[0].column == "GenderName"
    statement = build_sql(plan, get_catalog())[0]
    validate_sql(statement, plan, get_catalog())
    assert "GROUP BY [Gender].[GenderName]" in statement.sql


def check_fir_year_does_not_bind_to_dossier_date() -> None:
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="count FIRs registered in 2023",
        intent="count",
        filters=[RouterFilter(concept="date", operator="equals", value="2023")],
        date_type="fir_registration_date",
        result_granularity="fir",
    )
    draft = PlanDraft(
        tables=["tblCADB_Personal", "tblCADB_PCI"],
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="DossierDate",
                operator="equals",
                value="2023",
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    fixed = query_planner._normalise_fir_date_filters(draft, understanding)
    assert fixed.filters[0].table == "tblCADB_PCI"
    assert fixed.filters[0].column == "FIR_Year"
    assert fixed.filters[0].value == "2023"


def check_ambiguous_person_and_location_scope_clarifies() -> None:
    result = _normalize_grouped_count(
        UnderstandOutput(
            query_type="new_question",
            resolved_query="count people in rape cases in Delhi during 2023",
            intent="count",
            entities=["people", "cases"],
            filters=[
                RouterFilter(concept="crime type", value="rape"),
                RouterFilter(concept="district", value="Delhi"),
                RouterFilter(concept="date", operator="between", value="2023-01-01", value_to="2023-12-31"),
            ],
            aggregation=RouterAggregation(function="count", concept="people"),
        )
    )
    assert result.result_granularity == "unique_person"
    clarified = _clarify_unresolved_scope(
        result, "How many people were involved in rape cases in Delhi in 2023?"
    )
    assert clarified.needs_clarification
    assert "FIR registration" in clarified.clarification_question
    assert "accused persons" in clarified.clarification_question


def check_followup_does_not_inherit_unrepeated_gender() -> None:
    previous_interpretation = UnderstandOutput(
        query_type="follow_up",
        resolved_query="count female people",
        intent="count",
        filters=[
            RouterFilter(concept="gender", operator="in", values=["male", "female"])
        ],
    )
    total = _drop_unrestated_followup_dimensions(
        previous_interpretation, "and how many are there in total?"
    )
    assert total.filters == []
    women = _drop_unrestated_followup_dimensions(
        previous_interpretation, "and how many are women?"
    )
    assert len(women.filters) == 1
    assert women.filters[0].values == ["female"]


def check_schema_index_metadata_is_available() -> None:
    catalog = get_catalog()
    pci_indexes = catalog.get_table("tblCADB_PCI").indexes
    child_indexes = catalog.get_table("tblCADB_PCI_MajorMinorHead").indexes
    assert any(index["columns"] == ["PID", "SNo"] for index in pci_indexes)
    assert any(
        index["columns"] == ["PID", "PCI_SNo", "SNo"]
        for index in child_indexes
    )


def check_case_child_relationships_are_composite() -> None:
    catalog = get_catalog()
    expected = {("pid", "pid"), ("pci_sno", "sno")}
    for child in (
        "tblCADB_PCI_ActSection",
        "tblCADB_PCI_MajorMinorHead",
        "tblCADB_PCI_CourtDocument",
    ):
        relation = next(
            rel for rel in catalog.composite_relationships
            if rel.from_table == child and rel.to_table == "tblCADB_PCI"
        )
        assert {(left.lower(), right.lower()) for left, right in relation.pairs} == expected

    assert not any(
        rel.from_table == "tblCADB_PCI_MajorMinorHead"
        and rel.from_column == "MajorCode"
        and rel.to_table == "OccurrenceMajor"
        for rel in catalog.relationships
    )


def check_spanning_tree_prefers_case_link_over_person_hub() -> None:
    retrieval = augment_with_tables(
        RetrievalResult(
            original_question="count rape cases by person",
            tables=[
                RetrievedTable(name="tblCADB_Personal"),
                RetrievedTable(name="tblCADB_PCI"),
            ],
        ),
        ["tblCADB_PCI_MajorMinorHead", "CrimeMajor"],
    )
    names = [table.name for table in retrieval.tables]
    joins = query_planner._spanning_joins(retrieval, names)
    case_join = next(
        join for join in joins
        if {join.from_table, join.to_table}
        == {"tblCADB_PCI_MajorMinorHead", "tblCADB_PCI"}
    )
    assert len(case_join.pairs) == 2, case_join
    assert not any(
        {join.from_table, join.to_table}
        == {"tblCADB_PCI_MajorMinorHead", "tblCADB_Personal"}
        for join in joins
    ), joins


def check_plan_rejects_pid_only_child_join() -> None:
    retrieval = augment_with_tables(
        RetrievalResult(
            original_question="count sections by FIR",
            tables=[RetrievedTable(name="tblCADB_PCI")],
        ),
        ["tblCADB_PCI_ActSection"],
    )
    plan = QueryPlan(
        original_question="count sections by FIR",
        resolved_query="count sections by FIR",
        intent="count",
        tables=["tblCADB_PCI_ActSection", "tblCADB_PCI"],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI_ActSection",
                to_table="tblCADB_PCI",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    try:
        validate_plan(plan, retrieval)
    except PlanValidationError:
        return
    raise AssertionError("PID-only join between PCI child and PCI was accepted")


def check_sql_validator_rejects_join_that_drops_case_key() -> None:
    catalog = get_catalog()
    plan = QueryPlan(
        original_question="count sections by FIR",
        resolved_query="count sections by FIR",
        intent="count",
        tables=["tblCADB_PCI_ActSection", "tblCADB_PCI"],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI_ActSection",
                to_table="tblCADB_PCI",
                pairs=[
                    JoinPair(from_column="PID", to_column="PID"),
                    JoinPair(from_column="PCI_SNo", to_column="SNo"),
                ],
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    sql = SQLStatement(
        label="result",
        sql=(
            "SELECT TOP (201) COUNT(*) AS [count] "
            "FROM [dbo].[tblCADB_PCI_ActSection] "
            "JOIN [dbo].[tblCADB_PCI] "
            "ON [tblCADB_PCI_ActSection].[PID] = [tblCADB_PCI].[PID]"
        ),
        row_cap=200,
    )
    try:
        validate_sql(sql, plan, catalog)
    except SQLValidationError:
        return
    raise AssertionError("SQL omitting PCI_SNo = SNo passed validation")


def check_fir_district_cannot_use_present_address_join() -> None:
    base = RetrievalResult(
        original_question="count cases registered in New Delhi",
        tables=[RetrievedTable(name="tblCADB_PCI"), RetrievedTable(name="tblCADB_Personal")],
    )
    retrieval = augment_with_tables(base, ["District"])
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="count cases registered in New Delhi",
        intent="count",
        filters=[RouterFilter(concept="district", value="New Delhi")],
        location_type="fir_registration_location",
        result_granularity="fir",
    )
    wrong_plan = QueryPlan(
        original_question=understanding.resolved_query,
        resolved_query=understanding.resolved_query,
        intent="count",
        tables=["tblCADB_Personal", "tblCADB_PCI", "District"],
        joins=[
            PlanJoin(
                from_table="tblCADB_Personal",
                to_table="District",
                pairs=[
                    JoinPair(from_column="PresentStateCode", to_column="State_Code"),
                    JoinPair(from_column="PresentDistrictCode", to_column="District_Code"),
                ],
            ),
            PlanJoin(
                from_table="tblCADB_PCI",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            ),
        ],
        filters=[PlanFilter(table="District", column="District_Name", operator="equals", value="New Delhi")],
        aggregation=PlanAggregation(function="count"),
        location_type="fir_registration_location",
        result_granularity="fir",
    )
    try:
        validate_plan(wrong_plan, retrieval, understanding=understanding)
    except PlanValidationError:
        pass
    else:
        raise AssertionError("FIR location plan accepted present-address geography")


def check_fir_crime_classification_uses_case_link() -> None:
    base = RetrievalResult(
        original_question="count people in rape cases",
        tables=[RetrievedTable(name="tblCADB_PCI")],
    )
    retrieval = augment_with_tables(
        base, ["tblCADB_PCI_MajorMinorHead", "CrimeMajor"]
    )
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="count people in rape cases",
        intent="count",
        filters=[RouterFilter(concept="crime type", value="Rape")],
        location_type="fir_registration_location",
        person_role="accused",
        result_granularity="unique_person",
    )
    correct = QueryPlan(
        original_question=understanding.resolved_query,
        resolved_query=understanding.resolved_query,
        intent="count",
        tables=["tblCADB_PCI", "tblCADB_PCI_MajorMinorHead", "CrimeMajor"],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI_MajorMinorHead",
                to_table="tblCADB_PCI",
                pairs=[
                    JoinPair(from_column="PID", to_column="PID"),
                    JoinPair(from_column="PCI_SNo", to_column="SNo"),
                ],
            ),
            PlanJoin(
                from_table="tblCADB_PCI_MajorMinorHead",
                to_table="CrimeMajor",
                pairs=[JoinPair(from_column="MajorCode", to_column="MajorCode")],
            ),
        ],
        filters=[PlanFilter(table="CrimeMajor", column="MajorDetail", operator="equals", value="Rape")],
        aggregation=PlanAggregation(
            function="count", column=PlanColumn(table="tblCADB_PCI", column="PID")
        ),
        distinct_on=[PlanColumn(table="tblCADB_PCI", column="PID")],
        location_type="fir_registration_location",
        person_role="accused",
        result_granularity="unique_person",
    )
    validate_plan(correct, retrieval, understanding=understanding)

    wrong = correct.model_copy(
        update={
            "joins": [
                PlanJoin(
                    from_table="tblCADB_PCI_MajorMinorHead",
                    to_table="tblCADB_PCI",
                    pairs=[JoinPair(from_column="PID", to_column="PID")],
                ),
                correct.joins[1],
            ]
        }
    )
    try:
        validate_plan(wrong, retrieval, understanding=understanding)
    except PlanValidationError:
        pass
    else:
        raise AssertionError("PID-only classification join was accepted")


def check_planner_table_augmentation_adds_personal_bridge() -> None:
    failing_tables = [
        "Gender",
        "tblCADB_Physical",
        "CrimeMajor",
        "District",
        "State",
        "tblCADB_PCI",
        "tblCADB_PCI_MajorMinorHead",
    ]
    retrieval = RetrievalResult(
        original_question=(
            "How many male and female accused were involved in robbery cases "
            "registered in Delhi in 2021?"
        ),
        tables=[RetrievedTable(name=name) for name in failing_tables],
    )

    expanded = augment_with_tables(retrieval, [])
    personal = [table for table in expanded.tables if table.name == "tblCADB_Personal"]
    assert len(personal) == 1, [table.name for table in expanded.tables]
    assert personal[0].is_bridge is True

    draft = PlanDraft(tables=failing_tables)
    selected = query_planner._selected_plan_tables(draft, expanded, [])
    assert "tblCADB_Personal" in selected, selected
    joins = query_planner._spanning_joins(expanded, selected)
    joined_pairs = {
        frozenset((join.from_table.lower(), join.to_table.lower()))
        for join in joins
    }
    assert frozenset(("tblcadb_pci", "tblcadb_personal")) in joined_pairs
    assert frozenset(("tblcadb_physical", "tblcadb_personal")) in joined_pairs


def check_enumerated_gender_filter_preserves_grouping() -> None:
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query=(
            "How many male and female accused were involved in robbery cases "
            "registered in Delhi in 2021?"
        ),
        intent="aggregate",
        filters=[
            RouterFilter(
                concept="gender", operator="in", values=["male", "female"]
            )
        ],
    )
    draft = PlanDraft(
        tables=["Gender"],
        group_by=[PlanColumn(table="Gender", column="GenderName")]
    )
    normalized = query_planner._normalise_plan_shape(draft, understanding)
    assert normalized.group_by == draft.group_by, normalized.group_by


CHECKS = [
    ("retrieval rejects bare array then validates object", check_retrieval_object_contract),
    ("multi-valued code join splits and compares as text", check_multivalue_join_splits_before_lookup),
    ("coded name filter uses lookup label after repair", check_planner_moves_name_filter_to_lookup_label),
    ("gender grouping binds to lookup label", check_grouped_gender_uses_gender_lookup),
    ("FIR year uses FIR_Year instead of DossierDate", check_fir_year_does_not_bind_to_dossier_date),
    ("ambiguous people/location scope requests clarification", check_ambiguous_person_and_location_scope_clarifies),
    ("follow-up does not inherit unrepeated filters", check_followup_does_not_inherit_unrepeated_gender),
    ("relevant key/index metadata is available", check_schema_index_metadata_is_available),
    ("case-child catalog links are composite", check_case_child_relationships_are_composite),
    ("spanning tree prefers specific case link", check_spanning_tree_prefers_case_link_over_person_hub),
    ("plan rejects PID-only child join", check_plan_rejects_pid_only_child_join),
    ("SQL validator rejects dropped case key", check_sql_validator_rejects_join_that_drops_case_key),
    ("FIR district cannot use present-address join", check_fir_district_cannot_use_present_address_join),
    ("FIR crime category uses case-level join", check_fir_crime_classification_uses_case_link),
    ("planner augmentation adds Personal PID bridge", check_planner_table_augmentation_adds_personal_bridge),
    ("enumerated gender filter preserves grouping", check_enumerated_gender_filter_preserves_grouping),
]


def main() -> int:
    failed = 0
    for name, check in CHECKS:
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - report regression clearly
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS  {name}")
    print(f"\n{len(CHECKS) - failed}/{len(CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
