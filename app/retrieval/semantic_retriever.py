"""ChromaDB semantic retrieval over the knowledge layer.

Builds searchable documents from the schema catalog and business rules, indexes
them in a persistent ChromaDB collection, and exposes a similarity query.

Documents indexed:
* one per core/lookup table (name, aliases, description);
* one per core-table column (table, column, description, example);
* one per business rule and domain term.

Embeddings use the Ollama model configured in ``.env`` (``EMBEDDING_MODEL``).
Vector similarity is a supplement: structural validity is always decided by the
schema catalog, never by similarity alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import chromadb
from chromadb.utils import embedding_functions

from app.config.settings import get_settings
from app.knowledge.schema_catalog import SchemaCatalog, get_catalog
from app.knowledge.yaml_loader import load_business_rules, load_domain_terms

COLLECTION_NAME = "crime_knowledge"


@dataclass
class RetrievedDocument:
    doc_id: str
    text: str
    metadata: dict
    distance: float


def _persist_dir() -> str:
    settings = get_settings()
    path = Path(settings.chroma_persist_directory)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[2] / path
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def _embedding_function():
    settings = get_settings()
    return embedding_functions.OllamaEmbeddingFunction(
        url=f"{settings.ollama_base_url.rstrip('/')}/api/embeddings",
        model_name=settings.embedding_model,
    )


def _get_client() -> chromadb.ClientAPI:
    return chromadb.PersistentClient(path=_persist_dir())


def _build_documents(
    catalog: SchemaCatalog,
) -> tuple[list[str], list[str], list[dict]]:
    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict] = []

    for table in catalog.tables.values():
        if not (table.is_core or table.is_lookup):
            continue
        alias_text = ", ".join(table.aliases) if table.aliases else ""
        text = (
            f"Table {table.name}. "
            f"{'Aliases: ' + alias_text + '. ' if alias_text else ''}"
            f"{table.description}"
        ).strip()
        ids.append(f"table:{table.name}")
        documents.append(text)
        metadatas.append(
            {
                "kind": "table",
                "table": table.name,
                "is_core": table.is_core,
                "is_lookup": table.is_lookup,
            }
        )

        # Column documents for core tables only (richest signal).
        if not table.is_core:
            continue
        for col in table.columns.values():
            parts = [f"Column {col.name} of table {table.name}."]
            if col.description:
                parts.append(col.description)
            if col.example:
                parts.append(f"Example value: {col.example}.")
            ids.append(f"column:{table.name}.{col.name}")
            documents.append(" ".join(parts))
            metadatas.append(
                {
                    "kind": "column",
                    "table": table.name,
                    "column": col.name,
                    "data_type": col.data_type,
                }
            )

    for i, rule in enumerate(load_business_rules()):
        ids.append(f"rule:{i}")
        documents.append(rule)
        metadatas.append({"kind": "business_rule"})

    for term, definition in load_domain_terms().items():
        ids.append(f"term:{term}")
        documents.append(f"{term}: {definition}")
        metadatas.append({"kind": "domain_term", "term": term})

    return ids, documents, metadatas


def build_index(reset: bool = True) -> int:
    """Build (or rebuild) the Chroma collection. Returns the document count."""
    catalog = get_catalog()
    client = _get_client()

    if reset:
        try:
            client.delete_collection(COLLECTION_NAME)
        except Exception:  # noqa: BLE001 - absent collection is fine
            pass

    collection = client.get_or_create_collection(
        name=COLLECTION_NAME,
        embedding_function=_embedding_function(),
        metadata={"hnsw:space": "cosine"},
    )

    ids, documents, metadatas = _build_documents(catalog)
    # Batch to keep embedding requests reasonable.
    batch = 128
    for start in range(0, len(ids), batch):
        collection.add(
            ids=ids[start : start + batch],
            documents=documents[start : start + batch],
            metadatas=metadatas[start : start + batch],
        )
    return len(ids)


def _get_collection():
    client = _get_client()
    return client.get_collection(
        name=COLLECTION_NAME,
        embedding_function=_embedding_function(),
    )


def query(
    text: str,
    n_results: int = 5,
    where: dict | None = None,
) -> list[RetrievedDocument]:
    """Semantic search. ``where`` filters on document metadata (e.g. kind)."""
    collection = _get_collection()
    arguments: dict = {"query_texts": [text], "n_results": n_results}
    if where is not None:
        arguments["where"] = where
    result = collection.query(**arguments)
    docs: list[RetrievedDocument] = []
    ids = result.get("ids", [[]])[0]
    documents = result.get("documents", [[]])[0]
    metadatas = result.get("metadatas", [[]])[0]
    distances = result.get("distances", [[]])[0]
    for doc_id, document, metadata, distance in zip(
        ids, documents, metadatas, distances
    ):
        docs.append(
            RetrievedDocument(
                doc_id=doc_id,
                text=document,
                metadata=metadata or {},
                distance=distance,
            )
        )
    return docs


if __name__ == "__main__":
    count = build_index()
    print(f"Indexed {count} documents into '{COLLECTION_NAME}'.")
    print("\nSample query: 'physical appearance gender of a person'")
    for d in query("physical appearance gender of a person", n_results=5):
        print(f"  [{d.distance:.3f}] {d.doc_id} :: {d.text[:70]}")
