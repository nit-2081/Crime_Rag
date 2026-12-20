"""Knowledge Retrieval component (Phase 3 - Component 2).

Consumes the Question Understanding output and retrieves relevant knowledge
from the existing Chroma collection. It reuses ``app.knowledge.retriever`` and
does not change the existing RAG path.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

from app.config.settings import get_settings
from app.knowledge.retriever import RetrievalUnavailable, retrieve
from app.schemas.retrieval_models import (
    ChunkKind,
    KnowledgeRetrievalResult,
    RetrievedChunk,
)
from app.schemas.understanding_models import ExtractedFilter, QuestionUnderstanding

logger = logging.getLogger("app.agents.knowledge_retrieval")

DEFAULT_FINAL_LIMIT = 8
MAX_MASTER_DATA_CHUNKS = 2
RRF_K = 60
MIN_MARKDOWN_CHARS = 120
RELATIONSHIP_SLOTS = 2
_PREVIEW_CHARS = 140
_EXCLUDED_LINE = re.compile(r"^-\s+`([^`]+)`")

_RELATIONSHIP_QUERY = (
    "database relationships person case FIR PID PCI "
    "tblCADB_Personal tblCADB_PCI join columns"
)
_RELATIONSHIP_DBML_QUERY = (
    "Database relationships between tables documented schema declares no "
    "foreign-key constraints tblCADB_Personal tblCADB_PCI PID SNo"
)
_RELATIONSHIP_WORDS = (
    "relationship",
    "relationships",
    "connect",
    "connected",
    "connection",
    "join",
    "joined",
    "link",
    "linked",
    "associated",
    "association",
)
_PERSON_WORDS = (
    "person",
    "persons",
    "people",
    "pid",
    "pci",
    "accused",
    "victim",
    "complainant",
)
_CASE_WORDS = ("case", "cases", "fir", "firs")
_MASTER_DATA_WORDS = (
    "master data",
    "mapping",
    "represent",
    "lookup",
    "reference",
    "meaning",
    "decode",
)
_SENSITIVE_MARKERS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "salt",
    "hash",
)
_SQL_TYPES = (
    "nvarchar|varchar|nchar|char|int|smallint|bigint|tinyint|numeric|decimal|"
    "datetime2|smalldatetime|datetime|date|time|bit|ntext|text|float|real|"
    "money|uniqueidentifier|varbinary|binary|xml|max"
)
_DECLARATION = re.compile(
    rf"^\s*([\[\]`\"'\w ]+?)\s+(?:{_SQL_TYPES})\b",
    re.IGNORECASE,
)


def _understanding_text(
    understanding: QuestionUnderstanding,
    message: str | None = None,
) -> str:
    parts: list[str] = [
        understanding.resolved_question,
        message or "",
        *understanding.entities,
        *understanding.group_by,
        understanding.aggregation_target,
    ]
    for item in understanding.filters:
        parts.extend([item.concept, item.value, item.value_to, *item.values])
    return " ".join(part for part in parts if part).casefold()


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(
        re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text)
        for term in terms
    )


def _needs_relationship_evidence(
    understanding: QuestionUnderstanding,
    message: str | None = None,
) -> bool:
    text = _understanding_text(understanding, message)
    if _contains_any(text, _RELATIONSHIP_WORDS):
        return True
    return _contains_any(text, _PERSON_WORDS) and _contains_any(text, _CASE_WORDS)


def _needs_master_data(
    understanding: QuestionUnderstanding,
    message: str | None = None,
) -> bool:
    text = _understanding_text(understanding, message)
    return "code" in text or _contains_any(text, _MASTER_DATA_WORDS)


def _filter_text(item: ExtractedFilter) -> str:
    concept = item.concept.strip()
    value = item.value.strip()
    if item.operator == "between":
        parts = [concept, value, item.value_to.strip()]
    elif item.operator == "in" and item.values:
        parts = [concept, *(entry.strip() for entry in item.values)]
    elif item.operator == "equals":
        parts = [concept, value]
    else:
        parts = [concept, item.operator.replace("_", " "), value]
    return " ".join(part for part in parts if part)


def build_retrieval_queries(
    understanding: QuestionUnderstanding,
    message: str | None = None,
) -> list[str]:
    """Build unique retrieval queries from Component 1's output."""
    candidates: list[str] = [understanding.resolved_question, message or ""]

    detail_parts: list[str] = [*understanding.entities]
    detail_parts.extend(_filter_text(item) for item in understanding.filters)
    detail_parts.extend(understanding.group_by)
    if understanding.aggregation != "none":
        detail_parts.append(understanding.aggregation)
        if understanding.aggregation_target:
            detail_parts.append(understanding.aggregation_target)
    detail_query = " ".join(part for part in detail_parts if part)
    if detail_query:
        candidates.append(detail_query)

    if _needs_relationship_evidence(understanding, message):
        candidates.append(_RELATIONSHIP_QUERY)
        candidates.append(_RELATIONSHIP_DBML_QUERY)

    queries: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        query = " ".join((candidate or "").split())
        key = query.casefold()
        if query and key not in seen:
            seen.add(key)
            queries.append(query)
    return queries


def _chunk_kind(source: str, heading: str) -> ChunkKind:
    name = source.casefold()
    if name.endswith(".sql"):
        return "master_data"
    if name.endswith(".dbml"):
        if heading.casefold().startswith("relationships"):
            return "relationships"
        return "schema"
    if "relationships" in name:
        return "relationships"
    if "business rules" in name:
        return "business_rules"
    return "documentation"


@lru_cache(maxsize=1)
def _excluded_tables() -> frozenset[str]:
    path = get_settings().knowledge_base_path_resolved / "excludeded_tables.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("Excluded tables document not found: %s", path)
        return frozenset()
    return frozenset(
        match.group(1).strip().casefold()
        for line in text.splitlines()
        if (match := _EXCLUDED_LINE.match(line.strip()))
    )


def _is_excluded_heading(heading: str) -> bool:
    excluded = _excluded_tables()
    if not excluded:
        return False

    name = heading.strip().strip("`").casefold()
    if name.startswith("dbo."):
        name = name[4:]
    if name in excluded:
        return True

    for token in re.findall(r"`([^`]+)`", heading):
        token_name = token.strip().casefold()
        if token_name.startswith("dbo."):
            token_name = token_name[4:]
        if token_name in excluded:
            return True
    return False


def _is_sensitive_column(name: str) -> bool:
    normalized = name.strip().strip("[]`'\"").casefold()
    return any(marker in normalized for marker in _SENSITIVE_MARKERS)


def _mentions_table(heading: str, question_text: str) -> bool:
    """True when the master-data table name is named in the question.

    Matching ignores case, underscores and spaces, and tolerates omitted
    short abbreviations (for example ``district afis`` matches
    ``District_PS_AFIS``).
    """
    name = heading.strip().strip("`").casefold()
    if name.startswith("dbo."):
        name = name[4:]
    if not name:
        return False

    heading_tokens = [token for token in re.split(r"[^0-9a-z]+", name) if token]
    question_tokens = [
        token
        for token in re.split(r"[^0-9a-z]+", question_text.casefold())
        if token
    ]
    if not heading_tokens or not question_tokens:
        return False

    def matches(token: str) -> bool:
        return any(
            word == token or word.startswith(token)
            for word in question_tokens
        )

    significant = [token for token in heading_tokens if len(token) >= 3]
    if significant:
        return all(matches(token) for token in significant)
    return any(matches(token) for token in heading_tokens)


def _sanitize_text(text: str) -> str:
    """Drop sensitive columns and their values from a retrieved chunk.

    Handles master-data ``Columns:`` lists, ``Name=value`` record cells,
    DBML/SQL column declarations and Markdown table rows. Only the offending
    column or row is removed, never the whole table.
    """
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()

        if stripped.casefold().startswith("columns:"):
            prefix, _, values = line.partition(":")
            columns = [column.strip() for column in values.split(",") if column.strip()]
            safe_columns = [
                column for column in columns if not _is_sensitive_column(column)
            ]
            lines.append(f"{prefix}: {', '.join(safe_columns)}")
            continue

        if stripped.startswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            first_cell = cells[0].partition("=")[0] if cells else ""
            if first_cell and _is_sensitive_column(first_cell):
                continue
            lines.append(line)
            continue

        if "=" in line:
            safe_cells = []
            for cell in line.split(" | "):
                name = cell.partition("=")[0]
                if _is_sensitive_column(name):
                    continue
                safe_cells.append(cell)
            if safe_cells:
                lines.append(" | ".join(safe_cells))
            continue

        declaration = _DECLARATION.match(line)
        if declaration and _is_sensitive_column(declaration.group(1)):
            continue

        lines.append(line)
    return "\n".join(lines)


def _fuse_results(queries: list[str], candidate_k: int) -> list[RetrievedChunk]:
    """Retrieve per query, drop duplicates/excluded tables and apply RRF."""
    scores: dict[tuple[str, str, str], float] = {}
    matched: dict[tuple[str, str, str], list[str]] = {}

    for query in queries:
        results = retrieve(query, k=candidate_k)
        for rank, chunk in enumerate(results, start=1):
            source = str(chunk.get("source", ""))
            heading = str(chunk.get("heading", ""))
            if _is_excluded_heading(heading):
                continue
            text = str(chunk.get("text", ""))
            text = _sanitize_text(text)
            if not text.strip():
                continue
            key = (source, heading, text)
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            matched_queries = matched.setdefault(key, [])
            if query not in matched_queries:
                matched_queries.append(query)

    fused = [
        RetrievedChunk(
            text=text,
            source=source,
            heading=heading,
            kind=_chunk_kind(source, heading),
            score=scores[(source, heading, text)],
            matched_queries=matched[(source, heading, text)],
        )
        for source, heading, text in scores
    ]
    fused.sort(key=lambda item: (-item.score, item.source.casefold(), item.heading.casefold()))
    return fused


def _is_usable_chunk(chunk: RetrievedChunk) -> bool:
    if chunk.kind in {"schema", "master_data"}:
        return True
    return len(" ".join(chunk.text.split())) >= MIN_MARKDOWN_CHARS


def _select_chunks(
    chunks: list[RetrievedChunk],
    limit: int,
    *,
    needs_relationship: bool,
    needs_master_data: bool,
    question_text: str,
) -> list[RetrievedChunk]:
    if needs_master_data:
        master_limit = MAX_MASTER_DATA_CHUNKS
    elif needs_relationship:
        master_limit = 0
    else:
        master_limit = 1

    usable = [chunk for chunk in chunks if _is_usable_chunk(chunk)]
    fallback = [chunk for chunk in chunks if not _is_usable_chunk(chunk)]

    selected_keys: set[tuple[str, str, str]] = set()
    selected: list[RetrievedChunk] = []
    master_data_count = 0

    def add(chunk: RetrievedChunk) -> bool:
        nonlocal master_data_count
        if len(selected) >= limit:
            return False
        if _is_excluded_heading(chunk.heading):
            return False
        key = (chunk.source, chunk.heading, chunk.text)
        if key in selected_keys:
            return False
        if chunk.kind == "master_data":
            if master_data_count >= master_limit:
                return False
            if not needs_master_data and not _mentions_table(
                chunk.heading, question_text
            ):
                return False
        selected_keys.add(key)
        selected.append(chunk)
        if chunk.kind == "master_data":
            master_data_count += 1
        return True

    if needs_relationship:
        relationship_pool = [
            chunk for chunk in usable if chunk.kind == "relationships"
        ]
        if not relationship_pool:
            relationship_pool = [
                chunk for chunk in fallback if chunk.kind == "relationships"
            ]

        markdown_relationship = next(
            (
                chunk
                for chunk in relationship_pool
                if not chunk.source.casefold().endswith(".dbml")
            ),
            None,
        )
        dbml_relationship = next(
            (
                chunk
                for chunk in relationship_pool
                if chunk.source.casefold().endswith(".dbml")
            ),
            None,
        )
        for chunk in (markdown_relationship, dbml_relationship):
            if chunk is not None:
                add(chunk)

        for chunk in relationship_pool:
            relationship_count = sum(
                1 for item in selected if item.kind == "relationships"
            )
            if relationship_count >= RELATIONSHIP_SLOTS:
                break
            add(chunk)

    for chunk in usable:
        add(chunk)
        if len(selected) >= limit:
            break

    for chunk in fallback:
        add(chunk)
        if len(selected) >= limit:
            break

    return [
        chunk
        for chunk in chunks
        if (chunk.source, chunk.heading, chunk.text) in selected_keys
    ]


def _preview(text: str) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= _PREVIEW_CHARS:
        return clean
    return clean[: _PREVIEW_CHARS - 1] + "\u2026"


def display_retrieval(result: KnowledgeRetrievalResult) -> None:
    """Print retrieval status and chunk headers for terminal inspection."""
    lines = [
        "========== KNOWLEDGE RETRIEVAL ==========",
        f"Status: {result.status}",
        "Queries:",
    ]
    if result.queries:
        lines.extend(f"  {index}. {query}" for index, query in enumerate(result.queries, start=1))
    else:
        lines.append("  (none)")
    lines.append(f"Chunks: {len(result.chunks)}")
    for index, chunk in enumerate(result.chunks, start=1):
        lines.append(
            f"[{index}] {chunk.source} > {chunk.heading} [{chunk.kind}]"
        )
        lines.append(f"    {_preview(chunk.text)}")
    lines.append("=========================================")
    print("\n".join(lines), flush=True)


def retrieve_knowledge(
    understanding: QuestionUnderstanding,
    message: str | None = None,
    *,
    limit: int = DEFAULT_FINAL_LIMIT,
) -> KnowledgeRetrievalResult:
    """Retrieve knowledge chunks for a classified database question."""
    limit = max(1, limit)
    queries = build_retrieval_queries(understanding, message)

    if not get_settings().rag_enabled:
        result = KnowledgeRetrievalResult(status="disabled", queries=queries)
        display_retrieval(result)
        return result

    if not queries:
        result = KnowledgeRetrievalResult(status="empty", queries=queries)
        display_retrieval(result)
        return result

    needs_relationship = _needs_relationship_evidence(understanding, message)
    needs_master_data = _needs_master_data(understanding, message)
    question_text = _understanding_text(understanding, message)
    candidate_k = max(limit * 3, 16)
    try:
        fused = _fuse_results(queries, candidate_k)
    except RetrievalUnavailable as exc:
        logger.warning("Knowledge retrieval unavailable: %s", exc)
        result = KnowledgeRetrievalResult(status="failed", queries=queries)
        display_retrieval(result)
        return result

    chunks = _select_chunks(
        fused,
        limit,
        needs_relationship=needs_relationship,
        needs_master_data=needs_master_data,
        question_text=question_text,
    )

    if not chunks and fused:
        expanded_k = max(candidate_k * 4, 64)
        while not chunks and expanded_k <= 256:
            try:
                expanded_fused = _fuse_results(queries, expanded_k)
            except RetrievalUnavailable as exc:
                logger.warning("Knowledge retrieval fallback unavailable: %s", exc)
                break
            chunks = _select_chunks(
                expanded_fused,
                limit,
                needs_relationship=needs_relationship,
                needs_master_data=needs_master_data,
                question_text=question_text,
            )
            expanded_k *= 2

    result = KnowledgeRetrievalResult(
        status="ok" if chunks else "empty",
        queries=queries,
        chunks=chunks,
    )
    display_retrieval(result)
    return result
