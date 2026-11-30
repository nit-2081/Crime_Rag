"""Retrieve knowledge chunks relevant to a question."""

from __future__ import annotations

from app.knowledge.embeddings import EmbeddingError, embed_texts
from app.knowledge.vector_store import VectorStoreError, query


class RetrievalUnavailable(RuntimeError):
    """Retrieval could not run (embeddings or vector store unavailable)."""


def retrieve(question: str, k: int = 4) -> list[dict[str, str]]:
    """Return up to ``k`` chunks for ``question``.

    Raises :class:`RetrievalUnavailable` when the pipeline cannot run, so the
    caller can tell "no match" apart from "retrieval failed".
    """
    question = question.strip()
    if not question:
        return []

    try:
        embedding = embed_texts([question])[0]
    except EmbeddingError as exc:
        raise RetrievalUnavailable(str(exc)) from exc

    try:
        return query(embedding, k)
    except VectorStoreError as exc:
        raise RetrievalUnavailable(str(exc)) from exc
