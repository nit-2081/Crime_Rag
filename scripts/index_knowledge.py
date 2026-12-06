"""Index the knowledge base into ChromaDB.

Run after documents change:

    python scripts/index_knowledge.py

This is a full rebuild. The rebuild is isolated in
``vector_store.rebuild_collection`` so incremental indexing can be added later.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.knowledge.embeddings import embed_texts  # noqa: E402
from app.knowledge.loader import load_documents  # noqa: E402
from app.knowledge.splitter import split_documents  # noqa: E402
from app.knowledge.vector_store import rebuild_collection  # noqa: E402


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    documents = load_documents()
    print(f"Loaded {len(documents)} document(s)")

    chunks = split_documents(documents)
    print(f"Split into {len(chunks)} chunk(s)")
    if not chunks:
        print("Nothing to index.")
        return 0

    embeddings = embed_texts([chunk["text"] for chunk in chunks])
    print(f"Generated {len(embeddings)} embedding(s)")

    stored = rebuild_collection(chunks, embeddings)
    print(f"Indexed {stored} chunk(s) into the vector store")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
