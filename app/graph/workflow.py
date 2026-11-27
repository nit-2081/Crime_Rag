"""Compiled LangGraph workflow for one chat turn (Phase 7).

The graph is intentionally linear apart from terminal routing and one
conditional branch after understanding. The planner and analyzer already own
their bounded repair attempts; adding graph-level retries would duplicate LLM
calls and blur the failure model.

All node names here are the public stage names used by the future SSE
streaming endpoint.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from typing import Any, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.graph import nodes
from app.graph.checkpoints import get_checkpointer
from app.graph.state import AgentState

logger = logging.getLogger("app.graph.workflow")

_graph: Any | None = None
_graph_saver: BaseCheckpointSaver | None = None
_graph_lock = threading.Lock()


def thread_config(conversation_id: str) -> dict[str, Any]:
    """LangGraph config that keys checkpoints by conversation."""
    return {"configurable": {"thread_id": conversation_id}}


def _next_or_error(next_node: str):
    """Route to ``next_node`` unless a node recorded an error."""

    def route(state: AgentState) -> str:
        return "error" if state.get("error") else next_node

    return route


def _route_after_understand(state: AgentState) -> str:
    if state.get("error"):
        return "error"
    if state.get("status") in {"out_of_scope", "clarification"}:
        return "finalize"
    return "retrieve"


def _route_after_finalize(state: AgentState) -> str:
    return "error" if state.get("error") else "end"


def build_graph(
    checkpointer: BaseCheckpointSaver | None = None,
) -> Any:
    """Build and compile the Phase 7 graph.

    Passing ``None`` compiles without persistence, which is useful for
    topology tests. Runtime code uses ``get_graph()`` so the process-wide
    SQLite checkpointer is attached.
    """
    builder = StateGraph(AgentState)

    builder.add_node("load_context", nodes.load_context_node)
    builder.add_node("understand", nodes.understand_node)
    builder.add_node("retrieve", nodes.retrieve_node)
    builder.add_node("plan", nodes.plan_node)
    builder.add_node("validate_plan", nodes.validate_plan_node)
    builder.add_node("execute", nodes.execute_node)
    builder.add_node("analyze", nodes.analyze_node)
    builder.add_node("finalize", nodes.finalize_node)
    builder.add_node("error", nodes.error_node)

    builder.add_edge(START, "load_context")

    builder.add_conditional_edges(
        "load_context",
        _next_or_error("understand"),
        {"understand": "understand", "error": "error"},
    )
    builder.add_conditional_edges(
        "understand",
        _route_after_understand,
        {
            "retrieve": "retrieve",
            "finalize": "finalize",
            "error": "error",
        },
    )
    builder.add_conditional_edges(
        "retrieve",
        _next_or_error("plan"),
        {"plan": "plan", "error": "error"},
    )
    builder.add_conditional_edges(
        "plan",
        _next_or_error("validate_plan"),
        {"validate_plan": "validate_plan", "error": "error"},
    )
    builder.add_conditional_edges(
        "validate_plan",
        _next_or_error("execute"),
        {"execute": "execute", "error": "error"},
    )
    builder.add_conditional_edges(
        "execute",
        _next_or_error("analyze"),
        {"analyze": "analyze", "error": "error"},
    )
    builder.add_conditional_edges(
        "analyze",
        _next_or_error("finalize"),
        {"finalize": "finalize", "error": "error"},
    )
    builder.add_conditional_edges(
        "finalize",
        _route_after_finalize,
        {"end": END, "error": "error"},
    )

    builder.add_edge("error", END)

    return builder.compile(checkpointer=checkpointer)


def get_graph() -> Any:
    """Return the process-wide compiled graph.

    The compiled graph is rebuilt when the process-wide checkpointer changes,
    for example after a shutdown/restart cycle in tests or development.
    """
    global _graph, _graph_saver

    with _graph_lock:
        saver = get_checkpointer()
        if _graph is None or _graph_saver is not saver:
            _graph = build_graph(saver)
            _graph_saver = saver
            logger.info("LangGraph workflow compiled")
        return _graph


def reset_graph() -> None:
    """Drop the compiled graph; useful for tests and lifecycle changes."""
    global _graph, _graph_saver

    with _graph_lock:
        _graph = None
        _graph_saver = None


def run_turn(
    user_query: str,
    conversation_id: str | None = None,
    *,
    graph: Any | None = None,
) -> AgentState:
    """Invoke one turn and return its final state.

    This is the shared entry point for scripts and the future API layer. The
    graph handles node failures and returns ``status="error"`` rather than
    raising for component-level problems. A missing graph/checkpointer failure
    still propagates because the workflow itself could not run.
    """
    conversation_id = conversation_id or str(uuid.uuid4())
    graph = graph or get_graph()

    state = graph.invoke(
        {
            "user_query": user_query,
            "conversation_id": conversation_id,
        },
        config=thread_config(conversation_id),
    )
    return cast(AgentState, state)


def stream_turn(
    user_query: str,
    conversation_id: str | None = None,
    *,
    graph: Any | None = None,
) -> Iterator[tuple[str, AgentState]]:
    """Yield ``(node_name, accumulated_state)`` as each graph node completes.

    This reuses the same compiled graph as :func:`run_turn`; it does not add or
    duplicate any business logic. The generator accumulates the per-node state
    updates so the caller always sees the full state after each stage, and the
    final yield carries the terminal state (``finalize`` or ``error``).

    Node failures are handled inside the graph and surface as an ``error`` node
    update, so this generator does not raise for component-level problems. A
    failure to start the graph (for example a missing checkpointer) does
    propagate, because the workflow itself could not run.
    """
    conversation_id = conversation_id or str(uuid.uuid4())
    graph = graph or get_graph()

    accumulated: dict[str, Any] = {}
    for update in graph.stream(
        {
            "user_query": user_query,
            "conversation_id": conversation_id,
        },
        config=thread_config(conversation_id),
        stream_mode="updates",
    ):
        # ``updates`` mode yields {node_name: state_delta} after each node.
        # A node that returns no changes still appears with an empty delta.
        for node_name, delta in update.items():
            if isinstance(delta, dict):
                accumulated.update(delta)
            yield node_name, cast(AgentState, dict(accumulated))
