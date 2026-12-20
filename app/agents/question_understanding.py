"""Question Understanding component (Phase 3 - Component 1).

Classifies the user's current message and extracts the details needed by later
components. It uses one structured call through the existing provider manager;
there is no LangGraph and no separate LLM provider.
"""

from __future__ import annotations

from app.llm.provider_manager import get_manager
from app.prompts.question_understanding_prompt import build_messages
from app.schemas.understanding_models import ExtractedFilter, QuestionUnderstanding

DEFAULT_MAX_TOKENS = 800

_CLARIFICATION_FALLBACK = (
    "Could you clarify what you would like to know about the crime records?"
)


def _clean_filters(filters: list[ExtractedFilter]) -> list[ExtractedFilter]:
    cleaned: list[ExtractedFilter] = []
    for item in filters:
        concept = item.concept.strip()
        value = item.value.strip()
        values = [entry.strip() for entry in item.values if entry and entry.strip()]
        value_to = item.value_to.strip()
        if not concept and not value and not values and not value_to:
            continue
        cleaned.append(
            item.model_copy(
                update={
                    "concept": concept,
                    "value": value,
                    "values": values,
                    "value_to": value_to,
                }
            )
        )
    return cleaned


def _normalise(result: QuestionUnderstanding, message: str) -> QuestionUnderstanding:
    """Apply light shape rules; semantic quality is left to the prompt."""
    resolved = " ".join(result.resolved_question.split())
    clarification = " ".join(result.clarification_question.split())
    reason = " ".join(result.reason.split())

    if result.intent in {"database_query", "clarification_needed"} and not resolved:
        resolved = message.strip()
    if result.intent == "clarification_needed" and not clarification:
        clarification = _CLARIFICATION_FALLBACK
    if result.intent != "clarification_needed":
        clarification = ""

    if result.intent in {"database_query", "clarification_needed"}:
        entities = [entry.strip() for entry in result.entities if entry and entry.strip()]
        group_by = [entry.strip() for entry in result.group_by if entry and entry.strip()]
        filters = _clean_filters(result.filters)
        aggregation = result.aggregation
        aggregation_target = result.aggregation_target.strip()
        sort = result.sort
        limit = max(0, result.limit)
    else:
        entities = []
        group_by = []
        filters = []
        aggregation = "none"
        aggregation_target = ""
        sort = "none"
        limit = 0

    return result.model_copy(
        update={
            "resolved_question": resolved,
            "clarification_question": clarification,
            "reason": reason,
            "entities": entities,
            "filters": filters,
            "group_by": group_by,
            "aggregation": aggregation,
            "aggregation_target": aggregation_target,
            "sort": sort,
            "limit": limit,
        }
    )


def _format_filter(item: ExtractedFilter) -> str:
    if item.operator == "between":
        text = f"{item.concept} between {item.value} and {item.value_to}"
    elif item.operator == "in" and item.values:
        text = f"{item.concept} in [{', '.join(item.values)}]"
    else:
        parts = [item.concept, item.operator, item.value]
        text = " ".join(part for part in parts if part)
    return " ".join(text.split()) or "(empty)"


def display_understanding(
    message: str, result: QuestionUnderstanding
) -> None:
    """Print the classification result for terminal inspection."""
    entities = ", ".join(result.entities) or "(none)"
    filters = (
        "; ".join(_format_filter(item) for item in result.filters)
        if result.filters
        else "(none)"
    )
    group_by = ", ".join(result.group_by) or "(none)"

    lines = [
        "========== QUESTION UNDERSTANDING ==========",
        f"Question: {message.strip()}",
        f"Intent: {result.intent}",
        f"Resolved Question: {result.resolved_question or '(none)'}",
        f"Entities: {entities}",
        f"Filters: {filters}",
        f"Aggregation: {result.aggregation}",
        f"Group by: {group_by}",
    ]
    if result.clarification_question:
        lines.append(f"Clarification Question: {result.clarification_question}")
    lines.append(f"Reason: {result.reason or '(none)'}")
    lines.append("============================================")
    print("\n".join(lines), flush=True)


def understand_question(
    message: str,
    history: list[dict[str, str]] | None = None,
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> QuestionUnderstanding:
    """Classify ``message`` and extract database details from it."""
    messages = build_messages(message, history or [])
    result = get_manager().complete_structured(
        messages,
        QuestionUnderstanding,
        agent="understand",
        temperature=0.0,
        max_tokens=max_tokens,
    )
    return _normalise(result, message)
