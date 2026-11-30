"""Load Markdown documents from the knowledge base directory."""

from __future__ import annotations

from pathlib import Path

from app.config.settings import get_settings


def load_documents() -> list[dict[str, str]]:
    """Return ``[{source, text}]`` for every ``.md`` file, sorted by name."""
    directory = get_settings().knowledge_base_path_resolved
    if not directory.is_dir():
        raise FileNotFoundError(f"Knowledge base directory not found: {directory}")

    documents: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.md"), key=lambda item: item.name.lower()):
        text = path.read_text(encoding="utf-8").strip()
        if text:
            documents.append({"source": path.name, "text": text})
    return documents
