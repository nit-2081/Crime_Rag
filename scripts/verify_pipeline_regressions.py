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
from app.sql import pipeline as sql_pipeline  # noqa: E402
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
from app.schemas.sql_models import (  # noqa: E402
    QueryResult,
    ResultSet,
    SQLStatement,
    SQLValidationError,
)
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
    single = _normalize_grouped_count(
        UnderstandOutput(
            query_type="new_question",
            resolved_query="how many female accused",
            intent="count",
        ),
        "How many female accused?",
    )
    assert single.person_role == "accused"
    assert any(
        item.concept == "gender" and item.value == "Female"
        for item in single.filters
    )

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
    physical_to_person = next(
        rel for rel in catalog.relationships
        if rel.from_table == "tblCADB_Physical"
        and rel.from_column == "PID"
        and rel.to_table == "tblCADB_Personal"
        and rel.to_column == "PID"
    )
    assert physical_to_person.source == "analyst"
    assert physical_to_person.confidence == 1.0
    physical_to_gender = next(
        rel for rel in catalog.relationships
        if rel.from_table == "tblCADB_Physical"
        and rel.from_column == "GenderCode"
        and rel.to_table == "Gender"
        and rel.to_column == "GenderCode"
    )
    assert physical_to_gender.source == "analyst"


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
    retrieval = augment_with_tables(retrieval, ["tblCADB_Personal"])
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
        tables=[
            "tblCADB_PCI",
            "tblCADB_Personal",
            "tblCADB_PCI_MajorMinorHead",
            "CrimeMajor",
        ],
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
            PlanJoin(
                from_table="tblCADB_PCI",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            ),
        ],
        filters=[PlanFilter(table="CrimeMajor", column="MajorDetail", operator="equals", value="Rape")],
        aggregation=PlanAggregation(
            function="count", column=PlanColumn(table="tblCADB_Personal", column="PID")
        ),
        distinct_on=[PlanColumn(table="tblCADB_Personal", column="PID")],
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
                correct.joins[2],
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
    join_context, selected = query_planner._plan_join_context(expanded, selected)
    assert "tblCADB_Personal" in selected, selected
    joins = query_planner._spanning_joins(join_context, selected)
    joined_pairs = {
        frozenset((join.from_table.lower(), join.to_table.lower()))
        for join in joins
    }
    assert frozenset(("tblcadb_pci", "tblcadb_personal")) in joined_pairs
    assert frozenset(("tblcadb_physical", "tblcadb_personal")) in joined_pairs


def check_modus_operandi_is_not_an_automatic_case_bridge() -> None:
    selected = ["tblCADB_PCI", "tblCADB_Personal", "CrimeMajor"]
    retrieval = RetrievalResult(
        original_question="count robbery cases for people",
        tables=[RetrievedTable(name=name) for name in selected],
    )
    expanded = augment_with_tables(retrieval, [])
    bridges = {
        table.name for table in expanded.tables if table.is_bridge
    }
    assert "tblCADB_PCI_MajorMinorHead" in bridges, bridges
    assert "tblCADB_ModusOperandi" not in bridges, bridges

    # If the question explicitly selects ModusOperandi, keep it as a selected
    # table rather than treating it as a forbidden bridge candidate.
    explicit = RetrievalResult(
        original_question="modus operandi crime types",
        tables=[
            *(RetrievedTable(name=name) for name in selected),
            RetrievedTable(name="tblCADB_ModusOperandi"),
        ],
    )
    expanded_explicit = augment_with_tables(explicit, [])
    assert any(
        table.name == "tblCADB_ModusOperandi" and not table.is_bridge
        for table in expanded_explicit.tables
    )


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


def check_male_female_accused_query_semantics() -> None:
    question = (
        "How many male and female accused were involved in robbery cases "
        "registered in Delhi in 2021?"
    )
    raw = UnderstandOutput(
        query_type="new_question",
        resolved_query=question,
        intent="count",
        filters=[
            RouterFilter(
                concept="gender",
                operator="equals",
                value="male",
                value_to="female",
            ),
            RouterFilter(concept="crime_type", value="robbery"),
            RouterFilter(concept="district", value="Delhi"),
            RouterFilter(concept="year", value="2021"),
        ],
        location_type="fir_registration_location",
        date_type="fir_registration_date",
        result_granularity="unique_person",
    )
    understanding = _normalize_grouped_count(raw, question)
    assert understanding.intent == "aggregate"
    assert understanding.group_by == ["gender"]
    assert understanding.person_role == "accused"
    assert understanding.result_granularity == "unique_person"
    assert not any(item.concept.lower() == "gender" for item in understanding.filters)
    place_bindings = query_planner._place_bindings(understanding)
    place_draft = query_planner._normalise_dimensions(
        PlanDraft(tables=["State", "District"], filters=[]),
        understanding,
        place_bindings,
    )
    assert any(
        item.table == "State"
        and item.column == "State_Name"
        and item.value == "Delhi"
        for item in place_draft.filters
    ), place_draft.filters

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
    assert "tblCADB_ModusOperandi" not in names
    joins = query_planner._spanning_joins(
        retrieval, names, preserve_gender_rows=True
    )
    plan = QueryPlan(
        original_question=question,
        resolved_query=question,
        intent="aggregate",
        tables=names,
        joins=joins,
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
    assert not any(
        item.table == "tblCADB_PCI" and item.column == "StatusAccusedCode"
        for item in plan.filters
    )
    stray_projection = PlanDraft(
        tables=names,
        columns=[PlanColumn(table="tblCADB_PCI", column="SNo")],
        group_by=[PlanColumn(table="Gender", column="GenderName")],
        aggregation=PlanAggregation(
            function="count",
            column=PlanColumn(table="tblCADB_Personal", column="PID"),
        ),
    )
    normalized_projection = query_planner._normalise_aggregate_columns(
        stray_projection
    )
    assert normalized_projection.columns == []

    invalid_projection = plan.model_copy(
        update={"columns": [PlanColumn(table="tblCADB_PCI", column="SNo")]}
    )
    try:
        validate_plan(invalid_projection, retrieval, understanding=understanding)
    except PlanValidationError:
        pass
    else:
        raise AssertionError("ungrouped PCI.SNo passed an aggregate plan")

    sql = """
    SELECT TOP (201) [g].[GenderName] AS [GenderName],
           COUNT(DISTINCT [person].[PID]) AS [count]
    FROM [dbo].[tblCADB_PCI] AS [pci]
    JOIN [dbo].[tblCADB_PCI_MajorMinorHead] AS [mm]
      ON [mm].[PID] = [pci].[PID] AND [mm].[PCI_SNo] = [pci].[SNo]
    JOIN [dbo].[tblCADB_Personal] AS [person]
      ON [person].[PID] = [pci].[PID]
    LEFT JOIN [dbo].[tblCADB_Physical] AS [physical]
      ON [physical].[PID] = [person].[PID]
    LEFT JOIN [dbo].[Gender] AS [g]
      ON [g].[GenderCode] = [physical].[GenderCode]
    JOIN [dbo].[State] AS [st]
      ON [st].[State_Code] = [pci].[FIR_State]
    JOIN [dbo].[CrimeMajor] AS [cm]
      ON [cm].[MajorCode] = [mm].[MajorCode]
    WHERE [cm].[MajorDetail] = ?
      AND [st].[State_Name] = ?
      AND [pci].[FIR_Year] = ?
    GROUP BY [g].[GenderName]
    """
    statement = SQLStatement(
        label="result",
        sql=sql,
        params=["Robbery", "Delhi", 2021],
        row_cap=200,
    )
    validate_sql(statement, plan)
    built = build_sql(plan)[0]
    assert "COUNT(DISTINCT [tblCADB_Personal].[PID])" in built.sql
    assert "LEFT JOIN [dbo].[tblCADB_Physical]" in built.sql
    assert "LEFT JOIN [dbo].[Gender]" in built.sql
    validate_sql(built, plan)

    bad_count = statement.model_copy(
        update={
            "sql": sql.replace(
                "COUNT(DISTINCT [person].[PID])", "COUNT([person].[PID])"
            )
        }
    )
    try:
        validate_sql(bad_count, plan)
    except SQLValidationError:
        pass
    else:
        raise AssertionError("non-distinct accused count passed semantic SQL validation")

    duplicate_alias = statement.model_copy(
        update={
            "sql": sql.replace(
                "AS [GenderName]", "AS [result]"
            ).replace("AS [count]", "AS [result]")
        }
    )
    try:
        validate_sql(duplicate_alias, plan)
    except SQLValidationError:
        pass
    else:
        raise AssertionError("duplicate SQL result aliases were accepted")

    missing_group_output = statement.model_copy(
        update={
            "sql": sql.replace(
                "SELECT TOP (201) [g].[GenderName] AS [GenderName],",
                "SELECT TOP (201)",
            )
        }
    )
    try:
        validate_sql(missing_group_output, plan)
    except SQLValidationError:
        pass
    else:
        raise AssertionError("SQL omitted the planned gender output column")

    district_retrieval = augment_with_tables(retrieval, ["District"])
    district_names = [*names, "District"]
    wrong_location = plan.model_copy(
        update={
            "tables": district_names,
            "joins": query_planner._spanning_joins(
                district_retrieval,
                district_names,
                preserve_gender_rows=True,
            ),
            "filters": [
                PlanFilter(
                    table="District",
                    column="District_Name",
                    operator="equals",
                    value="Delhi",
                )
                if item.table == "State"
                else item
                for item in plan.filters
            ],
        }
    )
    try:
        validate_plan(
            wrong_location, district_retrieval, understanding=understanding
        )
    except PlanValidationError:
        pass
    else:
        raise AssertionError("Delhi was accepted as a District filter")

    optional_gender_pairs = {
        frozenset(("tblcadb_personal", "tblcadb_physical")),
        frozenset(("tblcadb_physical", "gender")),
    }
    bad_gender_joins = plan.model_copy(
        update={
            "joins": [
                join.model_copy(update={"join_type": "inner"})
                if frozenset((join.from_table.lower(), join.to_table.lower()))
                in optional_gender_pairs
                else join
                for join in plan.joins
            ]
        }
    )
    try:
        validate_plan(bad_gender_joins, retrieval, understanding=understanding)
    except PlanValidationError:
        pass
    else:
        raise AssertionError("inner gender joins silently excluded missing records")

    accused_understanding = understanding.model_copy(
        update={"intent": "count", "group_by": []}
    )
    no_person_master = plan.model_copy(
        update={
            "tables": [
                name for name in plan.tables
                if name.lower() not in {
                    "tblcadb_personal",
                    "tblcadb_physical",
                    "gender",
                }
            ],
            "joins": [
                join for join in plan.joins
                if not (
                    {"tblcadb_personal", "tblcadb_physical", "gender"}
                    & {join.from_table.lower(), join.to_table.lower()}
                )
            ],
            "group_by": [],
            "aggregation": PlanAggregation(
                function="count",
                column=PlanColumn(table="tblCADB_PCI", column="PID"),
            ),
            "distinct_on": [PlanColumn(table="tblCADB_PCI", column="PID")],
        }
    )
    try:
        validate_plan(no_person_master, retrieval, understanding=accused_understanding)
    except PlanValidationError:
        pass
    else:
        raise AssertionError("accused count without Personal master was accepted")

    involvement_draft = PlanDraft(
        tables=["tblCADB_PCI"],
        aggregation=PlanAggregation(function="count"),
    )
    involvement_understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="count person-FIR involvements",
        intent="count",
        result_granularity="person_fir",
    )
    involvement = query_planner._normalise_result_grain(
        involvement_draft, involvement_understanding, ["tblCADB_PCI"]
    )
    assert {
        (item.table, item.column) for item in involvement.distinct_on
    } == {("tblCADB_PCI", "PID"), ("tblCADB_PCI", "SNo")}


def check_zero_result_diagnostics_isolate_a_filter_safely() -> None:
    plan = QueryPlan(
        original_question="find the person",
        resolved_query="find the person",
        intent="count",
        tables=["tblCADB_Personal"],
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="FullName",
                operator="equals",
                value="Example Name",
            )
        ],
        aggregation=PlanAggregation(function="count"),
    )
    simulated_probe = QueryResult(
        result_sets=[
            ResultSet(
                label="result",
                columns=[],
                rows=[{"PID": 1}],
                row_count=1,
            )
        ]
    )
    with patch.object(
        sql_pipeline, "execute_statements", return_value=simulated_probe
    ):
        diagnostics = sql_pipeline._diagnose_empty_result(plan, get_catalog())
    assert len(diagnostics) == 1, diagnostics
    assert "tblCADB_Personal.FullName" in diagnostics[0]
    assert "Rows appear when filter" in diagnostics[0]

    join_plan = QueryPlan(
        original_question="diagnostic",
        resolved_query="diagnostic",
        intent="count",
        tables=["tblCADB_Physical", "tblCADB_Personal"],
        joins=[
            PlanJoin(
                from_table="tblCADB_Physical",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            )
        ],
    )
    unmatched = QueryResult(
        result_sets=[
            ResultSet(
                label="diagnostic",
                columns=[],
                rows=[{"unmatched": 3}],
                row_count=1,
            )
        ]
    )
    with patch.object(sql_pipeline, "execute_statements", return_value=unmatched):
        join_diagnostics = sql_pipeline._diagnose_join_coverage(
            join_plan, get_catalog()
        )
    assert join_diagnostics and "3 source rows" in join_diagnostics[0]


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
    ("ModusOperandi is not an automatic bridge", check_modus_operandi_is_not_an_automatic_case_bridge),
    ("enumerated gender filter preserves grouping", check_enumerated_gender_filter_preserves_grouping),
    ("male/female accused question passes semantic checks", check_male_female_accused_query_semantics),
    ("zero-result diagnostic safely isolates filters", check_zero_result_diagnostics_isolate_a_filter_safely),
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
