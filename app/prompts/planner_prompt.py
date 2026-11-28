"""Prompt for the query planner (Phase 4).

The planner is the binding step: it turns semantic concepts ("gender", "police
station") into real columns, joins and filters. It sees only the tables
retrieval selected, so the block stays small enough for a 4B model to follow.
"""

from __future__ import annotations

from app.knowledge.schema_catalog import CatalogTable
from app.llm.base import Message
from app.schemas.query_models import RetrievalResult, UnderstandOutput

MAX_DESCRIPTION = 140

SYSTEM_PROMPT = """You are the query planner of a crime-records database chatbot.

You receive an interpreted question and the tables retrieved for it. Produce a \
logical query plan. You do not write SQL.

Rules:
1. Use only the tables listed in TABLES, copying names exactly. Never invent a \
table or a column.
2. Every column you reference must appear under its table in TABLES.
3. Respect the interpretation. If intent is retrieve, do not aggregate and do \
not count: list the requested columns. If intent is count, aggregate count. If \
intent is aggregate, aggregate and group by every interpreted group_by concept.
4. Plan filters must match the interpreted filters exactly, bound to real \
columns. Never add a filter the interpretation does not contain, and never drop \
one. If the interpretation has no filters, the plan has no filters.
5. Filter on the column that actually stores the concept. A concept stored as a \
code is filtered through its lookup table: set lookup_table, lookup_code_column \
and lookup_label_column, and keep the user's text in value. A lookup's readable \
value lives in its label column, for example Gender.GenderName = 'Female', never \
in the code column.
6. Choose the operator from the meaning. Use equals for one specific value \
('Female', 'Patna'), in for a list of values, between for a range, contains for \
partial text. Use is_null or is_not_null only when the interpretation has a \
filter asking for missing or present values, and those two take no value at all.
7. When you aggregate, group by every interpreted group_by concept and by every \
non-aggregated column that appears in the output. For "how many" of an entity, \
aggregate count over that entity's primary key.
8. output_structure is "both" only when the user wants two entities listed \
together (for example persons and their cases); otherwise "combined". When it is \
"both", set primary_entity to the main entity.
9. Set distinct_on to the primary key of the entity that one output row should \
represent whenever a one-to-many join could duplicate it.
10. Set limit only when the interpretation has a limit.
11. Answer only with the JSON object. Do not produce joins; they are added for \
you from the known relationships.
12. Respect location_type and person_role in the interpretation. For \
fir_registration_location, district/state filters must use tblCADB_PCI.FIR_State \
and/or FIR_District and the corresponding state-scoped master join. Never use \
tblCADB_Personal present/permanent address columns for FIR location.
13. Crime type and occurrence location are different concepts. CrimeMajor is a \
crime classification; OccurrenceMajor describes where/how the occurrence is \
categorized (e.g. road or residential premises), not the crime name.
14. For a unique-person count, count distinct PID. For FIR counts, preserve the \
case key (PID,SNo). A child-table join must connect to its specific PCI row using \
all verified case-key pairs, never PID alone.
15. For FIR registration time, use FIR_Year for year-only filters and FIR_Date \
for exact dates/ranges. Do not use DossierDate or ArrestDate as an FIR date.
16. Crime type is a classification, never a column on tblCADB_PCI. Bind it to \
CrimeMajor.MajorDetail through tblCADB_PCI_MajorMinorHead, and keep the \
PID + PCI_SNo/SNo case join. "Robbery" is CrimeMajor.MajorDetail = 'Robbery'.
17. A place name is resolved against the State and District masters before you \
plan. When a place is a state (for example Delhi), filter State.State_Name, not \
District.District_Name.
18. For person_role=accused, use tblCADB_Personal as the accused-person master \
and join its PID to tblCADB_PCI.PID for case filters. StatusAccusedCode is case \
status (bail/custody/outcome), not an accused-role flag; do not use it as a role \
filter unless the user asks for that status.
19. When grouping accused by gender, preserve persons with missing physical or \
gender lookup rows using planned LEFT joins; a missing gender is not a reason to \
drop the accused from the result.

Example 1. Tables: Person(PersonID PK), Detail(PersonID PK, GenderCode), \
Gender(GenderCode PK, GenderName). Interpretation: intent count, filter gender \
equals Female. Correct plan: filter Gender.GenderName equals Female; aggregation \
count of Person.PersonID. The gender value lives in the Gender lookup's label \
column.

Example 2. Interpretation: intent retrieve, no filters, no aggregation. Correct \
plan: no filters, no aggregation, output_structure combined. Columns are the \
attributes the user asked for. Never add a filter such as FirstName is_not_null \
just to list rows.
"""


def _clip(text: str, limit: int = MAX_DESCRIPTION) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def render_tables(
    tables: list[CatalogTable], bridge_names: set[str] | None = None
) -> str:
    bridge_names = bridge_names or set()
    lines: list[str] = ["TABLES"]
    for index, table in enumerate(tables, start=1):
        role = "core" if table.is_core else ("lookup" if table.is_lookup else "other")
        tags = [role, f"{table.row_count:,} rows"]
        if table.name in bridge_names:
            tags.append("BRIDGE - must be included")
        lines.append("")
        lines.append(f"T{index}  {table.name}  [{', '.join(tags)}]")
        if table.description:
            lines.append(f"  {_clip(table.description)}")
        for col in table.columns.values():
            marker = " PK" if col.is_primary_key else ""
            detail = f" - {_clip(col.description)}" if col.description else ""
            lines.append(f"  {col.name} {col.data_type}{marker}{detail}")
    return "\n".join(lines)


def render_relationships(retrieval: RetrievalResult) -> str:
    lines = ["RELATIONSHIPS"]
    if not retrieval.relationships and not retrieval.composite_relationships:
        lines.append("  (none)")
    for rel in retrieval.relationships:
        lines.append(
            f"  {rel.from_table}.{rel.from_column} = "
            f"{rel.to_table}.{rel.to_column}  [{rel.source} {rel.confidence:.2f}]"
        )
    for rel in retrieval.composite_relationships:
        pairs = " AND ".join(
            f"{rel.from_table}.{p.from_column} = {rel.to_table}.{p.to_column}"
            for p in rel.pairs
        )
        lines.append(f"  COMPOSITE {pairs}  [{rel.source} {rel.confidence:.2f}]")
    return "\n".join(lines)


def render_understanding(understanding: UnderstandOutput) -> str:
    lines = ["INTERPRETATION", f"  intent: {understanding.intent}"]
    if understanding.location_type:
        lines.append(f"  location_type: {understanding.location_type}")
    if understanding.person_role:
        lines.append(f"  person_role: {understanding.person_role}")
    if understanding.date_type:
        lines.append(f"  date_type: {understanding.date_type}")
    if understanding.result_granularity:
        lines.append(f"  result_granularity: {understanding.result_granularity}")
    if understanding.entities:
        lines.append(f"  entities: {', '.join(understanding.entities)}")
    if understanding.attributes:
        lines.append(f"  attributes: {', '.join(understanding.attributes)}")
    if understanding.filters:
        lines.append("  filters:")
        for item in understanding.filters:
            value = item.value or ", ".join(item.values) or ""
            upper = f" .. {item.value_to}" if item.value_to else ""
            lines.append(
                f"    {item.concept} {item.operator} {value}{upper}".rstrip()
            )
    if understanding.group_by:
        lines.append(f"  group_by: {', '.join(understanding.group_by)}")
    if understanding.order_by:
        orders = ", ".join(
            f"{item.concept} {item.direction}" for item in understanding.order_by
        )
        lines.append(f"  order_by: {orders}")
    if understanding.limit:
        lines.append(f"  limit: {understanding.limit}")
    if understanding.aggregation:
        target = understanding.aggregation.concept or "rows"
        lines.append(f"  aggregation: {understanding.aggregation.function} of {target}")
    return "\n".join(lines)


def render_rules(retrieval: RetrievalResult) -> str:
    if not retrieval.business_rules:
        return ""
    lines = ["BUSINESS RULES"]
    lines.extend(f"  - {_clip(rule, 220)}" for rule in retrieval.business_rules)
    return "\n".join(lines)


def build_messages(
    understanding: UnderstandOutput,
    retrieval: RetrievalResult,
    tables: list[CatalogTable],
) -> list[Message]:
    bridge_names = {table.name for table in retrieval.tables if table.is_bridge}
    sections = [
        f"QUESTION\n{understanding.resolved_query.strip()}",
        render_understanding(understanding),
        render_tables(tables, bridge_names),
        render_relationships(retrieval),
    ]
    rules = render_rules(retrieval)
    if rules:
        sections.append(rules)
    sections.append("Return the plan as JSON.")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]
