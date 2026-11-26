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
from collections import deque

from app.agents import retrieval_agent
from app.knowledge.schema_catalog import CatalogTable, Relationship, get_catalog
from app.knowledge.yaml_loader import load_business_rules, load_domain_terms
from app.retrieval import semantic_retriever
from app.schemas.query_models import (
    JoinPair,
    RetrievalResult,
    RetrievalValidationError,
    RetrievedColumn,
    RetrievedCompositeRelationship,
    RetrievedRelationship,
    RetrievedTable,
)

DEFAULT_CANDIDATE_LIMIT = 12
MAX_PROMPT_RELATIONSHIPS = 80
MAX_BRIDGE_TABLES = 4
MAX_BRIDGE_EDGES = 4
BRIDGE_REASON = "Bridge table: needed to join the tables the question requires."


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


def _build_table(
    table: CatalogTable, reason: str, *, is_bridge: bool = False
) -> RetrievedTable:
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
        is_bridge=is_bridge,
        reason=reason,
        columns=columns,
    )


def _adjacency(catalog) -> dict[str, set[str]]:
    """Undirected table graph from every declared relationship."""
    graph: dict[str, set[str]] = {name.lower(): set() for name in catalog.tables}
    for rel in catalog.relationships:
        left, right = rel.from_table.lower(), rel.to_table.lower()
        if left in graph and right in graph:
            graph[left].add(right)
            graph[right].add(left)
    for rel in catalog.composite_relationships:
        left, right = rel.from_table.lower(), rel.to_table.lower()
        if left in graph and right in graph:
            graph[left].add(right)
            graph[right].add(left)
    return graph


def _shortest_path(
    graph: dict[str, set[str]],
    start: str,
    goals: set[str],
    max_edges: int,
) -> list[str] | None:
    """Breadth-first path from ``start`` to any table in ``goals``."""
    if start in goals:
        return [start]
    queue: deque[list[str]] = deque([[start]])
    seen = {start}
    while queue:
        path = queue.popleft()
        if len(path) - 1 >= max_edges:
            continue
        for neighbour in graph.get(path[-1], ()): 
            if neighbour in seen:
                continue
            next_path = path + [neighbour]
            if neighbour in goals:
                return next_path
            seen.add(neighbour)
            queue.append(next_path)
    return None


def _add_bridges(
    selected: list[tuple[CatalogTable, str]], catalog
) -> list[tuple[CatalogTable, str, bool]]:
    """Add the shortest intermediate tables so the selection can be joined.

    Retrieval picks tables by meaning, not by graph shape: a question about
    female accused selects ``Personal`` and ``Gender`` but not the
    ``Physical`` table that actually carries ``GenderCode``. Without that
    bridge no valid join exists, so the selected set is completed through the
    relationship graph.

    The path length and the number of added tables are both capped. When no
    short path exists the selection is left as it is and plan validation fails
    loudly instead of inventing a join.
    """
    base = [(table, reason, False) for table, reason in selected]
    if len(selected) <= 1:
        return base

    graph = _adjacency(catalog)
    chosen: dict[str, CatalogTable] = {
        table.name.lower(): table for table, _ in selected
    }
    connected: set[str] = {selected[0][0].name.lower()}
    added: list[tuple[CatalogTable, str, bool]] = []

    for table, _ in selected[1:]:
        name = table.name.lower()
        if name in connected:
            continue
        path = _shortest_path(graph, name, connected, MAX_BRIDGE_EDGES)
        if path is None:
            continue
        for step in path[1:]:
            if step not in chosen:
                if len(added) >= MAX_BRIDGE_TABLES:
                    return base + added
                bridge = catalog.get_table(step)
                if bridge is None:  # pragma: no cover - catalog is consistent
                    return base + added
                chosen[step] = bridge
                added.append((bridge, BRIDGE_REASON, True))
            connected.add(step)

    return base + added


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


def _composite_between(
    selected: set[str], catalog
) -> list[RetrievedCompositeRelationship]:
    relations: list[RetrievedCompositeRelationship] = []
    for rel in catalog.composite_relationships:
        if rel.from_table.lower() in selected and rel.to_table.lower() in selected:
            relations.append(
                RetrievedCompositeRelationship(
                    from_table=rel.from_table,
                    to_table=rel.to_table,
                    pairs=[
                        JoinPair(from_column=a, to_column=b) for a, b in rel.pairs
                    ],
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

    selected: list[tuple[CatalogTable, str]] = []
    for requested in selection.tables:
        table = catalog.get_table(requested.table)
        if table is None:  # pragma: no cover - validate_selection already raised
            raise RetrievalValidationError(
                f"retrieval agent named unknown table {requested.table!r}"
            )
        selected.append((table, requested.reason))

    selected = _add_bridges(selected, catalog)
    tables = [
        _build_table(table, reason, is_bridge=is_bridge)
        for table, reason, is_bridge in selected
    ]

    selected_names = {table.name.lower() for table in tables}
    bridge_names = [table.name for table in tables if table.is_bridge]
    return RetrievalResult(
        original_question=question,
        tables=tables,
        relationships=_relationships_between(selected_names, catalog),
        composite_relationships=_composite_between(selected_names, catalog),
        business_rules=business_rules,
        domain_terms=domain_terms,
        ambiguity=selection.ambiguity,
        debug={
            "candidate_tables": [table.name for table in candidates],
            "candidate_distances": distances,
            "prompt_relationships": len(prompt_relationships),
            "bridge_tables": bridge_names,
            "retrieval_ms": retrieved_ms,
            "llm_ms": llm_ms,
        },
    )
