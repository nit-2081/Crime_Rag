"""LangGraph nodes for one chat turn (Phase 7).

Each node is a thin wrapper over an existing Phase 1-6 component. The graph
does not re-implement planning, retrieval, SQL or analysis logic; it only
sequences the components and carries their results through JSON-safe state.

Errors are caught at the node boundary and converted into a safe ``error``
payload. The graph then routes to the terminal ``error`` node. Full exception
details are logged, never stored in state and never sent to the client.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from functools import wraps
from typing import Any

from app.agents.context_classifier import understand
from app.agents.query_planner import plan
from app.agents.result_analyzer import analyze
from app.agents.smalltalk import smalltalk_reply
from app.graph.state import AgentError, AgentState
from app.knowledge.knowledge_retriever import augment_with_tables, retrieve
from app.knowledge.yaml_loader import load_domain_terms
from app.llm.base import (
    ProviderAuthError,
    ProviderError,
    ProviderUnavailable,
    StructuredOutputError,
)
from app.memory.conversation_memory import get_store
from app.planning.pipeline import OUT_OF_SCOPE_MESSAGE, _retrieval_query
from app.planning.plan_validator import validate_plan
from app.schemas.query_models import (
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    RetrievalValidationError,
    UnderstandOutput,
    UnderstandingError,
)
from app.schemas.response_models import AnalysisError, GroundingError
from app.schemas.sql_models import (
    QueryResult,
    SQLExecutionError,
    SQLGenerationError,
    SQLValidationError,
)
from app.sql.pipeline import execute_plan

logger = logging.getLogger("app.graph.nodes")

HISTORY_LIMIT = 6

# The client sees one of these messages. The underlying exception is logged
# separately so SQL text, provider bodies and stack traces never cross the API.
_SAFE_MESSAGES: dict[str, str] = {
    "understanding_failed": "I couldn't understand that question.",
    "retrieval_failed": "I couldn't find the database knowledge needed for that question.",
    "plan_invalid": "I couldn't build a reliable query for that question.",
    "sql_generation_failed": "I couldn't build a reliable query for that question.",
    "sql_rejected": "I couldn't build a safe query for that question.",
    "sql_execution_failed": "The database couldn't run that query.",
    "analysis_failed": "I got a result but couldn't produce a reliable answer.",
    "provider_auth_failed": "The assistant is not configured correctly right now.",
    "provider_unavailable": "The assistant is temporarily unavailable. Please try again.",
    "provider_failed": "The assistant returned an unusable response. Please try again.",
    "turn_failed": "I couldn't complete that request. Please try again.",
}

# Most specific exception first. Subclasses of a mapped class stay above it.
_ERROR_CODES: tuple[tuple[type[BaseException], str], ...] = (
    (GroundingError, "analysis_failed"),
    (AnalysisError, "analysis_failed"),
    (RetrievalValidationError, "retrieval_failed"),
    (UnderstandingError, "understanding_failed"),
    (PlanValidationError, "plan_invalid"),
    (SQLGenerationError, "sql_generation_failed"),
    (SQLValidationError, "sql_rejected"),
    (SQLExecutionError, "sql_execution_failed"),
    (ProviderAuthError, "provider_auth_failed"),
    (ProviderUnavailable, "provider_unavailable"),
    (StructuredOutputError, "provider_failed"),
    (ProviderError, "provider_failed"),
)


NodeResult = dict[str, Any]
NodeFunction = Callable[[AgentState], NodeResult]


def _error_payload(exc: BaseException) -> AgentError:
    code = "turn_failed"
    for exc_type, mapped_code in _ERROR_CODES:
        if isinstance(exc, exc_type):
            code = mapped_code
            break
    return {"code": code, "message": _SAFE_MESSAGES[code]}


def _guarded(node: NodeFunction) -> NodeFunction:
    """Run a node, converting unexpected failures into routable error state."""

    @wraps(node)
    def wrapped(state: AgentState) -> NodeResult:
        try:
            return node(state)
        except Exception as exc:  # noqa: BLE001 - the graph must route, not crash
            logger.exception(
                "Graph node %s failed for conversation %s",
                node.__name__,
                state.get("conversation_id"),
            )
            return {"error": _error_payload(exc)}

    return wrapped


# ---- nodes -----------------------------------------------------------------


@_guarded
def load_context_node(state: AgentState) -> NodeResult:
    """Resolve the conversation id and read history before this turn is saved."""
    conversation_id = state.get("conversation_id") or str(uuid.uuid4())
    user_query = state.get("user_query") or ""
    if not user_query.strip():
        raise ValueError("user_query is required")

    store = get_store()
    return {
        "conversation_id": conversation_id,
        # The original message is kept verbatim; only the empty check trims.
        "user_query": user_query,
        "history": store.recent_messages(conversation_id, HISTORY_LIMIT),
        "pending_clarification": store.pending_clarification(conversation_id),
        # LangGraph checkpoints retain the previous turn's state for this
        # conversation thread. Clear per-turn outputs before routing so a
        # previous error (or answer/plan) cannot leak into this invocation.
        "query_type": None,
        "resolved_query": None,
        "understanding": None,
        "retrieval": None,
        "plan": None,
        "generated_sql": None,
        "result": None,
        "answer": None,
        "status": None,
        "error": None,
    }


@_guarded
def understand_node(state: AgentState) -> NodeResult:
    """Resolve the message against history and interpret it semantically."""
    understanding = understand(
        state["user_query"],
        state.get("history", []),
        state.get("pending_clarification"),
        load_domain_terms(),
    )
    payload = understanding.model_dump(mode="json")
    base = {
        "understanding": payload,
        "query_type": understanding.query_type,
        "resolved_query": understanding.resolved_query,
    }

    # Match the Phase 4 priority: out_of_scope wins over a clarification flag.
    if understanding.query_type == "out_of_scope":
        # Reply conversationally instead of returning a fixed sentence. If the
        # provider fails, fall back to the safe canned message so the turn still
        # completes with a sensible answer.
        try:
            answer = smalltalk_reply(
                state["user_query"], state.get("history", [])
            )
        except Exception:  # noqa: BLE001 - small talk must never fail a turn
            logger.exception(
                "Small-talk reply failed for conversation %s; using fallback",
                state.get("conversation_id"),
            )
            answer = ""
        return {
            **base,
            "status": "out_of_scope",
            "answer": answer or OUT_OF_SCOPE_MESSAGE,
        }

    if understanding.needs_clarification:
        clarification = (
            understanding.clarification_question
            or "Could you clarify what you are looking for?"
        )
        return {
            **base,
            "status": "clarification",
            "answer": clarification,
        }

    return {**base, "status": "ok"}


@_guarded
def retrieve_node(state: AgentState) -> NodeResult:
    """Retrieve the tables, relationships and rules the planner may use."""
    understanding = UnderstandOutput.model_validate(state["understanding"])
    retrieval = retrieve(_retrieval_query(understanding))
    return {"retrieval": retrieval.model_dump(mode="json")}


@_guarded
def plan_node(state: AgentState) -> NodeResult:
    """Bind the interpretation to schema objects using the existing planner."""
    understanding = UnderstandOutput.model_validate(state["understanding"])
    retrieval = RetrievalResult.model_validate(state["retrieval"])
    query_plan = plan(state["user_query"], understanding, retrieval)
    # Planning may add a catalog-resolved dimension/lookup table. Carry those
    # additions forward so the graph's explicit validate_plan node validates
    # against the same retrieval context the planner used.
    available = {table.name.lower() for table in retrieval.tables}
    added_tables = [name for name in query_plan.tables if name.lower() not in available]
    if added_tables:
        retrieval = augment_with_tables(retrieval, added_tables)
    return {
        "plan": query_plan.model_dump(mode="json"),
        "retrieval": retrieval.model_dump(mode="json"),
    }


@_guarded
def validate_plan_node(state: AgentState) -> NodeResult:
    """Explicit deterministic gate after the planner.

    The planner already validates internally and performs its one allowed
    repair. This node is the graph-level final check; it never repairs.
    """
    understanding = UnderstandOutput.model_validate(state["understanding"])
    retrieval = RetrievalResult.model_validate(state["retrieval"])
    query_plan = QueryPlan.model_validate(state["plan"])
    validate_plan(query_plan, retrieval, understanding=understanding)
    return {}


@_guarded
def execute_node(state: AgentState) -> NodeResult:
    """Generate, validate and execute SQL for the plan read-only.

    Parameter values are stripped from the result before it enters state. The
    generated SQL is retained with placeholders only for optional UI display.
    """
    query_plan = QueryPlan.model_validate(state["plan"])
    result = execute_plan(query_plan)
    payload = result.model_dump(mode="json")
    payload.pop("statements", None)
    payload.pop("params", None)
    return {"generated_sql": result.statements, "result": payload}


@_guarded
def analyze_node(state: AgentState) -> NodeResult:
    """Turn the executed result into a grounded natural-language answer."""
    query_plan = QueryPlan.model_validate(state["plan"])
    result = QueryResult.model_validate(state["result"])
    answer = analyze(state["resolved_query"], query_plan, result)
    return {"answer": answer, "status": "ok"}


@_guarded
def finalize_node(state: AgentState) -> NodeResult:
    """Persist a completed turn atomically, including pending clarification."""
    status = state.get("status")
    if status not in {"ok", "clarification", "out_of_scope"}:
        raise ValueError(f"finalize cannot persist status {status!r}")

    answer = state.get("answer") or ""
    if not answer.strip():
        raise ValueError("finalize called without an answer")

    conversation_id = state["conversation_id"]
    user_query = state["user_query"]

    payload: dict[str, Any] | None = None
    if status == "ok":
        if state.get("plan") is None or state.get("result") is None:
            raise ValueError("successful turn is missing plan or result")
        payload = {
            "query_type": state.get("query_type", ""),
            "resolved_query": state.get("resolved_query", ""),
            "plan": state.get("plan"),
            "result": state.get("result"),
        }

    store = get_store()
    # One transaction: a failed write leaves neither message behind.
    store.append_turn(conversation_id, user_query, answer, payload=payload)

    # Mirror Phase 4/6 behavior: a clarification becomes pending, a completed
    # turn clears it, and an out-of-scope message leaves it untouched.
    if status == "clarification":
        store.set_pending_clarification(conversation_id, answer)
    elif status == "ok":
        store.set_pending_clarification(conversation_id, None)

    return {}


def error_node(state: AgentState) -> NodeResult:
    """Terminal node for a failed turn. It never persists anything."""
    payload = state.get("error")
    if not isinstance(payload, dict) or not payload.get("message"):
        payload = {
            "code": "turn_failed",
            "message": _SAFE_MESSAGES["turn_failed"],
        }
    safe: AgentError = {
        "code": str(payload.get("code", "turn_failed")),
        "message": str(payload["message"]),
    }
    return {"status": "error", "answer": safe["message"], "error": safe}
