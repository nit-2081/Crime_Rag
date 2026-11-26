"""Understanding agent (Phase 4).

Resolves the current message against conversation history and interprets it
semantically. One LLM call, validated for shape only - the semantic content is
graded by ``scripts/verify_planning.py``, and binding to real columns happens in
the planner.
"""

from __future__ import annotations

from app.llm.provider_manager import get_manager
from app.prompts.context_prompt import build_messages
from app.schemas.query_models import UnderstandOutput, UnderstandingError

DEFAULT_MAX_TOKENS = 800


def understand(
    question: str,
    history: list[dict[str, str]],
    pending_clarification: str | None,
    domain_terms: dict[str, str],
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> UnderstandOutput:
    messages = build_messages(
        question, history, pending_clarification, domain_terms
    )
    result = get_manager().complete_structured(
        messages,
        UnderstandOutput,
        agent="understand",
        temperature=0.0,
        max_tokens=max_tokens,
    )

    if result.query_type != "out_of_scope" and not result.resolved_query.strip():
        raise UnderstandingError(
            "understanding step returned an empty resolved question"
        )
    if result.needs_clarification and not (result.clarification_question or "").strip():
        raise UnderstandingError(
            "understanding step asked for clarification without a question"
        )
    return result
