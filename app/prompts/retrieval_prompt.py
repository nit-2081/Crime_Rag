"""Prompt construction for the retrieval agent (Phase 3).

The catalog block is rendered from the schema catalog, so the model sees column
*descriptions* and not just table names - the failure mode observed with
``tblCADB_Physical`` is that the model picks tables by name and misses the one
whose columns actually hold the requested value.

Tables are labelled ``T1``, ``T2``, ... so the model can refer to them
compactly; it may answer with either the label or the exact table name, and both
are resolved during validation.

The agent is asked for tables and joins only. Requesting columns as well made a
4B model enumerate whole column lists and mix columns between tables, so
column-level choice is left to the planner, which works on the much smaller set
of selected tables.

Rendering is compact: the whole block targets a few thousand tokens, which is
the range where a 4B model stays accurate.
"""

from __future__ import annotations

from app.knowledge.schema_catalog import CatalogTable, Relationship
from app.llm.base import Message

MAX_COLUMNS_PER_TABLE = 80
MAX_DESCRIPTION = 240

SYSTEM_PROMPT = """You are the retrieval agent of a crime-records database chatbot.

Your only job is to choose the tables and columns needed to answer the user's \
question. You do not write SQL and you do not answer the question.

Rules:
1. Tables are labelled T1, T2, ... Use the real table name in your answer, \
copied exactly from the catalog, including case. Never name a table that is not \
in the catalog block.
2. Choose between one and four tables. The first table must be the one that \
holds the facts the question asks for; add related tables only when the answer \
needs them.
3. Add a lookup table only when a filter or displayed value needs its readable \
name.
3. Do not choose columns; you return tables only. The planner picks columns \
later from the tables you select.
4. RELATIONSHIPS lists the declared links between tables. Use it to judge \
which tables belong together; you do not need to return joins.
5. Code columns (names ending in Code) hold short codes; the readable value \
lives in the lookup table that the code points to, so select that lookup table \
when the question asks for a readable value.
6. Set "ambiguity" only when two readings of the question would need \
materially different tables. Most questions are unambiguous: leave it null.
7. Select at least one table. Returning no tables is a failure.
8. Return one JSON OBJECT with this exact shape, never a bare JSON array:
   {"tables": [{"table": "T1", "reason": "..."}], "ambiguity": null}.
   Put the selected table list inside the "tables" property."""


def table_label(index: int) -> str:
    return f"T{index}"


def _clip(text: str, limit: int = MAX_DESCRIPTION) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def render_tables(tables: list[CatalogTable]) -> str:
    """Render candidate tables: description plus column names.

    Column *names* are enough for table selection; full column metadata is
    attached to the result later for the planner. Dropping per-column prose
    keeps the block small and keeps the model focused on the table descriptions,
    which is what distinguishes tables like ``tblCADB_Physical``.
    """
    lines: list[str] = ["CATALOG"]
    for table_index, table in enumerate(tables, start=1):
        role = "core" if table.is_core else ("lookup" if table.is_lookup else "other")
        lines.append("")
        lines.append(
            f"{table_label(table_index)}  {table.name}  "
            f"[{role}, {table.row_count:,} rows]"
        )
        if table.description:
            lines.append(f"  {_clip(table.description)}")

        columns = [col.name for col in table.columns.values()]
        shown = columns[:MAX_COLUMNS_PER_TABLE]
        column_text = ", ".join(shown)
        remaining = len(columns) - len(shown)
        if remaining:
            column_text += f", ... {remaining} more"
        lines.append(f"  columns: {column_text}")
    return "\n".join(lines)


def render_relationships(relationships: list[Relationship]) -> str:
    if not relationships:
        return "RELATIONSHIPS\n(none)"
    lines = ["RELATIONSHIPS"]
    for rel in relationships:
        lines.append(
            f"  {rel.from_table}.{rel.from_column} -> "
            f"{rel.to_table}.{rel.to_column}  [{rel.source} {rel.confidence:.2f}]"
        )
    return "\n".join(lines)


def render_rules(business_rules: list[str], domain_terms: dict[str, str]) -> str:
    blocks: list[str] = []
    if business_rules:
        lines = ["BUSINESS RULES"]
        lines.extend(f"  - {_clip(rule, 300)}" for rule in business_rules)
        blocks.append("\n".join(lines))
    if domain_terms:
        lines = ["DOMAIN TERMS"]
        lines.extend(
            f"  {term}: {_clip(definition, 200)}"
            for term, definition in domain_terms.items()
        )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def build_messages(
    question: str,
    tables: list[CatalogTable],
    relationships: list[Relationship],
    business_rules: list[str],
    domain_terms: dict[str, str],
) -> list[Message]:
    sections = [
        f"QUESTION\n{question.strip()}",
        render_tables(tables),
        render_relationships(relationships),
    ]
    rules_block = render_rules(business_rules, domain_terms)
    if rules_block:
        sections.append(rules_block)
    sections.append(
        "Return one JSON object with top-level keys 'tables' and 'ambiguity'. "
        "'tables' is an array of {table, reason} objects. Do not return a bare "
        "array, columns, or joins."
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]
