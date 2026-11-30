"""Persistent ChromaDB storage for knowledge chunks.

Rebuilds are isolated in :func:`rebuild_collection` so incremental updates can
be added later without touching the query path.
"""

from __future__ import annotations

from app.config.settings import get_settings


class VectorStoreError(RuntimeError):
    """ChromaDB is unavailable or a store operation failed."""


def _collection():
    try:
        import chromadb
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise VectorStoreError("chromadb is not installed") from exc

    settings = get_settings()
    try:
        client = chromadb.PersistentClient(path=settings.chroma_path_resolved)
        return client.get_or_create_collection(
            name=settings.chroma_collection,
            metadata={"hnsw:space": "cosine"},
        )
    except Exception as exc:  # noqa: BLE001 - chromadb raises its own types
        raise VectorStoreError(f"could not open the vector store: {exc}") from exc


def rebuild_collection(
    chunks: list[dict[str, str]],
    embeddings: list[list[float]],
) -> int:
    """Replace the whole collection with the given chunks. Returns the count."""
    collection = _collection()
    try:
        _delete_all(collection)
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreError(f"could not clear the vector store: {exc}") from exc
    upsert_chunks(chunks, embeddings)
    return len(chunks)


def upsert_chunks(chunks: list[dict[str, str]], embeddings: list[list[float]]) -> None:
    """Add or update chunks. Used by rebuilds and, later, incremental updates."""
    if not chunks:
        return
    collection = _collection()
    ids = [f"{chunk['source']}::{index}" for index, chunk in enumerate(chunks)]
    try:
        collection.upsert(
            ids=ids,
            documents=[chunk["text"] for chunk in chunks],
            metadatas=[
                {"source": chunk["source"], "heading": chunk.get("heading", "")}
                for chunk in chunks
            ],
            embeddings=embeddings,
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreError(f"could not store chunks: {exc}") from exc


def query(embedding: list[float], k: int) -> list[dict[str, str]]:
    """Return the ``k`` nearest chunks as ``[{text, source, heading}]``."""
    collection = _collection()
    try:
        result = collection.query(
            query_embeddings=[embedding],
            n_results=max(1, k),
            include=["documents", "metadatas"],
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreError(f"vector query failed: {exc}") from exc

    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    chunks: list[dict[str, str]] = []
    for text, metadata in zip(documents, metadatas):
        metadata = metadata or {}
        chunks.append(
            {
                "text": text or "",
                "source": str(metadata.get("source", "")),
                "heading": str(metadata.get("heading", "")),
            }
        )
    return chunks


def _delete_all(collection) -> None:
    """Clear the collection's contents without dropping its configuration."""
    existing = collection.get(include=[])
    ids = existing.get("ids") or []
    if ids:
        collection.delete(ids=ids)
