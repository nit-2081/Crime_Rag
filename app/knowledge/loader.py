"""Load knowledge base documents for retrieval.

Markdown documents come from ``knowledge_base/documents``, the DBML schema from
``knowledge_base/schema`` and master-data SQL files from
``knowledge_base/master_data``.
"""

from __future__ import annotations

from pathlib import Path

from app.config.settings import get_settings


def _read(directory: Path, pattern: str) -> list[dict[str, str]]:
    if not directory.is_dir():
        return []
    documents: list[dict[str, str]] = []
    for path in sorted(directory.glob(pattern), key=lambda item: item.name.lower()):
        text = path.read_text(encoding="utf-8").strip()
        if text:
            documents.append({"source": path.name, "text": text})
    return documents


def load_documents() -> list[dict[str, str]]:
    """Return ``[{source, text}]`` for Markdown docs, DBML and master data."""
    settings = get_settings()
    directory = settings.knowledge_base_path_resolved
    if not directory.is_dir():
        raise FileNotFoundError(f"Knowledge base directory not found: {directory}")

    documents = _read(directory, "*.md")
    documents.extend(_read(settings.knowledge_base_schema_path_resolved, "*.dbml"))
    documents.extend(
        _read(settings.knowledge_base_master_data_path_resolved, "*.sql")
    )
    return documents
