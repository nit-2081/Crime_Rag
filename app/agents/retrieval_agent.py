"""Retrieval agent (Phase 3).

One structured LLM call decides which tables are relevant to the question.
Nothing is shortlisted or substituted in code, and the model is not asked for
joins: the architecture assigns join-path selection to the Phase 4 planner, and
retrieval simply reports the relationships it retrieved.

The model may answer with a catalog label (``T3``) or the exact table name. The
single deterministic step resolves that answer against the candidate catalog:
an unknown table raises ``RetrievalValidationError`` and the request fails.

That check is not a fallback. Deliberately: no "use the top semantic hit
instead", no dropping unknown tables, no second attempt with a different
provider. If the model is unavailable or wrong, the caller sees an error.
"""

from __future__ import annotations

import difflib
import re
from typing import Literal

from pydantic import Field, create_model

from app.knowledge.schema_catalog import CatalogTable, Relationship
from app.llm.provider_manager import get_manager
from app.prompts.retrieval_prompt import build_messages
from app.schemas.agent_models import RetrievalSelection, SelectedTable
from app.schemas.query_models import RetrievalValidationError

DEFAULT_MAX_TOKENS = 500

_TABLE_LABEL = re.compile(r"^T(\d+)$", re.IGNORECASE)


def _suggest(value: str, options: list[str]) -> str:
    matches = difflib.get_close_matches(value, options, n=3, cutoff=0.6)
    return f" (did you mean: {', '.join(matches)})" if matches else ""


def resolve_table(value: str, tables: list[CatalogTable]) -> CatalogTable:
    """Resolve a ``T<n>`` label or exact name to a candidate table, or raise."""
    wanted = value.strip()

    for table in tables:
        if table.name.lower() == wanted.lower():
            return table

    match = _TABLE_LABEL.match(wanted)
    if match:
        index = int(match.group(1))
        if 1 <= index <= len(tables):
            return tables[index - 1]
        valid = ", ".join(f"T{i}" for i in range(1, len(tables) + 1))
        raise RetrievalValidationError(
            f"retrieval agent returned table label {value!r} but the catalog "
            f"block only contains {valid}"
        )

    raise RetrievalValidationError(
        f"retrieval agent named unknown table {value!r}"
        + _suggest(wanted, [table.name for table in tables])
    )


def validate_selection(
    selection: RetrievalSelection,
    tables: list[CatalogTable],
) -> RetrievalSelection:
    """Resolve the selected tables against the candidate catalog, or raise."""
    if not selection.tables:
        raise RetrievalValidationError(
            "retrieval agent selected no tables for the question"
        )

    resolved: list[SelectedTable] = []
    seen: set[str] = set()
    for requested in selection.tables:
        table = resolve_table(requested.table, tables)
        if table.name in seen:
            continue
        seen.add(table.name)
        resolved.append(SelectedTable(table=table.name, reason=requested.reason))

    return RetrievalSelection(tables=resolved, ambiguity=selection.ambiguity)


def _selection_model(tables: list[CatalogTable]):
    """Build a selection schema whose table names are an enum of the candidates.

    The enum constrains decoding, so the model cannot name a table that is not
    in the block it was given. This is a schema constraint, not a fallback.
    """
    names = tuple(table.name for table in tables)
    table_name = Literal.__getitem__(names)
    item = create_model(
        "SelectedTable",
        table=(table_name, Field(description="Table name from the catalog block.")),
        reason=(
            str,
            Field(default="", description="One short sentence on why it is needed."),
        ),
    )
    return create_model(
        "RetrievalSelection",
        tables=(
            list[item],
            Field(description="Tables needed, most important first."),
        ),
        ambiguity=(
            str | None,
            Field(
                default=None,
                description="Anything genuinely unclear, or null.",
            ),
        ),
    )


def select(
    question: str,
    tables: list[CatalogTable],
    relationships: list[Relationship],
    business_rules: list[str],
    domain_terms: dict[str, str],
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> RetrievalSelection:
    """Ask the model what it needs, then resolve its answer against the catalog."""
    messages = build_messages(
        question, tables, relationships, business_rules, domain_terms
    )
    raw = get_manager().complete_structured(
        messages,
        _selection_model(tables),
        agent="retrieval",
        temperature=0.0,
        max_tokens=max_tokens,
    )
    return validate_selection(raw, tables)
