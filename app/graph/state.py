"""Typed, JSON-serializable state for the Phase 7 LangGraph workflow.

The graph state is checkpointed to SQLite, so every value here must survive
JSON serialization. Pydantic models are stored as ``model_dump(mode="json")``
dictionaries and reconstructed inside nodes.

The state deliberately keeps the three representations separate:

* ``understanding`` - what the user meant, before schema binding;
* ``retrieval``     - the validated knowledge retrieval result;
* ``plan``          - the validated logical query plan.

Generated SQL templates may be checkpointed with ``?`` placeholders, but bound
parameter values are not kept here. ``result`` is a sanitized ``QueryResult``
payload containing only result sets, timing and attempt count.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

TurnStatus = Literal["ok", "clarification", "out_of_scope", "error"]

GraphNode = Literal[
    "load_context",
    "understand",
    "retrieve",
    "plan",
    "validate_plan",
    "execute",
    "analyze",
    "finalize",
    "error",
]


class AgentError(TypedDict):
    """A safe, client-facing error. The full exception is only logged."""

    code: str
    message: str


class AgentState(TypedDict, total=False):
    # ---- input ---------------------------------------------------------
    conversation_id: str
    user_query: str

    # ---- conversation context ------------------------------------------
    history: list[dict[str, str]]
    pending_clarification: str | None

    # ---- interpretation ------------------------------------------------
    query_type: str
    resolved_query: str
    understanding: dict[str, Any]

    # ---- knowledge and planning ----------------------------------------
    retrieval: dict[str, Any]
    plan: dict[str, Any]
    generated_sql: list[str]

    # ---- execution and response ----------------------------------------
    result: dict[str, Any]
    answer: str
    status: TurnStatus
    error: AgentError | None
