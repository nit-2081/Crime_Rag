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
AUTO_BRIDGE_EXCLUSIONS = {"tblcadb_modusoperandi"}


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


def _adjacency(catalog) -> dict[str, list[str]]:
    """Undirected table graph, neighbours ordered by relationship strength.

    Breadth-first search takes the first path it finds, so neighbour order is a
    tie-break. Verified composite edges must win over inferred single-column
    edges; otherwise an unrelated lookup reachable in the same number of hops
    can be reported as a "bridge".
    """
    ranked: dict[str, dict[str, tuple[int, str]]] = {
        name.lower(): {} for name in catalog.tables
    }

    def link(left: str, right: str, rank: int) -> None:
        if left not in ranked or right not in ranked:
            return
        for source, target in ((left, right), (right, left)):
            current = ranked[source].get(target)
            if current is None or rank < current[0]:
                ranked[source][target] = (rank, target)

    for rel in catalog.composite_relationships:
        rank = 0 if rel.source == "analyst" else 2
        link(rel.from_table.lower(), rel.to_table.lower(), rank)
    for rel in catalog.relationships:
        rank = 1 if rel.source == "analyst" else 3
        link(rel.from_table.lower(), rel.to_table.lower(), rank)

    return {
        name: [target for _rank, target in sorted(neighbours.values())]
        for name, neighbours in ranked.items()
    }


def _shortest_path(
    graph: dict[str, list[str]],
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


def _components(selected: set[str], catalog) -> list[set[str]]:
    """Group the selected tables into connected components."""
    parent = {name: name for name in selected}

    def find(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for rel in (*catalog.relationships, *catalog.composite_relationships):
        left, right = rel.from_table.lower(), rel.to_table.lower()
        if left in selected and right in selected:
            parent[find(left)] = find(right)

    groups: dict[str, set[str]] = {}
    for name in selected:
        groups.setdefault(find(name), set()).add(name)
    return list(groups.values())


def _best_path(
    graph: dict[str, list[str]],
    sources: set[str],
    goals: set[str],
    max_edges: int,
) -> list[str] | None:
    """Shortest path from any source table to any goal table."""
    best: list[str] | None = None
    for start in sorted(sources):
        path = _shortest_path(graph, start, goals, max_edges)
        if path is None:
            continue
        if best is None or len(path) < len(best):
            best = path
            if len(path) == 2:  # a direct edge cannot be beaten
                break
    return best


def _add_bridges(
    selected: list[tuple[CatalogTable, str]], catalog
) -> list[tuple[CatalogTable, str, bool]]:
    """Add the intermediate tables needed to make the selection joinable.

    Retrieval picks tables by meaning, not by graph shape: a question about
    female accused selects ``Personal`` and ``Gender`` but not the ``Physical``
    table that actually carries ``GenderCode``. Without that bridge no valid
    join exists, so the selected set is completed through the relationship
    graph.

    Components are merged from the largest one outwards, and a bridge is added
    only when it lies on a path between two components. That keeps an unrelated
    lookup which happens to sit one hop from a shared hub out of the plan.

    The path length and the number of added tables are both capped. When no
    short path exists the selection is left as it is and plan validation fails
    loudly instead of inventing a join.
    """
    base = [(table, reason, False) for table, reason in selected]
    if len(selected) <= 1:
        return base

    chosen: dict[str, CatalogTable] = {
        table.name.lower(): table for table, _ in selected
    }
    # ModusOperandi contains person-level, multi-valued crime codes. It is not
    # a valid substitute for the case-level PCI classification path. Keep it
    # available when explicitly selected, but never introduce it just because
    # a graph path happens to be short.
    graph = _adjacency(catalog)
    for name in AUTO_BRIDGE_EXCLUSIONS - set(chosen):
        graph.pop(name, None)
        for neighbours in graph.values():
            neighbours[:] = [neighbor for neighbor in neighbours if neighbor != name]

    components = _components(set(chosen), catalog)
    if len(components) <= 1:
        return base

    # Grow the largest component so the fewest bridges are needed.
    components.sort(key=lambda group: (-len(group), sorted(group)))
    merged = set(components[0])
    added: list[tuple[CatalogTable, str, bool]] = []

    for component in components[1:]:
        path = _best_path(graph, component, merged, MAX_BRIDGE_EDGES)
        if path is None:
            continue
        for step in path[1:-1]:
            if step in chosen:
                continue
            if len(added) >= MAX_BRIDGE_TABLES:
                return base + added
            bridge = catalog.get_table(step)
            if bridge is None:  # pragma: no cover - catalog is consistent
                return base + added
            chosen[step] = bridge
            added.append((bridge, BRIDGE_REASON, True))
        merged.update(component)
        merged.update(path[1:-1])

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


LOOKUP_REASON = "Lookup table for a coded filter column."
REQUIRED_TABLE_REASON = "Required table for an interpreted group-by dimension."


def _with_tables(
    retrieval: RetrievalResult, tables: list[RetrievedTable], catalog
) -> RetrievalResult:
    """Rebuild the relationship view over an expanded table list."""
    selected_names = {table.name.lower() for table in tables}
    return retrieval.model_copy(
        update={
            "tables": tables,
            "relationships": _relationships_between(selected_names, catalog),
            "composite_relationships": _composite_between(selected_names, catalog),
        }
    )


def _bridged_tables(
    tables: list[RetrievedTable], catalog
) -> list[RetrievedTable]:
    """Append the bridge tables needed to make ``tables`` joinable.

    ``_add_bridges`` is idempotent: an already-connected set comes back
    unchanged, and only the tables it newly discovered are appended here. The
    result therefore never contains a duplicate, and this helper cannot recurse.
    """
    existing = {table.name.lower() for table in tables}
    catalog_tables: list[tuple[CatalogTable, str]] = []
    for table in tables:
        catalog_table = catalog.get_table(table.name)
        if catalog_table is not None:
            catalog_tables.append((catalog_table, table.reason))

    completed = list(tables)
    for table, bridge_reason, is_bridge in _add_bridges(catalog_tables, catalog):
        if not is_bridge or table.name.lower() in existing:
            continue
        completed.append(_build_table(table, bridge_reason, is_bridge=True))
        existing.add(table.name.lower())
    return completed


def complete_bridges(retrieval: RetrievalResult) -> RetrievalResult:
    """Return retrieval with the bridge tables its selection needs.

    Used when tables are added after retrieval (by the planner or by a repair
    step): the expanded set must be completed through the relationship graph
    again, or a dimension table can sit in a component the case row cannot
    reach.
    """
    catalog = get_catalog()
    tables = _bridged_tables(list(retrieval.tables), catalog)
    if len(tables) == len(retrieval.tables):
        return retrieval
    return _with_tables(retrieval, tables, catalog)


def augment_with_tables(
    retrieval: RetrievalResult,
    table_names: list[str],
    *,
    reason: str = REQUIRED_TABLE_REASON,
) -> RetrievalResult:
    """Return retrieval with specific catalog tables, links and bridges added.

    The planner adds tables by meaning, so an added dimension can land in a
    different connected component than the case row: ``Gender`` needs
    ``tblCADB_Physical``, and ``tblCADB_Physical`` reaches ``tblCADB_PCI`` only
    through ``tblCADB_Personal``. Retrieval completes its own selection with
    ``_add_bridges``; the expanded set is completed the same way here so the
    planner never receives tables it cannot join.
    """
    catalog = get_catalog()
    existing = {table.name.lower() for table in retrieval.tables}
    tables = list(retrieval.tables)
    for name in table_names:
        table = catalog.get_table(name)
        if table is None or table.name.lower() in existing:
            continue
        tables.append(_build_table(table, reason, is_bridge=True))
        existing.add(table.name.lower())

    tables = _bridged_tables(tables, catalog)
    if len(tables) == len(retrieval.tables):
        return retrieval
    return _with_tables(retrieval, tables, catalog)


def augment_with_lookups(
    retrieval: RetrievalResult, lookup_table_names: list[str]
) -> RetrievalResult:
    """Add specific lookup tables needed by a coded filter.

    Used by the planner's repair when a coded column must be filtered through a
    lookup the first retrieval did not include. Only the named lookup tables are
    added, and the relationships are recomputed over the expanded set so the
    planner can join and validate against them.
    """
    return augment_with_tables(
        retrieval, lookup_table_names, reason=LOOKUP_REASON
    )
