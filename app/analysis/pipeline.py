"""Turn pipeline (Phase 6).

One turn, end to end:

    plan (Phase 4) -> execute (Phase 5) -> analyze (Phase 6) -> persist

``plan_turn`` is called with ``persist_summary=False`` so the conversation stores
only the user message and the final answer, not the intermediate plan summary.
The final answer is persisted with the plan and result payload for later turns.

Failures raise. There is no fallback answer.
"""

from __future__ import annotations

from app.agents.result_analyzer import analyze
from app.memory.conversation_memory import ConversationStore, get_store
from app.planning.pipeline import OUT_OF_SCOPE_MESSAGE, plan_turn
from app.schemas.response_models import TurnResult
from app.sql.pipeline import execute_plan


def answer_turn(
    question: str,
    conversation_id: str | None = None,
    store: ConversationStore | None = None,
) -> TurnResult:
    store = store or get_store()

    outcome = plan_turn(
        question,
        conversation_id,
        store,
        persist_summary=False,
    )

    if outcome.plan is None:
        if outcome.clarification:
            return TurnResult(
                conversation_id=outcome.conversation_id,
                query_type=outcome.query_type,
                status="clarification",
                answer=outcome.clarification,
            )
        return TurnResult(
            conversation_id=outcome.conversation_id,
            query_type=outcome.query_type,
            status="out_of_scope",
            answer=OUT_OF_SCOPE_MESSAGE,
        )

    result = execute_plan(outcome.plan)
    answer = analyze(outcome.resolved_query, outcome.plan, result)

    store.append_message(
        outcome.conversation_id,
        "assistant",
        answer,
        payload={
            "query_type": outcome.query_type,
            "resolved_query": outcome.resolved_query,
            "plan": outcome.plan.model_dump(),
            "result": result.model_dump(),
        },
    )

    return TurnResult(
        conversation_id=outcome.conversation_id,
        query_type=outcome.query_type,
        status="ok",
        answer=answer,
        plan=outcome.plan,
        result=result,
    )
