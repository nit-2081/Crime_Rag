"""Query planner agent (Phase 4).

Binds the interpreted question to real schema objects: columns, filters,
grouping and aggregation. Table names are an enum of the retrieved tables, so
decoding cannot name a table retrieval never offered.

Joins are not asked of the model. Retrieval already fixed the table set and
every relationship between those tables, so the joins that connect them are a
spanning tree over known edges, computed in ``_spanning_joins``. This is the one
part of a plan the 4B model reliably got wrong, and it is deterministic anyway.

Validation is deterministic and separate (``app.planning.plan_validator``). The
planner gets exactly one repair attempt when validation fails: the model is shown
its own plan and the error, then asked to correct it. A second failure raises -
there is no fallback plan.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

from pydantic import Field, create_model

from app.knowledge.knowledge_retriever import (
    augment_with_lookups,
    augment_with_tables,
    complete_bridges,
)
from app.knowledge.place_resolver import PlaceBinding, resolve_place
from app.knowledge.schema_catalog import CatalogTable, get_catalog
from app.llm.provider_manager import get_manager
from app.planning.plan_validator import filter_matches_interpretation, validate_plan
from app.prompts.planner_prompt import build_messages
from app.schemas.agent_models import PlanDraft
from app.schemas.query_models import (
    JoinPair,
    PlanAggregation,
    PlanColumn,
    PlanFilter,
    PlanJoin,
    PlanOrder,
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    UnderstandOutput,
)

logger = logging.getLogger("app.agents.query_planner")

DEFAULT_MAX_TOKENS = 1600

_LOCATION_CONCEPT_TERMS = (
    "district",
    "state",
    "location",
    "place",
    "city",
    "region",
)
_STATE_LABEL = ("State", "State_Name")
_DISTRICT_LABEL = ("District", "District_Name")


def _is_crime_type_concept(concept: str) -> bool:
    """True for a crime classification, false for occurrence-location types."""
    text = concept.strip().lower()
    if "occurrence" in text:
        return False
    return any(term in text for term in ("crime", "offence", "offense"))


def _place_bindings(understanding: UnderstandOutput) -> dict[str, PlaceBinding]:
    """Resolve typed place values to the master table that actually stores them.

    "Delhi" is a state in this database while the only matching district is
    "New Delhi", so binding the name by its interpreted concept would filter a
    district that does not exist and silently return no rows.
    """
    if understanding.location_type != "fir_registration_location":
        return {}

    bindings: dict[str, PlaceBinding] = {}
    for item in understanding.filters:
        concept = item.concept.strip().lower()
        if not any(term in concept for term in _LOCATION_CONCEPT_TERMS):
            continue
        for value in (item.value, *item.values):
            if not value:
                continue
            binding = resolve_place(value)
            if binding is not None:
                bindings[value.strip().casefold()] = binding
    return bindings


def _filter_place_binding(
    item, bindings: dict[str, PlaceBinding]
) -> PlaceBinding | None:
    """The resolved place for a filter, whether it is a Router or Plan filter."""
    if not bindings:
        return None
    for value in (item.value, *item.values):
        if not value:
            continue
        binding = bindings.get(value.strip().casefold())
        if binding is not None:
            return binding
    return None


def _lookup_by_table_name(item: PlanFilter) -> PlanFilter | None:
    """Rebind a filter whose column is really a lookup table name.

    Small models write ``tblCADB_PCI.CrimeMajor`` when the classification lives
    on ``CrimeMajor.MajorDetail``. The readable label is resolved through the
    relationship that feeds the lookup.
    """
    catalog = get_catalog()
    table = catalog.get_table(item.table)
    if table is None or table.get_column(item.column) is not None:
        return None

    lookup = catalog.get_table(item.column)
    if lookup is None or not lookup.is_lookup:
        return None

    for relation in catalog.relationships:
        if relation.to_table.lower() != lookup.name.lower():
            continue
        resolved = catalog.lookup_for_column(
            relation.from_table, relation.from_column
        )
        if resolved is None or resolved[0].lower() != lookup.name.lower():
            continue
        return PlanFilter(
            table=lookup.name,
            column=resolved[2],
            operator=item.operator,
            value=item.value,
            value_to=item.value_to,
            values=item.values,
        )
    return None


def _draft_model(tables: list[CatalogTable], understanding: UnderstandOutput):
    """PlanDraft with every table reference constrained to the retrieved names.

    Constraining only the top-level ``tables`` list still lets the model write a
    join or filter against a table it never selected. Constraining the nested
    models too means decoding cannot produce a foreign table name anywhere in
    the plan.

    The interpretation also constrains the shape: a list query cannot carry an
    aggregation, a counted query must, and a grouped query must have at least
    one group_by column. The decision itself was made by the understanding step;
    the schema only stops the planner from contradicting it.
    """
    names = tuple(table.name for table in tables)
    table_name = Literal.__getitem__(names)

    column = create_model(
        "PlanColumnDraft", __base__=PlanColumn, table=(table_name, ...)
    )
    filter_ = create_model(
        "PlanFilterDraft", __base__=PlanFilter, table=(table_name, ...)
    )
    order = create_model(
        "PlanOrderDraft", __base__=PlanOrder, column=(column, ...)
    )
    aggregation = create_model(
        "PlanAggregationDraft",
        __base__=PlanAggregation,
        column=(column | None, None),
    )

    if understanding.intent == "retrieve":
        aggregation_field = (None, None)
    else:
        aggregation_field = (aggregation, ...)

    if understanding.intent == "aggregate" and understanding.group_by:
        group_by_field = (
            list[column],
            Field(default_factory=list, min_length=1),
        )
    else:
        group_by_field = (list[column], Field(default_factory=list))

    if understanding.intent == "retrieve":
        columns_field = (
            list[column],
            Field(default_factory=list, min_length=1),
        )
    else:
        columns_field = (list[column], Field(default_factory=list))

    return create_model(
        "PlanDraft",
        __base__=PlanDraft,
        tables=(
            list[table_name],
            Field(
                default_factory=lambda: list(names),
                description="Tables needed, copied from the catalog block.",
            ),
        ),
        columns=columns_field,
        joins=(list[PlanJoin], Field(default_factory=list)),
        filters=(list[filter_], Field(default_factory=list)),
        group_by=group_by_field,
        order_by=(list[order], Field(default_factory=list)),
        distinct_on=(list[column], Field(default_factory=list)),
        aggregation=aggregation_field,
        primary_entity=(table_name | None, None),
    )


def _call(messages, model) -> PlanDraft:
    return get_manager().complete_structured(
        messages,
        model,
        agent="planner",
        temperature=0.0,
        max_tokens=DEFAULT_MAX_TOKENS,
    )


_NUMERIC_TYPES = {
    "bigint",
    "int",
    "smallint",
    "tinyint",
    "bit",
    "decimal",
    "numeric",
    "money",
    "smallmoney",
    "float",
    "real",
}


def _is_numeric_text(value: str) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def _lookup_for_name_filter(item: PlanFilter) -> tuple[str, str] | None:
    """Return the readable lookup table/label for a name placed on a code."""
    if item.lookup_table:
        return None
    catalog = get_catalog()
    table = catalog.get_table(item.table)
    column = table.get_column(item.column) if table else None
    if column is None:
        return None
    base = column.data_type.split("(")[0].strip().lower()
    if base not in _NUMERIC_TYPES or item.operator in {"is_null", "is_not_null"}:
        return None
    values = item.values or [value for value in (item.value, item.value_to) if value]
    if not any(value and not _is_numeric_text(value) for value in values):
        return None
    lookup = catalog.lookup_for_column(table.name, column.name)
    return (lookup[0], lookup[2]) if lookup else None


def _lookup_dimension_for_concept(
    concept: str,
    location_type: str | None = None,
) -> tuple[str, str, str] | None:
    """Resolve a grouped concept to its source table and readable lookup label."""
    catalog = get_catalog()
    concept_l = concept.strip().lower()
    if _is_crime_type_concept(concept_l):
        if "minor" in concept_l:
            return "tblCADB_PCI_MajorMinorHead", "CrimeMinor", "MinorDetail"
        return "tblCADB_PCI_MajorMinorHead", "CrimeMajor", "MajorDetail"
    semantic_source: tuple[str, str] | None = None
    if location_type == "fir_registration_location":
        if "district" in concept_l:
            semantic_source = ("tblCADB_PCI", "FIR_District")
        elif "state" in concept_l:
            semantic_source = ("tblCADB_PCI", "FIR_State")
        elif "police station" in concept_l or concept_l == "station":
            semantic_source = ("tblCADB_PCI", "FIR_PS")
    elif location_type == "present_residence":
        if "district" in concept_l:
            semantic_source = ("tblCADB_Personal", "PresentDistrictCode")
        elif "state" in concept_l:
            semantic_source = ("tblCADB_Personal", "PresentStateCode")
        elif "police station" in concept_l or concept_l == "station":
            semantic_source = ("tblCADB_Personal", "PresentPSCode")
    elif location_type == "permanent_residence":
        if "district" in concept_l:
            semantic_source = ("tblCADB_Personal", "PermanentDistrictCode")
        elif "state" in concept_l:
            semantic_source = ("tblCADB_Personal", "PermanentStateCode")
        elif "police station" in concept_l or concept_l == "station":
            semantic_source = ("tblCADB_Personal", "PermanentPSCode")
    if semantic_source is not None:
        source = catalog.get_table(semantic_source[0])
        if source is not None:
            resolved = catalog.lookup_for_column(source.name, semantic_source[1])
            if resolved is not None:
                return source.name, resolved[0], resolved[2]

    lookups = [
        table
        for table in catalog.lookup_tables
        if concept_l == table.name.lower()
        or concept_l in table.description.lower()
        or any(concept_l in alias.lower() for alias in table.aliases)
    ]
    if len(lookups) != 1:
        return None
    lookup = lookups[0]

    sources: dict[str, tuple[str, str, str]] = {}
    for relation in catalog.relationships:
        if relation.to_table.lower() != lookup.name.lower():
            continue
        source = catalog.get_table(relation.from_table)
        source_column = source.get_column(relation.from_column) if source else None
        if source is None or source_column is None:
            continue
        searchable = (
            source.description + " " + source_column.name + " "
            + source_column.description
        ).lower()
        if concept_l not in searchable:
            continue
        resolved = catalog.lookup_for_column(source.name, source_column.name)
        if resolved is not None and resolved[0].lower() == lookup.name.lower():
            sources[source.name.lower()] = (source.name, resolved[0], resolved[2])
    return next(iter(sources.values())) if len(sources) == 1 else None


def _normalise_group_by(draft: PlanDraft, understanding: UnderstandOutput) -> PlanDraft:
    """Group coded dimensions by their human-readable lookup label."""
    if len(understanding.group_by) != len(draft.group_by):
        return draft
    catalog = get_catalog()
    corrected = []
    changed = False
    for concept, item in zip(understanding.group_by, draft.group_by):
        dimension = _lookup_dimension_for_concept(concept, understanding.location_type)
        if dimension is None:
            corrected.append(item)
            continue
        _, lookup_name, label_name = dimension
        source_table = catalog.get_table(item.table)
        source_column = source_table.get_column(item.column) if source_table else None
        lookup = (
            catalog.lookup_for_column(source_table.name, source_column.name)
            if source_table and source_column
            else None
        )
        if (
            source_column is None
            or item.table.lower() == lookup_name.lower()
            or (lookup is not None and lookup[0].lower() == lookup_name.lower())
        ):
            corrected.append(PlanColumn(table=lookup_name, column=label_name))
            changed = True
        else:
            corrected.append(item)
    return draft.model_copy(update={"group_by": corrected}) if changed else draft


def _year_filter(item: PlanFilter) -> tuple[str, str, str | None] | None:
    """Recognize year-only or full-calendar-year filter values."""
    def year(value: str | None) -> str | None:
        return value if value and re.fullmatch(r"(?:19|20)\d{2}", value.strip()) else None

    first, second = year(item.value), year(item.value_to)
    if item.operator == "between" and first and second:
        return "between", first, second
    if item.operator == "between" and item.value and item.value_to:
        start = re.fullmatch(r"((?:19|20)\d{2})-01-01", item.value.strip())
        end = re.fullmatch(r"((?:19|20)\d{2})-12-31", item.value_to.strip())
        if start and end and start.group(1) == end.group(1):
            return "equals", start.group(1), None
    if item.operator in {"in", "not_in"} and item.values and all(year(v) for v in item.values):
        return item.operator, ",".join(item.values), None
    single = year(item.value)
    if single and item.operator in {"equals", "in", "not_in"}:
        return item.operator, single, None
    return None


def _normalise_fir_date_filters(
    draft: PlanDraft, understanding: UnderstandOutput
) -> PlanDraft:
    """Bind FIR date/year concepts to FIR_Date or FIR_Year, never DossierDate."""
    if understanding.date_type != "fir_registration_date":
        return draft
    date_requested = any(
        "date" in item.concept.lower() or "year" in item.concept.lower()
        for item in understanding.filters
    )
    if not date_requested:
        return draft

    catalog = get_catalog()
    corrected = []
    changed = False
    for item in draft.filters:
        table = catalog.get_table(item.table)
        column = table.get_column(item.column) if table else None
        name = column.name.lower() if column else item.column.lower()
        if "date" not in name and "year" not in name:
            corrected.append(item)
            continue

        year_filter = _year_filter(item)
        if year_filter is not None:
            operator, value, value_to = year_filter
            if operator in {"in", "not_in"}:
                values = value.split(",")
                value = None
            else:
                values = []
            corrected.append(
                PlanFilter(
                    table="tblCADB_PCI",
                    column="FIR_Year",
                    operator=operator,
                    value=value,
                    value_to=value_to,
                    values=values,
                )
            )
        else:
            corrected.append(
                PlanFilter(
                    table="tblCADB_PCI",
                    column="FIR_Date",
                    operator=item.operator,
                    value=item.value,
                    value_to=item.value_to,
                    values=item.values,
                )
            )
        changed = True
    return draft.model_copy(update={"filters": corrected}) if changed else draft


def _normalise_dimension_filters(
    draft: PlanDraft,
    understanding: UnderstandOutput,
    place_bindings: dict[str, PlaceBinding] | None = None,
) -> PlanDraft:
    """Bind a filter on an unavailable coded field to its known dimension."""
    catalog = get_catalog()
    bindings = place_bindings or {}
    corrected = []
    changed = False
    for item in draft.filters:
        binding = _filter_place_binding(item, bindings)
        if binding is not None:
            table_name, column_name = (
                _STATE_LABEL if binding.level == "state" else _DISTRICT_LABEL
            )
            if (
                item.table.lower() != table_name.lower()
                or item.column.lower() != column_name.lower()
            ):
                corrected.append(
                    PlanFilter(
                        table=table_name,
                        column=column_name,
                        operator=item.operator,
                        value=item.value,
                        value_to=item.value_to,
                        values=item.values,
                    )
                )
                changed = True
                continue

        interpreted_matches = [
            interpreted
            for interpreted in understanding.filters
            if filter_matches_interpretation(item, interpreted)
        ]
        if len(interpreted_matches) == 1:
            dimension = _lookup_dimension_for_concept(
                interpreted_matches[0].concept, understanding.location_type
            )
            if dimension is not None:
                _source, lookup_table, label_column = dimension
                if item.table.lower() != lookup_table.lower() or item.column.lower() != label_column.lower():
                    corrected.append(
                        PlanFilter(
                            table=lookup_table,
                            column=label_column,
                            operator=item.operator,
                            value=item.value,
                            value_to=item.value_to,
                            values=item.values,
                        )
                    )
                    changed = True
                    continue

        rebound = _lookup_by_table_name(item)
        if rebound is not None:
            corrected.append(rebound)
            changed = True
            continue

        if (
            item.lookup_table
            and item.lookup_code_column
            and item.lookup_label_column
        ):
            corrected.append(
                PlanFilter(
                    table=item.lookup_table,
                    column=item.lookup_label_column,
                    operator=item.operator,
                    value=item.value,
                    value_to=item.value_to,
                    values=item.values,
                )
            )
            changed = True
            continue
        lookup = _lookup_for_name_filter(item)
        if lookup is not None:
            lookup_table, label_column = lookup
            corrected.append(
                PlanFilter(
                    table=lookup_table,
                    column=label_column,
                    operator=item.operator,
                    value=item.value,
                    value_to=item.value_to,
                    values=item.values,
                )
            )
            changed = True
            continue

        table = catalog.get_table(item.table)
        if table is not None and table.get_column(item.column) is not None:
            corrected.append(item)
            continue

        concepts = [
            interpreted.concept
            for interpreted in understanding.filters
            if interpreted.concept.lower() in item.column.lower()
        ]
        dimensions = [
            _lookup_dimension_for_concept(concept, understanding.location_type)
            for concept in concepts
        ]
        dimensions = [dimension for dimension in dimensions if dimension is not None]
        if len(dimensions) == 1:
            _, lookup_table, label_column = dimensions[0]
            corrected.append(
                PlanFilter(
                    table=lookup_table,
                    column=label_column,
                    operator=item.operator,
                    value=item.value,
                    value_to=item.value_to,
                    values=item.values,
                )
            )
            changed = True
        else:
            corrected.append(item)
    return draft.model_copy(update={"filters": corrected}) if changed else draft


def _ensure_resolved_place_filters(
    draft: PlanDraft,
    understanding: UnderstandOutput,
    bindings: dict[str, PlaceBinding],
) -> PlanDraft:
    """Make live State/District resolution authoritative over a missing/wrong draft filter."""
    if not bindings:
        return draft

    filters = list(draft.filters)
    changed = False
    geographic_tables = {
        "state",
        "district",
        "tblcadb_pci",
        "tblcadb_personal",
        "ps",
    }
    for interpreted in understanding.filters:
        concept = interpreted.concept.strip().lower()
        if not any(term in concept for term in _LOCATION_CONCEPT_TERMS):
            continue

        source_values = list(interpreted.values)
        if not source_values:
            source_values = [
                value
                for value in (interpreted.value, interpreted.value_to)
                if value
            ]
        grouped: dict[tuple[str, str], list[str]] = {}
        raw_values_by_dimension: dict[tuple[str, str], set[str]] = {}
        for value in source_values:
            binding = bindings.get(value.strip().casefold())
            if binding is None:
                continue
            table, column = (
                _STATE_LABEL if binding.level == "state" else _DISTRICT_LABEL
            )
            key = (table, column)
            grouped.setdefault(key, []).append(binding.name)
            raw_values_by_dimension.setdefault(key, set()).add(
                value.strip().casefold()
            )

        for (table, column), values in grouped.items():
            canonical_values = list(dict.fromkeys(values))
            operator = "in" if len(canonical_values) > 1 else "equals"
            expected = PlanFilter(
                table=table,
                column=column,
                operator=operator,
                value=canonical_values[0] if operator == "equals" else None,
                values=canonical_values if operator == "in" else [],
            )
            matching = next(
                (
                    item
                    for item in filters
                    if item.table.lower() == table.lower()
                    and item.column.lower() == column.lower()
                    and {
                        value.strip().casefold()
                        for value in (
                            item.value,
                            item.value_to,
                            *item.values,
                        )
                        if value
                    }
                    == {value.casefold() for value in canonical_values}
                ),
                None,
            )
            if matching is not None and matching.operator == expected.operator:
                continue

            raw_keys = raw_values_by_dimension[(table, column)]
            filters = [
                item
                for item in filters
                if not (
                    item.table.lower() in geographic_tables
                    and raw_keys
                    & {
                        value.strip().casefold()
                        for value in (item.value, item.value_to, *item.values)
                        if value
                    }
                )
            ]
            filters.append(expected)
            changed = True

    return draft.model_copy(update={"filters": filters}) if changed else draft


def _normalise_dimensions(
    draft: PlanDraft,
    understanding: UnderstandOutput,
    place_bindings: dict[str, PlaceBinding] | None = None,
) -> PlanDraft:
    draft = _normalise_fir_date_filters(draft, understanding)
    draft = _normalise_dimension_filters(draft, understanding, place_bindings)
    draft = _ensure_resolved_place_filters(
        draft, understanding, place_bindings or {}
    )
    return _normalise_group_by(draft, understanding)


def _enumerated_filter_dimensions(
    understanding: UnderstandOutput,
) -> set[tuple[str, str]]:
    """Lookup (table, label column) pairs an interpreted filter enumerates.

    "How many male and female accused..." is written as one gender filter with
    two values, not as a "per X" grouping phrase, so the understanding step
    leaves ``group_by`` empty. A grouping the planner adds on one of these
    dimensions is what the question asked for and must survive normalisation.
    """
    values_by_dimension: dict[tuple[str, str], set[str]] = {}
    for item in understanding.filters:
        dimension = _lookup_dimension_for_concept(
            item.concept, understanding.location_type
        )
        if dimension is None:
            continue
        key = (dimension[1].lower(), dimension[2].lower())
        values = values_by_dimension.setdefault(key, set())
        values.update(value.strip().casefold() for value in item.values if value.strip())
        if item.value and item.value.strip():
            values.add(item.value.strip().casefold())
    return {dimension for dimension, values in values_by_dimension.items() if len(values) >= 2}


def _normalise_plan_shape(
    draft: PlanDraft, understanding: UnderstandOutput
) -> PlanDraft:
    """Remove planner fields that directly contradict the interpreted request."""
    updates = {}
    if not understanding.filters and draft.filters:
        logger.warning("Dropping planner-added filters absent from understanding")
        updates["filters"] = []
    elif understanding.filters and draft.filters:
        unmatched = list(understanding.filters)
        aligned = []
        for item in draft.filters:
            match = next(
                (
                    index for index, interpreted in enumerate(unmatched)
                    if filter_matches_interpretation(item, interpreted)
                ),
                None,
            )
            if match is None:
                logger.warning(
                    "Dropping planner filter %s.%s not present in the interpretation",
                    item.table,
                    item.column,
                )
                continue
            aligned.append(item)
            unmatched.pop(match)
        if len(aligned) != len(draft.filters):
            updates["filters"] = aligned
    if not understanding.group_by and draft.group_by:
        enumerated = _enumerated_filter_dimensions(understanding)
        kept = [
            column
            for column in draft.group_by
            if (column.table.lower(), column.column.lower()) in enumerated
        ]
        if len(kept) != len(draft.group_by):
            logger.warning(
                "Dropping planner-added grouping absent from understanding"
            )
        updates["group_by"] = kept
    if draft.limit != understanding.limit:
        logger.warning(
            "Normalizing planner limit %s to interpreted limit %s",
            draft.limit,
            understanding.limit,
        )
        updates["limit"] = understanding.limit
    return draft.model_copy(update=updates) if updates else draft


def _normalise_result_grain(
    draft: PlanDraft,
    understanding: UnderstandOutput,
    available_tables: list[str],
) -> PlanDraft:
    """Stamp distinct keys only when understanding explicitly defines the grain."""
    if draft.aggregation is None or draft.aggregation.function != "count":
        return draft
    catalog = get_catalog()
    names = {name.lower() for name in available_tables}
    distinct_on = list(draft.distinct_on)
    aggregation = draft.aggregation

    if understanding.result_granularity == "unique_person":
        entity_table = next(
            (name for name in ("tblCADB_Personal", "tblCADB_PCI") if name.lower() in names),
            None,
        )
        if entity_table is None:
            entity_table = next(
                (
                    name for name in available_tables
                    if (catalog.get_table(name) is not None)
                    and catalog.get_table(name).get_column("PID") is not None
                ),
                None,
            )
        if entity_table is not None:
            key = PlanColumn(table=entity_table, column="PID")
            if not any(_column_key(key) == _column_key(item) for item in distinct_on):
                distinct_on.append(key)
            aggregation = PlanAggregation(function="count", column=key)

    elif understanding.result_granularity in {"fir", "person_fir"} and "tblcadb_pci" in names:
        keys = [
            PlanColumn(table="tblCADB_PCI", column="PID"),
            PlanColumn(table="tblCADB_PCI", column="SNo"),
        ]
        for key in keys:
            if not any(_column_key(key) == _column_key(item) for item in distinct_on):
                distinct_on.append(key)
        aggregation = PlanAggregation(function="count", column=keys[0])
    else:
        return draft

    return draft.model_copy(
        update={"aggregation": aggregation, "distinct_on": distinct_on}
    )


def _normalise_aggregate_columns(draft: PlanDraft) -> PlanDraft:
    """Keep only output columns that are grouped or aggregated."""
    if draft.aggregation is None or not draft.columns:
        return draft
    allowed = {_column_key(column) for column in draft.group_by}
    if draft.aggregation.column is not None:
        allowed.add(_column_key(draft.aggregation.column))
    columns = [
        column for column in draft.columns if _column_key(column) in allowed
    ]
    if len(columns) == len(draft.columns):
        return draft
    removed = [
        f"{column.table}.{column.column}"
        for column in draft.columns
        if _column_key(column) not in allowed
    ]
    logger.warning(
        "Dropping aggregate projection columns that are neither grouped nor "
        "aggregated: %s",
        ", ".join(removed),
    )
    return draft.model_copy(update={"columns": columns})


def _column_key(column: PlanColumn) -> tuple[str, str]:
    return column.table.lower(), column.column.lower()


def _required_semantic_tables(
    understanding: UnderstandOutput,
    place_bindings: dict[str, PlaceBinding] | None = None,
) -> list[str]:
    """Add only the verified tables required by interpreted concepts."""
    concepts = {item.concept.strip().lower() for item in understanding.filters}
    concepts.update(item.strip().lower() for item in understanding.group_by)
    required: list[str] = []

    def add(*names: str) -> None:
        for name in names:
            if name not in required:
                required.append(name)

    query = understanding.resolved_query.lower()
    case_question = any(term in query for term in ("case", "fir"))
    person_question = any(
        term in query for term in ("person", "people", "accused", "victim", "complainant")
    )
    if case_question and (
        understanding.result_granularity in {"unique_person", "fir", "person_fir"}
        or understanding.intent == "retrieve"
    ):
        add("tblCADB_PCI")
    if (
        understanding.person_role == "accused"
        and understanding.result_granularity == "unique_person"
    ):
        # Personal is the schema's accused/criminal person master. PCI supplies
        # case facts; its StatusAccusedCode is a case status, not a role flag.
        add("tblCADB_Personal")
    if understanding.intent == "retrieve" and case_question and person_question:
        add("tblCADB_Personal", "tblCADB_PCI")

    if understanding.location_type == "fir_registration_location":
        add("tblCADB_PCI")
        levels = {binding.level for binding in (place_bindings or {}).values()}
        if "district" in levels:
            add("District", "State")
        elif "state" in levels:
            add("State")
        else:
            # No resolvable place name: fall back to the interpreted concepts.
            if any("district" in concept for concept in concepts):
                add("District", "State")
            if any("state" in concept for concept in concepts):
                add("State")
        if any("police station" in concept or concept == "station" for concept in concepts):
            add("PS", "District", "State")
    elif understanding.location_type in {"present_residence", "permanent_residence"}:
        add("tblCADB_Personal")
        if any("district" in concept for concept in concepts):
            add("District", "State")
        if any("police station" in concept or concept == "station" for concept in concepts):
            add("PS", "District", "State")

    for filter_item in understanding.filters:
        if _filter_place_binding(filter_item, place_bindings or {}):
            # The place resolved to a real master; do not also add the
            # concept's default dimension (a state must not pull in District).
            continue
        dimension = _lookup_dimension_for_concept(
            filter_item.concept, understanding.location_type
        )
        if dimension is not None:
            add(dimension[0], dimension[1])

    if understanding.date_type == "fir_registration_date" or understanding.result_granularity in {"fir", "person_fir"}:
        add("tblCADB_PCI")

    if any(_is_crime_type_concept(concept) for concept in concepts):
        add("tblCADB_PCI", "tblCADB_PCI_MajorMinorHead", "CrimeMajor")
    return required


def _augment_dimension_tables(
    retrieval: RetrievalResult, draft: PlanDraft
) -> RetrievalResult:
    """Ensure lookup tables introduced by deterministic binding are retrieved."""
    existing = {table.name.lower() for table in retrieval.tables}
    needed = [
        *(item.table for item in draft.filters),
        *(item.table for item in draft.group_by),
    ]
    if any(item.table.lower() == "crimemajor" for item in draft.filters):
        # CrimeMajor is reached through the case-level classification row.
        needed.append("tblCADB_PCI_MajorMinorHead")
    missing = [
        name for name in dict.fromkeys(needed) if name.lower() not in existing
    ]
    return augment_with_tables(retrieval, missing) if missing else retrieval


def _selected_plan_tables(
    draft: PlanDraft,
    retrieval: RetrievalResult,
    required_tables: list[str],
) -> list[str]:
    """Use planner-selected tables plus only tables required by bound fields."""
    available = {table.name.lower(): table.name for table in retrieval.tables}
    names: list[str] = []

    def add(name: str | None) -> None:
        if name and name.lower() in available:
            actual = available[name.lower()]
            if actual.lower() not in {value.lower() for value in names}:
                names.append(actual)

    for name in draft.tables:
        add(name)
    for name in required_tables:
        add(name)
    # Do not carry every retrieval bridge into the plan. Only the bridges
    # needed to connect the tables this draft actually uses are added later.
    for column in draft.columns + draft.group_by + draft.distinct_on:
        add(column.table)
    for item in draft.filters:
        add(item.table)
        add(item.lookup_table)
        if item.table.lower() == "crimemajor":
            # CrimeMajor is reached through the case-level classification row.
            add("tblCADB_PCI_MajorMinorHead")
    for order in draft.order_by:
        add(order.column.table)
    if draft.aggregation and draft.aggregation.column:
        add(draft.aggregation.column.table)
    return names


def _plan_join_context(
    retrieval: RetrievalResult, table_names: list[str]
) -> tuple[RetrievalResult, list[str]]:
    """Complete only the bridges needed by this plan's selected tables."""
    selected = {name.lower() for name in table_names}
    subset = retrieval.model_copy(
        update={
            "tables": [
                table for table in retrieval.tables
                if table.name.lower() in selected
            ]
        }
    )
    completed = complete_bridges(subset)
    return completed, [table.name for table in completed.tables]


def _order_person_result_tables(
    table_names: list[str], understanding: UnderstandOutput
) -> list[str]:
    """Start accused/FIR queries from the case row, preserving optional gender."""
    if (
        understanding.person_role != "accused"
        or understanding.result_granularity != "unique_person"
    ):
        return table_names
    anchor = next(
        (
            name for name in table_names
            if name.lower() == "tblcadb_pci"
        ),
        None,
    ) or next(
        (name for name in table_names if name.lower() == "tblcadb_personal"),
        None,
    )
    if anchor is None:
        return table_names
    return [anchor, *(name for name in table_names if name.lower() != anchor.lower())]


def _needed_lookup_tables(draft: PlanDraft) -> list[str]:
    """Lookup tables a draft needs: coded-column filters with a text value and
    no lookup set, where the catalog knows the column's lookup table."""
    needed: list[str] = []
    for item in draft.filters:
        lookup = _lookup_for_name_filter(item)
        if lookup is not None and lookup[0] not in needed:
            needed.append(lookup[0])
    return needed


def _move_code_name_filters_to_labels(draft: PlanDraft) -> PlanDraft:
    """Correct name-on-code filters after the planner's single repair attempt.

    This is limited to columns with one catalog-resolved lookup and text values;
    other plan errors remain the validator's responsibility.
    """
    filters = []
    changed = False
    for item in draft.filters:
        lookup = _lookup_for_name_filter(item)
        if lookup is None:
            filters.append(item)
            continue
        lookup_table, label_column = lookup
        filters.append(
            PlanFilter(
                table=lookup_table,
                column=label_column,
                operator=item.operator,
                value=item.value,
                value_to=item.value_to,
                values=item.values,
            )
        )
        changed = True
    return draft.model_copy(update={"filters": filters}) if changed else draft


def _spanning_joins(
    retrieval: RetrievalResult,
    table_names: list[str],
    *,
    preserve_gender_rows: bool = False,
) -> list[PlanJoin]:
    """Pick a relationship-prioritized spanning tree for the selected tables.

    Retrieval already fixed the table set and every relationship between those
    tables. Choosing which of those edges to use is a spanning-tree problem, not
    a reasoning one, so it is computed here instead of asked of the model, which
    is what the planner reliably got wrong.

    Composite edges are considered first. When a single-column edge and a
    composite edge connect the same pair, the composite one is the correct
    join: ``PS_Code`` alone is not unique, so joining on it multiplies rows.
    """
    if len(table_names) <= 1:
        return []

    edges: list[tuple[str, str, PlanJoin]] = []
    for rel in retrieval.composite_relationships:
        edges.append(
            (
                rel.from_table,
                rel.to_table,
                PlanJoin(
                    from_table=rel.from_table,
                    to_table=rel.to_table,
                    pairs=[
                        JoinPair(from_column=p.from_column, to_column=p.to_column)
                        for p in rel.pairs
                    ],
                ),
            )
        )
    for rel in retrieval.relationships:
        edges.append(
            (
                rel.from_table,
                rel.to_table,
                PlanJoin(
                    from_table=rel.from_table,
                    to_table=rel.to_table,
                    pairs=[JoinPair(from_column=rel.from_column, to_column=rel.to_column)],
                ),
            )
        )

    selected = {name.lower() for name in table_names}
    parent = {name: name for name in selected}

    def find(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    def priority(
        left: str, right: str, source: str, join: PlanJoin
    ) -> tuple[float, str, str]:
        composite = len(join.pairs) > 1
        person_hub = any(
            pair.from_column.lower() == "pid" or pair.to_column.lower() == "pid"
            for pair in join.pairs
        )
        if person_hub:
            # PID is the verified person identity link. A child table must
            # reach the case row through it, not through an address column that
            # happens to share a lookup with the case geography.
            rank = 0.0 if composite else 1.0
        elif composite:
            rank = 2.0
        elif source == "analyst":
            rank = 3.0
        else:
            rank = 4.0
        if "tblcadb_pci" in {left.lower(), right.lower()}:
            # Anchor a dimension to the case row the question is about rather
            # than to a person address column with the same lookup.
            rank -= 0.5
        return rank, left.lower(), right.lower()

    candidate_edges = []
    for left, right, join in edges:
        if left.lower() not in selected or right.lower() not in selected:
            continue
        source = "inferred"
        for rel in retrieval.composite_relationships:
            if rel.from_table.lower() == left.lower() and rel.to_table.lower() == right.lower():
                source = rel.source
                break
        for rel in retrieval.relationships:
            if (
                rel.from_table.lower() == left.lower()
                and rel.to_table.lower() == right.lower()
            ) or (
                rel.from_table.lower() == right.lower()
                and rel.to_table.lower() == left.lower()
            ):
                source = rel.source
                break
        candidate_edges.append((priority(left, right, source, join), left, right, join))

    chosen: list[PlanJoin] = []
    for _rank, left, right, join in sorted(candidate_edges, key=lambda item: item[0]):
        left_root, right_root = find(left.lower()), find(right.lower())
        if left_root == right_root:
            continue
        parent[right_root] = left_root
        if preserve_gender_rows and {
            left.lower(), right.lower()
        } in (
            {"tblcadb_personal", "tblcadb_physical"},
            {"tblcadb_physical", "gender"},
        ):
            join = join.model_copy(update={"join_type": "left"})
        chosen.append(join)

    groups: dict[str, list[str]] = {}
    for name in selected:
        groups.setdefault(find(name), []).append(name)
    if len(groups) > 1:
        largest = max(groups.values(), key=len)
        isolated = sorted(
            name
            for group in groups.values()
            if group is not largest
            for name in group
        )
        raise PlanValidationError(
            "retrieved tables cannot be connected: "
            + ", ".join(isolated)
            + " have no relationship to "
            + ", ".join(sorted(largest))
        )
    return chosen


def _assemble(
    original_question: str,
    understanding: UnderstandOutput,
    draft: PlanDraft,
    table_names: list[str],
    joins: list[PlanJoin],
) -> QueryPlan:
    return QueryPlan(
        original_question=original_question,
        resolved_query=understanding.resolved_query,
        intent=understanding.intent,
        tables=list(table_names),
        columns=draft.columns,
        joins=joins,
        filters=draft.filters,
        group_by=draft.group_by,
        order_by=draft.order_by,
        limit=draft.limit,
        distinct_on=draft.distinct_on,
        aggregation=draft.aggregation,
        output_structure=draft.output_structure,
        primary_entity=(
            draft.primary_entity if draft.output_structure == "both" else None
        ),
        location_type=understanding.location_type,
        person_role=understanding.person_role,
        date_type=understanding.date_type,
        result_granularity=understanding.result_granularity,
        notes=draft.notes,
    )


def plan(
    original_question: str,
    understanding: UnderstandOutput,
    retrieval: RetrievalResult,
    *,
    allow_repair: bool = True,
) -> QueryPlan:
    catalog = get_catalog()
    place_bindings = _place_bindings(understanding)
    required_dimension_tables = _required_semantic_tables(
        understanding, place_bindings
    )
    for concept in understanding.group_by:
        dimension = _lookup_dimension_for_concept(concept, understanding.location_type)
        if dimension is not None:
            for name in dimension[:2]:
                if name not in required_dimension_tables:
                    required_dimension_tables.append(name)
    if required_dimension_tables:
        retrieval = augment_with_tables(retrieval, required_dimension_tables)

    tables = [
        table
        for table in (catalog.get_table(item.name) for item in retrieval.tables)
        if table is not None
    ]
    if not tables:
        raise PlanValidationError("retrieval produced no usable tables to plan against")

    messages = build_messages(understanding, retrieval, tables)
    model = _draft_model(tables, understanding)
    available_table_names = [table.name for table in tables]

    draft = _normalise_plan_shape(_call(messages, model), understanding)
    draft = _normalise_dimensions(draft, understanding, place_bindings)
    draft = _normalise_result_grain(draft, understanding, available_table_names)
    draft = _normalise_aggregate_columns(draft)
    retrieval = _augment_dimension_tables(retrieval, draft)
    table_names = _selected_plan_tables(draft, retrieval, required_dimension_tables)
    table_names = _order_person_result_tables(table_names, understanding)
    join_retrieval, table_names = _plan_join_context(retrieval, table_names)
    preserve_gender_rows = any(
        column.table.lower() == "gender" for column in draft.group_by
    )

    try:
        joins = _spanning_joins(
            join_retrieval,
            table_names,
            preserve_gender_rows=preserve_gender_rows,
        )
        plan_result = _assemble(
            original_question, understanding, draft, table_names, joins
        )
        validate_plan(plan_result, join_retrieval, understanding=understanding)
        return plan_result
    except PlanValidationError as exc:
        if not allow_repair:
            raise
        error_message = str(exc)

    # If the draft tried to filter a coded column by name, make its lookup table
    # available for the repair so the planner can filter through the lookup.
    needed_lookups = _needed_lookup_tables(draft)
    if needed_lookups:
        retrieval = augment_with_lookups(retrieval, needed_lookups)
        tables = [
            table
            for table in (catalog.get_table(item.name) for item in retrieval.tables)
            if table is not None
        ]
        messages = build_messages(understanding, retrieval, tables)
        # Rebuild the output enum so the repair can name the added lookup table.
        model = _draft_model(tables, understanding)

    repair_messages = messages + [
        {"role": "assistant", "content": draft.model_dump_json()},
        {
            "role": "user",
            "content": (
                f"That plan is invalid: {error_message}. "
                "Return a corrected plan as JSON."
            ),
        },
    ]
    repaired = _normalise_plan_shape(_call(repair_messages, model), understanding)
    repaired = _normalise_dimensions(repaired, understanding, place_bindings)
    available_table_names = [table.name for table in retrieval.tables]
    repaired = _normalise_result_grain(repaired, understanding, available_table_names)
    repaired = _normalise_aggregate_columns(repaired)
    retrieval = _augment_dimension_tables(retrieval, repaired)
    table_names = _selected_plan_tables(repaired, retrieval, required_dimension_tables)
    table_names = _order_person_result_tables(table_names, understanding)
    join_retrieval, table_names = _plan_join_context(retrieval, table_names)
    preserve_gender_rows = any(
        column.table.lower() == "gender" for column in repaired.group_by
    )
    try:
        joins = _spanning_joins(
            join_retrieval,
            table_names,
            preserve_gender_rows=preserve_gender_rows,
        )
    except PlanValidationError as exc:
        raise PlanValidationError(f"plan repair failed: {exc}") from exc
    repaired = _move_code_name_filters_to_labels(repaired)
    plan_result = _assemble(
        original_question, understanding, repaired, table_names, joins
    )
    validate_plan(plan_result, join_retrieval, understanding=understanding)
    return plan_result
