"""Planning pipeline (Phase 4).

One turn, end to end:

    understand (LLM) -> retrieve (Chroma + LLM) -> plan (LLM) -> validate

Phase 7 will call ``plan_turn`` from a LangGraph node; nothing here knows about
FastAPI or SQL execution.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.agents.context_classifier import understand
from app.agents.query_planner import plan
from app.knowledge.knowledge_retriever import retrieve
from app.knowledge.yaml_loader import load_domain_terms
from app.memory.conversation_memory import ConversationStore, get_store
from app.schemas.query_models import QueryPlan, RetrievalResult, UnderstandOutput

OUT_OF_SCOPE_MESSAGE = (
    "This assistant answers questions about the crime records database."
)


@dataclass
class PlanningOutcome:
    conversation_id: str
    query_type: str
    resolved_query: str
    understanding: UnderstandOutput
    clarification: str | None = None
    plan: QueryPlan | None = None
    retrieval: RetrievalResult | None = None
    history: list[dict[str, str]] = field(default_factory=list)


def _retrieval_query(understanding: UnderstandOutput) -> str:
    """Resolved question plus the concepts it filters on.

    "how many accused are female" resolves to a question that never says the
    word "gender", but the Gender lookup table is what the filter binds to. The
    concepts the understanding step extracted are appended so semantic
    retrieval can find those tables.
    """
    concepts: list[str] = []
    seen: set[str] = set()

    def add(concept: str | None) -> None:
        if not concept:
            return
        key = concept.strip().lower()
        if key and key not in seen:
            seen.add(key)
            concepts.append(concept.strip())

    for item in understanding.filters:
        add(item.concept)
    for concept in understanding.group_by:
        add(concept)
    for order in understanding.order_by:
        add(order.concept)
    if understanding.aggregation is not None:
        add(understanding.aggregation.concept)

    if not concepts:
        return understanding.resolved_query
    question = understanding.resolved_query.strip().rstrip(".")
    return f"{question}. Filter concepts: {', '.join(concepts)}."


def _plan_summary(plan: QueryPlan) -> str:
    parts = [f"Planned {plan.intent} over {', '.join(plan.tables)}"]
    if plan.filters:
        described = ", ".join(
            f"{item.table}.{item.column} {item.operator} {item.value or item.values}"
            for item in plan.filters
        )
        parts.append(f"filtered by {described}")
    if plan.group_by:
        parts.append(
            "grouped by "
            + ", ".join(f"{item.table}.{item.column}" for item in plan.group_by)
        )
    return ". ".join(parts) + "."


def plan_turn(
    question: str,
    conversation_id: str | None = None,
    store: ConversationStore | None = None,
    *,
    history_limit: int = 6,
) -> PlanningOutcome:
    store = store or get_store()
    conversation_id = conversation_id or str(uuid.uuid4())
    store.ensure_conversation(conversation_id)

    history = store.recent_messages(conversation_id, history_limit)
    pending = store.pending_clarification(conversation_id)

    understanding = understand(
        question,
        history,
        pending,
        load_domain_terms(),
    )
    store.append_message(conversation_id, "user", question)

    if understanding.query_type == "out_of_scope":
        store.append_message(conversation_id, "assistant", OUT_OF_SCOPE_MESSAGE)
        return PlanningOutcome(
            conversation_id=conversation_id,
            query_type=understanding.query_type,
            resolved_query=understanding.resolved_query,
            understanding=understanding,
            history=history,
        )

    if understanding.needs_clarification:
        clarification = (
            understanding.clarification_question
            or "Could you clarify what you are looking for?"
        )
        store.set_pending_clarification(conversation_id, clarification)
        store.append_message(conversation_id, "assistant", clarification)
        return PlanningOutcome(
            conversation_id=conversation_id,
            query_type=understanding.query_type,
            resolved_query=understanding.resolved_query,
            understanding=understanding,
            clarification=clarification,
            history=history,
        )

    retrieval = retrieve(_retrieval_query(understanding))
    query_plan = plan(question, understanding, retrieval)

    store.set_pending_clarification(conversation_id, None)
    store.append_message(
        conversation_id,
        "assistant",
        _plan_summary(query_plan),
        payload={
            "plan": query_plan.model_dump(),
            "retrieved_tables": [table.name for table in retrieval.tables],
        },
    )

    return PlanningOutcome(
        conversation_id=conversation_id,
        query_type=understanding.query_type,
        resolved_query=understanding.resolved_query,
        understanding=understanding,
        plan=query_plan,
        retrieval=retrieval,
        history=history,
    )
