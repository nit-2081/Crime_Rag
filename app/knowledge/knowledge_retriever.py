"""Knowledge retrieval facade (Phase 3).

Takes a natural-language question and returns validated database knowledge for
the planner. The flow is:

1. ChromaDB similarity search over the knowledge index (table documents, plus
   column hits that vote for their parent table) to build a candidate set.
2. Candidate tables are rendered with their descriptions, column names and the
   relationships between them.
3. One LLM call decides which tables are needed.
4. The decision is validated against the schema catalog and returned; every
   column of a selected table is attached for the planner.

There is no fallback: if embeddings or the LLM fail, the exception propagates.
A candidate set built from similarity is the *feed* for the decision, not a
substitute for it.
"""

from __future__ import annotations

import time

from app.agents import retrieval_agent
from app.knowledge.schema_catalog import CatalogTable, Relationship, get_catalog
from app.knowledge.yaml_loader import load_business_rules, load_domain_terms
from app.retrieval import semantic_retriever
from app.schemas.query_models import (
    RetrievalResult,
    RetrievalValidationError,
    RetrievedColumn,
    RetrievedRelationship,
    RetrievedTable,
)

DEFAULT_CANDIDATE_LIMIT = 12
MAX_PROMPT_RELATIONSHIPS = 80


def _collect_candidates(
    question: str, limit: int
) -> tuple[list[CatalogTable], dict[str, float]]:
    """Table hits first, then parent tables of column hits, capped at ``limit``."""
    catalog = get_catalog()

    table_hits = semantic_retriever.query(
        question, n_results=limit, where={"kind": "table"}
    )
    mixed_hits = semantic_retriever.query(question, n_results=limit * 2)

    ordered: list[CatalogTable] = []
    distances: dict[str, float] = {}
    seen: set[str] = set()

    def add(name: str | None, distance: float) -> bool:
        if not name:
            return False
        table = catalog.get_table(name)
        if table is None or table.name in seen:
            return False
        seen.add(table.name)
        ordered.append(table)
        distances[table.name] = round(distance, 4)
        return True

    for hit in table_hits:
        add(hit.metadata.get("table"), hit.distance)

    for hit in mixed_hits:
        if len(ordered) >= limit:
            break
        if hit.metadata.get("kind") == "column":
            add(hit.metadata.get("table"), hit.distance)

    return ordered[:limit], distances


def _relationships_for_prompt(
    candidates: list[CatalogTable], catalog
) -> list[Relationship]:
    """Edges between candidate tables only.

    A relationship to a table outside the block cannot be selected anyway, so
    listing it would only spend context and invite a name the model is not
    allowed to return.
    """
    names = {table.name.lower() for table in candidates}
    collected: list[Relationship] = []
    seen: set[tuple[str, str, str, str]] = set()

    for table in candidates:
        for rel in catalog.relationships_for(table.name):
            if (
                rel.from_table.lower() not in names
                or rel.to_table.lower() not in names
            ):
                continue
            if rel.key() in seen:
                continue
            seen.add(rel.key())
            collected.append(rel)

    collected.sort(key=lambda r: (r.source != "analyst", -r.confidence, r.from_table))
    return collected[:MAX_PROMPT_RELATIONSHIPS]


def _build_table(table: CatalogTable, reason: str) -> RetrievedTable:
    """Every column of a selected table is relevant knowledge for the planner."""
    columns = [
        RetrievedColumn(
            name=col.name,
            data_type=col.data_type,
            is_primary_key=col.is_primary_key,
            description=col.description,
            null_pct=col.null_pct,
            example=col.example,
        )
        for col in table.columns.values()
    ]
    return RetrievedTable(
        name=table.name,
        description=table.description,
        row_count=table.row_count,
        is_lookup=table.is_lookup,
        reason=reason,
        columns=columns,
    )


def _relationships_between(
    selected: set[str], catalog
) -> list[RetrievedRelationship]:
    relations: list[RetrievedRelationship] = []
    for rel in catalog.relationships:
        if rel.from_table.lower() in selected and rel.to_table.lower() in selected:
            relations.append(
                RetrievedRelationship(
                    from_table=rel.from_table,
                    from_column=rel.from_column,
                    to_table=rel.to_table,
                    to_column=rel.to_column,
                    source=rel.source,
                    confidence=rel.confidence,
                )
            )
    return relations


def retrieve(question: str, *, limit: int = DEFAULT_CANDIDATE_LIMIT) -> RetrievalResult:
    """Resolve a question to validated tables, columns, relationships and rules."""
    started = time.perf_counter()
    catalog = get_catalog()

    candidates, distances = _collect_candidates(question, limit)
    if not candidates:
        raise RetrievalValidationError(
            "semantic retrieval returned no candidate tables for the question"
        )
    retrieved_ms = int((time.perf_counter() - started) * 1000)

    prompt_relationships = _relationships_for_prompt(candidates, catalog)
    business_rules = load_business_rules()
    domain_terms = load_domain_terms()

    llm_started = time.perf_counter()
    selection = retrieval_agent.select(
        question,
        candidates,
        prompt_relationships,
        business_rules,
        domain_terms,
    )
    llm_ms = int((time.perf_counter() - llm_started) * 1000)

    tables: list[RetrievedTable] = []
    for requested in selection.tables:
        table = catalog.get_table(requested.table)
        if table is None:  # pragma: no cover - validate_selection already raised
            raise RetrievalValidationError(
                f"retrieval agent named unknown table {requested.table!r}"
            )
        tables.append(_build_table(table, requested.reason))

    selected_names = {table.name.lower() for table in tables}
    return RetrievalResult(
        original_question=question,
        tables=tables,
        relationships=_relationships_between(selected_names, catalog),
        business_rules=business_rules,
        domain_terms=domain_terms,
        ambiguity=selection.ambiguity,
        debug={
            "candidate_tables": [table.name for table in candidates],
            "candidate_distances": distances,
            "prompt_relationships": len(prompt_relationships),
            "retrieval_ms": retrieved_ms,
            "llm_ms": llm_ms,
        },
    )
