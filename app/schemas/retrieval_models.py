"""Pydantic models for the Knowledge Retrieval component."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ChunkKind = Literal[
    "documentation",
    "schema",
    "relationships",
    "business_rules",
    "master_data",
]

RetrievalStatus = Literal["ok", "empty", "failed", "disabled"]


class RetrievedChunk(BaseModel):
    """One knowledge chunk returned to the next pipeline component."""

    text: str = ""
    source: str = ""
    heading: str = ""
    kind: ChunkKind = "documentation"
    score: float = 0.0
    matched_queries: list[str] = Field(default_factory=list)


class KnowledgeRetrievalResult(BaseModel):
    """Retrieved knowledge and the queries that produced it."""

    status: RetrievalStatus = "empty"
    queries: list[str] = Field(default_factory=list)
    chunks: list[RetrievedChunk] = Field(default_factory=list)
