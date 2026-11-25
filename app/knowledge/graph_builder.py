"""NetworkX knowledge graph built from the schema catalog.

Nodes:
* table nodes (type="table") carrying description, flags and row count;
* column nodes (type="column") for core/lookup table columns, so column-level
  navigation is possible without exploding the graph to all 1,893 columns.

Edges:
* relationship edges (type="relationship") from the catalog, tagged with
  ``source`` (analyst/inferred) and ``confidence``;
* membership edges (type="has_column") linking a table to its column nodes.

The graph is rebuildable from DBML + YAML at any time and is held in process
(NetworkX), per the architecture's initial-implementation choice.
"""

from __future__ import annotations

from functools import lru_cache

import networkx as nx

from app.knowledge.schema_catalog import SchemaCatalog, get_catalog


def _table_node_id(table: str) -> str:
    return f"table:{table}"


def _column_node_id(table: str, column: str) -> str:
    return f"column:{table}.{column}"


def build_graph(catalog: SchemaCatalog | None = None) -> nx.MultiDiGraph:
    catalog = catalog or get_catalog()
    graph: nx.MultiDiGraph = nx.MultiDiGraph()

    # Table nodes.
    for table in catalog.tables.values():
        graph.add_node(
            _table_node_id(table.name),
            kind="table",
            name=table.name,
            description=table.description,
            is_core=table.is_core,
            is_lookup=table.is_lookup,
            row_count=table.row_count,
            primary_key=table.primary_key_columns,
        )

    # Column nodes for core and lookup tables only.
    for table in catalog.tables.values():
        if not (table.is_core or table.is_lookup):
            continue
        for col in table.columns.values():
            col_id = _column_node_id(table.name, col.name)
            graph.add_node(
                col_id,
                kind="column",
                name=col.name,
                table=table.name,
                data_type=col.data_type,
                is_primary_key=col.is_primary_key,
                description=col.description,
                example=col.example,
            )
            graph.add_edge(
                _table_node_id(table.name),
                col_id,
                kind="has_column",
            )

    # Relationship edges (table-to-table), tagged with provenance.
    for rel in catalog.relationships:
        from_id = _table_node_id(rel.from_table)
        to_id = _table_node_id(rel.to_table)
        if from_id not in graph or to_id not in graph:
            continue
        graph.add_edge(
            from_id,
            to_id,
            kind="relationship",
            from_column=rel.from_column,
            to_column=rel.to_column,
            source=rel.source,
            confidence=rel.confidence,
        )

    return graph


def neighbors(graph: nx.MultiDiGraph, table: str) -> list[dict]:
    """Return relationship edges touching a table, in both directions."""
    node = _table_node_id(table)
    results: list[dict] = []
    if node not in graph:
        return results
    for _, target, data in graph.out_edges(node, data=True):
        if data.get("kind") == "relationship":
            results.append(
                {
                    "direction": "out",
                    "table": graph.nodes[target]["name"],
                    "from_column": data["from_column"],
                    "to_column": data["to_column"],
                    "source": data["source"],
                    "confidence": data["confidence"],
                }
            )
    for source, _, data in graph.in_edges(node, data=True):
        if data.get("kind") == "relationship":
            results.append(
                {
                    "direction": "in",
                    "table": graph.nodes[source]["name"],
                    "from_column": data["from_column"],
                    "to_column": data["to_column"],
                    "source": data["source"],
                    "confidence": data["confidence"],
                }
            )
    return results


def find_join_paths(
    graph: nx.MultiDiGraph,
    source_table: str,
    target_table: str,
    cutoff: int = 3,
) -> list[list[str]]:
    """Return table-name paths between two tables, ignoring edge direction."""
    source = _table_node_id(source_table)
    target = _table_node_id(target_table)
    if source not in graph or target not in graph:
        return []

    undirected = nx.Graph()
    for u, v, data in graph.edges(data=True):
        if data.get("kind") == "relationship":
            undirected.add_edge(u, v)
    if source not in undirected or target not in undirected:
        return []

    paths: list[list[str]] = []
    for path in nx.all_simple_paths(undirected, source, target, cutoff=cutoff):
        paths.append([graph.nodes[n]["name"] for n in path])
    return paths


def graph_stats(graph: nx.MultiDiGraph) -> dict:
    table_nodes = [n for n, d in graph.nodes(data=True) if d.get("kind") == "table"]
    column_nodes = [n for n, d in graph.nodes(data=True) if d.get("kind") == "column"]
    rel_edges = [
        (u, v, d)
        for u, v, d in graph.edges(data=True)
        if d.get("kind") == "relationship"
    ]
    analyst = sum(1 for *_, d in rel_edges if d.get("source") == "analyst")
    inferred = sum(1 for *_, d in rel_edges if d.get("source") == "inferred")
    return {
        "table_nodes": len(table_nodes),
        "column_nodes": len(column_nodes),
        "relationship_edges": len(rel_edges),
        "edges_analyst": analyst,
        "edges_inferred": inferred,
    }


@lru_cache
def get_graph() -> nx.MultiDiGraph:
    return build_graph()


if __name__ == "__main__":
    import json

    g = get_graph()
    print(json.dumps(graph_stats(g), indent=2))
    print("\nNeighbors of tblCADB_Physical (first 6):")
    for n in neighbors(g, "tblCADB_Physical")[:6]:
        print(
            f"  {n['direction']:3} {n['table']:20} "
            f"{n['from_column']}->{n['to_column']} "
            f"[{n['source']} {n['confidence']}]"
        )
    print("\nJoin paths tblCADB_ModusOperandi -> CrimeMajor:")
    for p in find_join_paths(g, "tblCADB_ModusOperandi", "CrimeMajor")[:3]:
        print("  ", " -> ".join(p))
