"""Deterministic plan validation (Phase 4).

The architecture requires this step to be deterministic, and it is: no model is
involved. It either accepts the plan or raises ``PlanValidationError``. There is
no repair here and no substitution - the planner gets one chance to fix the
error, and a second failure propagates.

Checks mirror section 6.4: tables and columns exist, joins are declared,
filters are well formed, aggregation matches grouping, and the output structure
is internally consistent.
"""

from __future__ import annotations

import re

from app.knowledge.schema_catalog import CatalogTable, SchemaCatalog, get_catalog
from app.knowledge.place_resolver import resolve_place
from app.schemas.query_models import (
    JoinPair,
    PlanColumn,
    PlanFilter,
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    UnderstandOutput,
)

MAX_LIMIT = 1000
_RANGE_OPERATORS = {"between"}
_LIST_OPERATORS = {"in", "not_in"}
_NULL_OPERATORS = {"is_null", "is_not_null"}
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


def _fail(message: str) -> None:
    raise PlanValidationError(message)


def _base_type(data_type: str) -> str:
    return data_type.split("(")[0].strip().lower()


def _is_numeric_text(value: str) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def _column_key(column: PlanColumn) -> tuple[str, str]:
    return (column.table.lower(), column.column.lower())


def _check_column(
    column: PlanColumn, tables: dict[str, CatalogTable], context: str
) -> None:
    table = tables.get(column.table.lower())
    if table is None:
        _fail(f"{context}: table {column.table!r} is not part of the plan")
    if table.get_column(column.column) is None:
        _fail(
            f"{context}: column {column.column!r} does not exist on {table.name}"
        )


def _check_filter(
    item: PlanFilter,
    tables: dict[str, CatalogTable],
    catalog: SchemaCatalog,
) -> None:
    table = tables.get(item.table.lower())
    if table is None:
        _fail(f"filter: table {item.table!r} is not part of the plan")
    if table.get_column(item.column) is None:
        _fail(f"filter: column {item.column!r} does not exist on {table.name}")

    if item.operator in _RANGE_OPERATORS:
        if not item.value or not item.value_to:
            _fail(
                f"filter on {table.name}.{item.column}: 'between' needs "
                "both value and value_to"
            )
    elif item.operator in _LIST_OPERATORS:
        if not item.values:
            _fail(
                f"filter on {table.name}.{item.column}: '{item.operator}' "
                "needs values"
            )
    elif item.operator in _NULL_OPERATORS:
        if item.value or item.values:
            _fail(
                f"filter on {table.name}.{item.column}: '{item.operator}' "
                "takes no value"
            )
    elif not item.value:
        _fail(
            f"filter on {table.name}.{item.column}: '{item.operator}' needs a value"
        )

    lookup_fields = (
        item.lookup_table,
        item.lookup_code_column,
        item.lookup_label_column,
    )
    if any(lookup_fields):
        if not all(lookup_fields):
            _fail(
                f"filter on {table.name}.{item.column}: lookup needs table, "
                "code column and label column together"
            )
        lookup = catalog.get_table(item.lookup_table or "")
        if lookup is None:
            _fail(f"filter: lookup table {item.lookup_table!r} does not exist")
        if lookup.get_column(item.lookup_code_column or "") is None:
            _fail(
                f"filter: lookup code column {item.lookup_code_column!r} "
                f"does not exist on {lookup.name}"
            )
        if lookup.get_column(item.lookup_label_column or "") is None:
            _fail(
                f"filter: lookup label column {item.lookup_label_column!r} "
                f"does not exist on {lookup.name}"
            )
        direct_edge = any(
            rel.from_table.lower() == table.name.lower()
            and rel.from_column.lower() == item.column.lower()
            and rel.to_table.lower() == lookup.name.lower()
            and rel.to_column.lower() == (item.lookup_code_column or "").lower()
            for rel in catalog.relationships
        )
        if not direct_edge:
            _fail(
                f"filter lookup {lookup.name} is not a verified single-column "
                "relationship from the source field; select the lookup label table "
                "and use its verified composite join instead"
            )
    else:
        # No lookup set: a text name on a numeric code column cannot bind. Guide
        # the planner to the column's lookup so its one-shot repair can fix it,
        # instead of failing cryptically later in the SQL builder.
        column = table.get_column(item.column)
        if (
            column is not None
            and _base_type(column.data_type) in _NUMERIC_TYPES
            and item.operator not in _NULL_OPERATORS
        ):
            candidate_values = item.values or [item.value or ""]
            text_values = [
                value
                for value in candidate_values
                if value and not _is_numeric_text(value)
            ]
            if text_values:
                lookup_info = catalog.lookup_for_column(table.name, item.column)
                if lookup_info is not None:
                    lk_table, lk_code, lk_label = lookup_info
                    _fail(
                        f"filter on {table.name}.{item.column}: "
                        f"{text_values[0]!r} is a name but {item.column} is a "
                        f"numeric code. Filter through its lookup: set "
                        f"lookup_table={lk_table}, lookup_code_column={lk_code}, "
                        f"lookup_label_column={lk_label}."
                    )
                _fail(
                    f"filter on {table.name}.{item.column}: {text_values[0]!r} "
                    f"is not a valid value for numeric column {item.column}."
                )


def _single_edge_matches(
    catalog: SchemaCatalog,
    from_table: str,
    to_table: str,
    pair: JoinPair,
) -> bool:
    wanted = (
        from_table.lower(),
        pair.from_column.lower(),
        to_table.lower(),
        pair.to_column.lower(),
    )
    reversed_wanted = (wanted[2], wanted[3], wanted[0], wanted[1])
    # A single-column edge is insufficient whenever that source/target pair has
    # a verified composite relationship containing the same column pair.
    for rel in catalog.composite_relationships:
        same = (
            rel.from_table.lower() == from_table.lower()
            and rel.to_table.lower() == to_table.lower()
        )
        reverse = (
            rel.from_table.lower() == to_table.lower()
            and rel.to_table.lower() == from_table.lower()
        )
        if not (same or reverse):
            continue
        pairs = {
            (a.lower(), b.lower()) if same else (b.lower(), a.lower())
            for a, b in rel.pairs
        }
        if (pair.from_column.lower(), pair.to_column.lower()) in pairs:
            return False

    for rel in catalog.relationships:
        if rel.key() in (wanted, reversed_wanted):
            return True
    return False


def _composite_edge_matches(
    catalog: SchemaCatalog,
    from_table: str,
    to_table: str,
    pairs: list[JoinPair],
) -> bool:
    wanted = {
        (pair.from_column.lower(), pair.to_column.lower()) for pair in pairs
    }
    for rel in catalog.composite_relationships:
        same_direction = (
            rel.from_table.lower() == from_table.lower()
            and rel.to_table.lower() == to_table.lower()
        )
        reverse = (
            rel.from_table.lower() == to_table.lower()
            and rel.to_table.lower() == from_table.lower()
        )
        if not (same_direction or reverse):
            continue
        declared = {(a.lower(), b.lower()) for a, b in rel.pairs}
        if reverse:
            declared = {(b, a) for a, b in declared}
        if declared == wanted:
            return True
    return False


def _check_join(
    plan: QueryPlan, catalog: SchemaCatalog, tables: dict[str, CatalogTable]
) -> None:
    selected = {name.lower() for name in plan.tables}

    for join in plan.joins:
        if join.from_table.lower() not in selected:
            _fail(f"join: table {join.from_table!r} is not part of the plan")
        if join.to_table.lower() not in selected:
            _fail(f"join: table {join.to_table!r} is not part of the plan")
        if not join.pairs:
            _fail(
                f"join {join.from_table} -> {join.to_table}: no column pairs given"
            )

        if len(join.pairs) == 1:
            pair = join.pairs[0]
            from_table = tables[join.from_table.lower()]
            to_table = tables[join.to_table.lower()]
            if from_table.get_column(pair.from_column) is None:
                _fail(
                    f"join: column {pair.from_column!r} does not exist on "
                    f"{from_table.name}"
                )
            if to_table.get_column(pair.to_column) is None:
                _fail(
                    f"join: column {pair.to_column!r} does not exist on "
                    f"{to_table.name}"
                )
            if _single_edge_matches(
                catalog, join.from_table, join.to_table, pair
            ):
                continue

        if _composite_edge_matches(
            catalog, join.from_table, join.to_table, join.pairs
        ):
            continue

        _fail(
            f"join {join.from_table} -> {join.to_table} is not a declared "
            "relationship"
        )

    # Every table must be reachable from the first one.
    if len(plan.tables) > 1:
        adjacency: dict[str, set[str]] = {
            name.lower(): set() for name in plan.tables
        }
        for join in plan.joins:
            left, right = join.from_table.lower(), join.to_table.lower()
            adjacency[left].add(right)
            adjacency[right].add(left)
        start = next(iter(adjacency))
        seen = {start}
        stack = [start]
        while stack:
            node = stack.pop()
            for neighbour in adjacency[node]:
                if neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        unreachable = set(adjacency) - seen
        if unreachable:
            _fail(
                "plan is not connected: "
                + ", ".join(sorted(unreachable))
                + " cannot be reached through joins"
            )


def _check_understanding(plan: QueryPlan, understanding: UnderstandOutput) -> None:
    """The plan must do what the interpretation says, no more and no less."""
    if understanding.intent == "retrieve" and plan.aggregation is not None:
        _fail(
            "intent is retrieve but the plan aggregates; a list query must not "
            "count or aggregate"
        )
    if understanding.intent == "retrieve" and plan.group_by:
        _fail("intent is retrieve but the plan groups rows; a list must not group")
    if understanding.intent == "retrieve" and not plan.columns:
        _fail("intent is retrieve but the plan selects no columns to show")
    if understanding.intent == "count" and plan.group_by:
        _fail(
            "intent is count but the plan groups rows; a grouped count is intent "
            "aggregate"
        )
    if understanding.intent == "count":
        if plan.aggregation is None or plan.aggregation.function != "count":
            _fail("intent is count but the plan does not count rows")
    if understanding.intent == "aggregate":
        if plan.aggregation is None:
            _fail("intent is aggregate but the plan has no aggregation")
        if understanding.group_by and not plan.group_by:
            _fail(
                "the interpretation groups by "
                + ", ".join(understanding.group_by)
                + " but the plan has no group_by"
            )

    if understanding.filters and not plan.filters:
        _fail(
            "the interpretation has filters ("
            + ", ".join(item.concept for item in understanding.filters)
            + ") but the plan has none"
        )
    if not understanding.filters and plan.filters:
        _fail(
            "the plan adds filters the interpretation does not contain: "
            + ", ".join(f"{item.table}.{item.column}" for item in plan.filters)
        )
    if understanding.filters and plan.filters:
        unmatched = list(understanding.filters)
        for planned in plan.filters:
            match_index = next(
                (
                    index for index, interpreted in enumerate(unmatched)
                    if filter_matches_interpretation(planned, interpreted)
                ),
                None,
            )
            if match_index is None:
                _fail(
                    f"plan filter {planned.table}.{planned.column} "
                    "does not match an interpreted filter"
                )
            unmatched.pop(match_index)
        if unmatched:
            _fail(
                "the plan omitted interpreted filters: "
                + ", ".join(item.concept for item in unmatched)
            )
    if understanding.limit is None and plan.limit is not None:
        _fail(
            f"the plan sets limit {plan.limit} but the interpretation has none"
        )


def filter_matches_interpretation(
    planned: PlanFilter, interpreted
) -> bool:
    planned_operator = planned.operator
    interpreted_operator = interpreted.operator

    def norm(value: str | None) -> str:
        return (value or "").strip().casefold()

    if planned_operator != interpreted_operator:
        # A single-value IN is semantically equivalent to equals.
        if (
            interpreted_operator == "equals"
            and planned_operator == "in"
            and len(planned.values) == 1
        ):
            pass
        elif planned_operator == "equals" and interpreted_operator == "between":
            lower, upper = norm(interpreted.value), norm(interpreted.value_to)
            year_match = re.fullmatch(r"((?:19|20)\d{2})-01-01", lower)
            upper_match = re.fullmatch(r"((?:19|20)\d{2})-12-31", upper)
            if not (
                year_match
                and upper_match
                and year_match.group(1) == upper_match.group(1)
                and norm(planned.value) == year_match.group(1)
            ):
                return False
            return True
        else:
            return False

    if planned_operator in _NULL_OPERATORS:
        return True
    if planned_operator == "between":
        if norm(planned.value) == norm(interpreted.value) and norm(planned.value_to) == norm(interpreted.value_to):
            return True
        return False

    planned_values = planned.values if planned.values else [planned.value]
    interpreted_values = interpreted.values if interpreted.values else [interpreted.value]
    return sorted(norm(value) for value in planned_values) == sorted(
        norm(value) for value in interpreted_values
    )


def _join_pairs_between(
    plan: QueryPlan, source: str, target: str
) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for join in plan.joins:
        if join.from_table.lower() == source.lower() and join.to_table.lower() == target.lower():
            pairs.update((p.from_column.lower(), p.to_column.lower()) for p in join.pairs)
        elif join.from_table.lower() == target.lower() and join.to_table.lower() == source.lower():
            pairs.update((p.to_column.lower(), p.from_column.lower()) for p in join.pairs)
    return pairs


def _check_semantic_scope(
    plan: QueryPlan,
    understanding: UnderstandOutput,
    catalog: SchemaCatalog,
) -> None:
    """Reject known location/grain/classification substitutions in plans."""
    table_names = {name.lower() for name in plan.tables}
    pci = "tblcadb_pci"
    personal = "tblcadb_personal"
    district = "district"
    state = "state"

    if plan.location_type == "fir_registration_location":
        for interpreted in understanding.filters:
            concept = interpreted.concept.strip().lower().replace("_", " ")
            if not any(
                term in concept
                for term in ("district", "state", "location", "place", "city", "region")
            ):
                continue
            for value in (interpreted.value, *interpreted.values):
                binding = resolve_place(value)
                if binding is None:
                    continue
                expected_table, expected_column = (
                    ("State", "State_Name")
                    if binding.level == "state"
                    else ("District", "District_Name")
                )
                expected_value = binding.name.casefold()
                correctly_bound = any(
                    item.table.lower() == expected_table.lower()
                    and item.column.lower() == expected_column.lower()
                    and expected_value
                    in {
                        candidate.strip().casefold()
                        for candidate in (
                            item.value,
                            item.value_to,
                            *item.values,
                        )
                        if candidate
                    }
                    for item in plan.filters
                )
                if not correctly_bound:
                    _fail(
                        f"FIR location {value!r} resolves to "
                        f"{expected_table}.{expected_column}; the plan must filter "
                        "that resolved master, not the interpreted guess"
                    )

        for item in plan.filters:
            if item.table.lower() == personal and item.column.lower().startswith(
                ("present", "permanent")
            ):
                _fail(
                    "FIR-registration geography cannot use a person's present or "
                    "permanent address fields"
                )
        if district in table_names:
            required = {
                ("fir_state", "state_code"),
                ("fir_district", "district_code"),
            }
            if pci not in table_names or not required <= _join_pairs_between(
                plan, "tblCADB_PCI", "District"
            ):
                _fail(
                    "FIR district must join through both FIR_State and FIR_District "
                    "to the composite District key"
                )
        direct_district_filter = any(
            item.table.lower() == pci and item.column.lower() == "fir_district"
            for item in plan.filters
        )
        if direct_district_filter and district not in table_names and not any(
            item.table.lower() == pci and item.column.lower() == "fir_state"
            for item in plan.filters
        ):
            _fail("a numeric FIR_District filter requires its FIR_State scope")
        if state in table_names:
            if pci not in table_names or ("fir_state", "state_code") not in _join_pairs_between(
                plan, "tblCADB_PCI", "State"
            ):
                _fail("FIR state filters must join through tblCADB_PCI.FIR_State")

    if plan.location_type in {"present_residence", "permanent_residence"}:
        state_column, district_column = (
            ("presentstatecode", "presentdistrictcode")
            if plan.location_type == "present_residence"
            else ("permanentstatecode", "permanentdistrictcode")
        )
        direct_district_filter = any(
            item.table.lower() == personal and item.column.lower() == district_column
            for item in plan.filters
        )
        if direct_district_filter and "district" not in table_names and not any(
            item.table.lower() == personal and item.column.lower() == state_column
            for item in plan.filters
        ):
            _fail("a district code filter requires its matching address-state scope")
        if "district" in table_names:
            expected = {
                (state_column, "state_code"),
                (district_column, "district_code"),
            }
            if personal not in table_names or not expected <= _join_pairs_between(
                plan, "tblCADB_Personal", "District"
            ):
                _fail("residential district must join through the matching state and district codes")

    if plan.location_type == "crime_occurrence_location":
        if any(
            item.column.lower() in {"fir_district", "presentdistrictcode", "permanentdistrictcode"}
            for item in plan.filters
        ):
            _fail(
                "crime-occurrence geography is not the same as FIR or person-address "
                "geography; this schema has no verified occurrence-district field"
            )

    if plan.person_role == "accused" and pci in table_names:
        if personal not in table_names:
            _fail(
                "accused case counts must be anchored to "
                "tblCADB_Personal, the schema's criminal/accused person master"
            )
        if ("pid", "pid") not in _join_pairs_between(
            plan, "tblCADB_PCI", "tblCADB_Personal"
        ):
            _fail("accused persons must connect to their PCI rows by PID")
        if (
            plan.result_granularity == "unique_person"
            and plan.aggregation is not None
            and plan.aggregation.function == "count"
            and not any(
                column.table.lower() == personal and column.column.lower() == "pid"
                for column in plan.distinct_on
            )
        ):
            _fail(
                "a unique-accused count must count distinct "
                "tblCADB_Personal.PID"
            )

    gender_grouped = any(
        column.table.lower() == "gender"
        and column.column.lower() == "gendername"
        for column in plan.group_by
    )
    if gender_grouped and personal in table_names and "gender" in table_names:
        optional_links = (
            {"tblcadb_personal", "tblcadb_physical"},
            {"tblcadb_physical", "gender"},
        )
        for endpoints in optional_links:
            join = next(
                (
                    item for item in plan.joins
                    if {item.from_table.lower(), item.to_table.lower()} == endpoints
                ),
                None,
            )
            if join is None:
                _fail(
                    "gender breakdown must follow Personal -> Physical -> Gender"
                )
            if join.join_type != "left":
                _fail(
                    "gender breakdown must left join optional physical/gender "
                    "records so accused without a gender mapping remain visible"
                )

    if plan.date_type == "fir_registration_date":
        if pci not in table_names:
            _fail("FIR-registration date filters require tblCADB_PCI")
        for item in plan.filters:
            table = catalog.get_table(item.table)
            column = table.get_column(item.column) if table else None
            if column is None:
                continue
            name = column.name.lower()
            base_type = column.data_type.split("(")[0].strip().lower()
            is_temporal = base_type in {"date", "datetime", "datetime2", "smalldatetime"} or "year" in name
            if is_temporal and not (
                item.table.lower() == pci and name in {"fir_date", "fir_year"}
            ):
                _fail("FIR-registration time must use tblCADB_PCI.FIR_Date or FIR_Year")
    elif plan.date_type == "arrest_date":
        if any(
            item.table.lower() != pci or item.column.lower() != "arrestdate"
            for item in plan.filters
            if "date" in item.column.lower() or "year" in item.column.lower()
        ):
            _fail("arrest-date filters must use tblCADB_PCI.ArrestDate")
    elif plan.date_type == "crime_occurrence_date":
        _fail(
            "no verified crime-occurrence date field is available for PCI records; "
            "clarify whether FIR registration date is intended"
        )

    crime_concepts = {
        item.concept.strip().lower().replace("_", " ").replace("-", " ")
        for item in understanding.filters
    }
    if any(
        concept in {
            "crime",
            "crime type",
            "crime category",
            "offence type",
            "offense type",
        }
        for concept in crime_concepts
    ) and pci in table_names:
        if "occurrencemajor" in table_names:
            _fail(
                "OccurrenceMajor describes occurrence-location categories, not crime types"
            )
        child = "tblcadb_pci_majorminorhead"
        major = "crimemajor"
        if child not in table_names or major not in table_names:
            _fail(
                "case-level crime-type filters require tblCADB_PCI_MajorMinorHead "
                "and CrimeMajor"
            )
        case_pairs = {("pid", "pid"), ("pci_sno", "sno")}
        if not case_pairs <= _join_pairs_between(plan, "tblCADB_PCI_MajorMinorHead", "tblCADB_PCI"):
            _fail(
                "crime classifications must join to their specific PCI row using "
                "PID and PCI_SNo/SNo"
            )
        if ("majorcode", "majorcode") not in _join_pairs_between(
            plan, "tblCADB_PCI_MajorMinorHead", "CrimeMajor"
        ):
            _fail("case crime major code must join through its case-level classification row")

    if plan.result_granularity == "unique_person" and plan.aggregation is not None:
        if plan.aggregation.function == "count":
            distinct_pid = any(
                column.column.lower() == "pid"
                and column.table.lower() in table_names
                for column in plan.distinct_on
            )
            if not distinct_pid:
                _fail(
                    "a unique-person count must declare PID in distinct_on to avoid "
                    "one-to-many join fanout"
                )
    if plan.result_granularity in {"fir", "person_fir"} and plan.aggregation is not None:
        if plan.aggregation.function == "count":
            fir_key = {("tblcadb_pci", "pid"), ("tblcadb_pci", "sno")}
            distinct_key = {
                (column.table.lower(), column.column.lower())
                for column in plan.distinct_on
            }
            if not fir_key <= distinct_key:
                _fail(
                    "FIR/person-FIR counts must preserve the composite (PID, SNo) key"
                )


def validate_plan(
    plan: QueryPlan,
    retrieval: RetrievalResult,
    catalog: SchemaCatalog | None = None,
    understanding: UnderstandOutput | None = None,
) -> None:
    catalog = catalog or get_catalog()

    if not plan.tables:
        _fail("plan selects no tables")

    retrieved = {table.name.lower() for table in retrieval.tables}
    tables: dict[str, CatalogTable] = {}
    for name in plan.tables:
        table = catalog.get_table(name)
        if table is None:
            _fail(f"plan uses unknown table {name!r}")
        if name.lower() not in retrieved:
            _fail(
                f"plan uses table {name!r} that retrieval did not provide; "
                "the planner may only bind to retrieved tables"
            )
        tables[name.lower()] = table

    for column in plan.columns:
        _check_column(column, tables, "column")

    for item in plan.filters:
        _check_filter(item, tables, catalog)

    _check_join(plan, catalog, tables)

    for column in plan.group_by:
        _check_column(column, tables, "group_by")

    for order in plan.order_by:
        _check_column(order.column, tables, "order_by")

    for column in plan.distinct_on:
        _check_column(column, tables, "distinct_on")

    if plan.aggregation is not None:
        if plan.aggregation.function != "count" and plan.aggregation.column is None:
            _fail(
                f"aggregation {plan.aggregation.function!r} needs a column"
            )
        if plan.aggregation.column is not None:
            _check_column(
                plan.aggregation.column, tables, "aggregation"
            )
        aggregated = (
            {_column_key(plan.aggregation.column)}
            if plan.aggregation.column is not None
            else set()
        )
        grouped = {_column_key(column) for column in plan.group_by}
        ungrouped = [
            column
            for column in plan.columns
            if _column_key(column) not in grouped
            and _column_key(column) not in aggregated
        ]
        if ungrouped:
            names = ", ".join(
                f"{column.table}.{column.column}" for column in ungrouped[:3]
            )
            _fail(
                f"aggregation is used but {names} is neither aggregated nor "
                "grouped"
            )

    if plan.limit is not None and not 1 <= plan.limit <= MAX_LIMIT:
        _fail(f"limit {plan.limit} is outside 1..{MAX_LIMIT}")

    if plan.output_structure == "both":
        if not plan.primary_entity:
            _fail("output_structure 'both' requires primary_entity")
        if plan.primary_entity.lower() not in {name.lower() for name in plan.tables}:
            _fail(
                f"primary_entity {plan.primary_entity!r} is not one of the plan tables"
            )

    if understanding is not None:
        _check_understanding(plan, understanding)
        _check_semantic_scope(plan, understanding, catalog)
