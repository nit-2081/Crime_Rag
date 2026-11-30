"""Generate embeddings with Ollama (``nomic-embed-text`` by default)."""

from __future__ import annotations

import httpx

from app.config.settings import get_settings

DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"


class EmbeddingError(RuntimeError):
    """Ollama could not produce embeddings."""


def _settings() -> tuple[str, str, int]:
    settings = get_settings()
    model = settings.embedding_model.strip() or DEFAULT_EMBEDDING_MODEL
    return settings.ollama_base_url.rstrip("/"), model, settings.llm_timeout_seconds


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts; returns one vector per input in order."""
    if not texts:
        return []

    base_url, model, timeout = _settings()
    try:
        response = httpx.post(
            f"{base_url}/api/embed",
            json={"model": model, "input": texts},
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        raise EmbeddingError(f"Ollama embeddings request failed: {exc}") from exc

    if response.status_code == 404:
        return [_embed_one(text, base_url, model, timeout) for text in texts]

    try:
        response.raise_for_status()
        vectors = response.json().get("embeddings") or []
    except (httpx.HTTPError, ValueError) as exc:
        raise EmbeddingError(f"Ollama embeddings failed: {exc}") from exc

    if len(vectors) != len(texts):
        raise EmbeddingError("Ollama returned an unexpected number of embeddings")
    return vectors


def _embed_one(text: str, base_url: str, model: str, timeout: int) -> list[float]:
    """Fallback for older Ollama servers that only expose ``/api/embeddings``."""
    try:
        response = httpx.post(
            f"{base_url}/api/embeddings",
            json={"model": model, "prompt": text},
            timeout=timeout,
        )
        response.raise_for_status()
        vector = response.json().get("embedding") or []
    except (httpx.HTTPError, ValueError) as exc:
        raise EmbeddingError(f"Ollama embeddings failed: {exc}") from exc
    if not vector:
        raise EmbeddingError("Ollama returned an empty embedding")
    return vector
