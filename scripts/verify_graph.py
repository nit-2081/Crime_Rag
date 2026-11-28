"""Verify the Phase 7 LangGraph workflow: routing, checkpoints and isolation.

Deterministic checks only. Every Phase 1-6 component the graph calls is stubbed,
so a failure points at the graph wiring rather than at model variance, the
database or Chroma. The graph is compiled with ``InMemorySaver`` and driven
through a temporary ``SqliteConversationStore``; no LLM, SQL Server or Chroma
access occurs.

Coverage:

* the happy path routes load_context -> understand -> retrieve -> plan ->
  validate_plan -> execute -> analyze -> finalize and persists the turn;
* out-of-scope and clarification route straight to finalize;
* a clarification is carried into the next turn and then cleared;
* retrieval, plan-validation, SQL and context failures route to the terminal
  error node and persist nothing;
* a finalize failure routes to the error node;
* graph state stays JSON-serializable and never carries SQL text;
* checkpoints keyed by conversation_id stay isolated and resume per thread.

Usage:
    python scripts/verify_graph.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from app.graph import nodes  # noqa: E402
from app.graph.workflow import (  # noqa: E402
    build_graph,
    run_turn,
    thread_config,
)
from app.memory.conversation_memory import SqliteConversationStore  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    PlanAggregation,
    PlanValidationError,
    QueryPlan,
    RetrievalResult,
    RetrievalValidationError,
    RetrievedTable,
    RouterAggregation,
    UnderstandOutput,
)
from app.schemas.sql_models import (  # noqa: E402
    QueryResult,
    ResultColumn,
    ResultSet,
    SQLExecutionError,
    SQLGenerationError,
)


# ---- helpers --------------------------------------------------------------


def _store() -> SqliteConversationStore:
    path = Path(tempfile.gettempdir()) / f"verify_graph_{uuid.uuid4().hex}.db"
    return SqliteConversationStore(path)


def _graph():
    return build_graph(InMemorySaver())


def _understanding() -> UnderstandOutput:
    return UnderstandOutput(
        query_type="new_question",
        resolved_query="how many accused are female",
        intent="count",
        entities=["accused"],
        aggregation=RouterAggregation(function="count"),
    )


def _retrieval() -> RetrievalResult:
    return RetrievalResult(
        original_question="how many accused are female",
        tables=[RetrievedTable(name="tblCADB_Personal")],
    )


def _plan() -> QueryPlan:
    return QueryPlan(
        original_question="how many accused are female",
        resolved_query="how many accused are female",
        intent="count",
        tables=["tblCADB_Personal"],
        aggregation=PlanAggregation(function="count"),
    )


def _result() -> QueryResult:
    return QueryResult(
        statements=[
            "SELECT COUNT(*) AS count FROM dbo.tblCADB_Personal "
            "WHERE dbo.tblCADB_Personal.Age = ?"
        ],
        params=[[1, 2, 3]],
        result_sets=[
            ResultSet(
                label="count",
                columns=[ResultColumn(name="count")],
                rows=[{"count": 5}],
                row_count=1,
                truncated=False,
            )
        ],
        elapsed_ms=12,
        attempts=1,
    )


def _happy_patchers(store):
    return [
        patch.object(nodes, "get_store", return_value=store),
        patch.object(nodes, "load_domain_terms", return_value={}),
        patch.object(nodes, "understand", return_value=_understanding()),
        patch.object(nodes, "retrieve", return_value=_retrieval()),
        patch.object(nodes, "plan", return_value=_plan()),
        patch.object(nodes, "validate_plan", return_value=None),
        patch.object(nodes, "execute_plan", return_value=_result()),
        patch.object(nodes, "analyze", return_value="There are 5 accused."),
    ]


def _override(patchers, target, new_patcher):
    """Replace a happy-path patcher by the symbol name it patches."""
    for index, patcher in enumerate(patchers):
        if getattr(patcher, "attribute", None) == target:
            patchers[index] = new_patcher
            return patchers
    raise AssertionError(f"no happy-path patcher found for {target!r}")


def _run(patchers, graph, query, conversation_id):
    for patcher in patchers:
        patcher.start()
    try:
        return run_turn(query, conversation_id=conversation_id, graph=graph)
    finally:
        for patcher in reversed(patchers):
            patcher.stop()


# ---- checks ---------------------------------------------------------------


def check_happy_path() -> None:
    store = _store()
    graph = _graph()
    state = _run(_happy_patchers(store), graph, "how many accused are female", "conv-happy")

    assert state["status"] == "ok", state
    assert state["answer"] == "There are 5 accused.", state
    assert state["conversation_id"] == "conv-happy"
    assert state["plan"]["intent"] == "count"
    assert state["result"]["result_sets"][0]["rows"][0]["count"] == 5

    # State is JSON-serializable; display SQL is parameterized and no bound
    # parameter values are checkpointed.
    encoded = json.dumps(state)
    assert "SELECT" in encoded, "generated SQL missing from graph state"
    assert state["generated_sql"][0].count("?") == 1
    assert "statements" not in state["result"], "statements leaked into state"
    assert "params" not in state["result"], "params leaked into state"

    messages = store.recent_messages("conv-happy", 10)
    assert [m["role"] for m in messages] == ["user", "assistant"], messages
    assert messages[0]["content"] == "how many accused are female"
    assert messages[1]["content"] == "There are 5 accused."
    assert store.pending_clarification("conv-happy") is None

    payload = store.last_plan("conv-happy")
    assert payload is not None, "successful turn stored no plan payload"
    assert payload["plan"]["intent"] == "count"
    assert "statements" not in payload["result"], "statements leaked into storage"
    assert "params" not in payload["result"], "params leaked into storage"


def check_failed_turn_does_not_poison_next_question() -> None:
    store = _store()
    graph = _graph()
    failing = _happy_patchers(store)
    _override(
        failing,
        "execute_plan",
        patch.object(
            nodes,
            "execute_plan",
            side_effect=SQLGenerationError(
                "generated SQL did not use exactly the supplied filter parameter tokens"
            ),
        ),
    )
    first = _run(
        failing, graph, "question with a bad SQL draft", "conv-recover"
    )
    assert first["status"] == "error", first
    assert first["error"]["code"] == "sql_generation_failed", first

    second = _run(
        _happy_patchers(store), graph, "a new valid question", "conv-recover"
    )
    assert second["status"] == "ok", second
    assert second["answer"] == "There are 5 accused.", second
    assert second.get("error") is None, second
    messages = store.recent_messages("conv-recover", 10)
    assert [message["content"] for message in messages] == [
        "a new valid question",
        "There are 5 accused.",
    ]


def check_plan_node_propagates_added_dimension_tables() -> None:
    retrieval = RetrievalResult.model_validate(_retrieval().model_dump(mode="json"))
    plan = _plan().model_copy(
        update={
            "tables": ["tblCADB_Personal", "tblCADB_Physical", "Gender"]
        }
    )
    state = {
        "user_query": "count people by gender",
        "understanding": _understanding().model_dump(mode="json"),
        "retrieval": retrieval.model_dump(mode="json"),
    }
    with patch.object(nodes, "plan", return_value=plan):
        update = nodes.plan_node(state)

    expanded = RetrievalResult.model_validate(update["retrieval"])
    names = {table.name for table in expanded.tables}
    assert {"tblCADB_Physical", "Gender"} <= names, names
    assert any(
        rel.from_table == "tblCADB_Physical" and rel.to_table == "Gender"
        for rel in expanded.relationships
    )


def check_out_of_scope() -> None:
    store = _store()
    graph = _graph()
    understanding = UnderstandOutput(
        query_type="out_of_scope", resolved_query="", needs_clarification=False
    )
    forbidden = AssertionError("out-of-scope turn reached the database path")
    reply = "Hi there! Ask me anything about the crime records database."
    patchers = [
        patch.object(nodes, "get_store", return_value=store),
        patch.object(nodes, "load_domain_terms", return_value={}),
        patch.object(nodes, "understand", return_value=understanding),
        patch.object(nodes, "smalltalk_reply", return_value=reply),
        patch.object(nodes, "retrieve", side_effect=forbidden),
        patch.object(nodes, "plan", side_effect=forbidden),
        patch.object(nodes, "validate_plan", side_effect=forbidden),
        patch.object(nodes, "execute_plan", side_effect=forbidden),
        patch.object(nodes, "analyze", side_effect=forbidden),
    ]
    state = _run(patchers, graph, "hello there", "conv-oos")

    assert state["status"] == "out_of_scope", state
    # The out-of-scope reply is now a conversational LLM answer, not a fixed
    # constant. The check stubs it to keep this deterministic.
    assert state["answer"] == reply, state
    assert state.get("plan") is None and state.get("result") is None
    messages = store.recent_messages("conv-oos", 10)
    assert [m["role"] for m in messages] == ["user", "assistant"], messages
    assert messages[1]["content"] == reply
    assert store.last_plan("conv-oos") is None
    json.dumps(state)


def check_clarification_and_follow_up() -> None:
    store = _store()
    graph = _graph()
    calls: list[dict] = []

    def understand_side_effect(question, history, pending, domain_terms):
        calls.append({"question": question, "history": history, "pending": pending})
        if len(calls) == 1:
            return UnderstandOutput(
                query_type="new_question",
                resolved_query="which district",
                needs_clarification=True,
                clarification_question="Which district do you mean?",
            )
        return _understanding()

    patchers = [
        patch.object(nodes, "get_store", return_value=store),
        patch.object(nodes, "load_domain_terms", return_value={}),
        patch.object(nodes, "understand", side_effect=understand_side_effect),
        patch.object(nodes, "retrieve", return_value=_retrieval()),
        patch.object(nodes, "plan", return_value=_plan()),
        patch.object(nodes, "validate_plan", return_value=None),
        patch.object(nodes, "execute_plan", return_value=_result()),
        patch.object(nodes, "analyze", return_value="There are 5 accused."),
    ]
    for patcher in patchers:
        patcher.start()
    try:
        first = run_turn("which district?", conversation_id="conv-clar", graph=graph)
        assert first["status"] == "clarification", first
        assert first["answer"] == "Which district do you mean?"
        assert store.pending_clarification("conv-clar") == "Which district do you mean?"
        assert len(store.recent_messages("conv-clar", 10)) == 2

        second = run_turn("the central one", conversation_id="conv-clar", graph=graph)
        assert second["status"] == "ok", second
        assert calls[1]["pending"] == "Which district do you mean?", calls[1]
        assert len(calls[1]["history"]) == 2, calls[1]
        assert store.pending_clarification("conv-clar") is None
        assert len(store.recent_messages("conv-clar", 10)) == 4
    finally:
        for patcher in reversed(patchers):
            patcher.stop()


def check_sql_error_persists_nothing() -> None:
    store = _store()
    graph = _graph()
    patchers = _override(
        _happy_patchers(store),
        "execute_plan",
        patch.object(
            nodes,
            "execute_plan",
            side_effect=SQLExecutionError("SQLSTATE 42000: invalid column"),
        ),
    )
    state = _run(patchers, graph, "how many accused are female", "conv-sql-error")

    assert state["status"] == "error", state
    assert state["error"]["code"] == "sql_execution_failed", state
    assert state["answer"] == "The database couldn't run that query."
    assert store.recent_messages("conv-sql-error", 10) == []
    assert store.pending_clarification("conv-sql-error") is None
    assert graph.get_state(thread_config("conv-sql-error")).values["status"] == "error"
    encoded = json.dumps(state)
    assert "SQLSTATE" not in encoded, "raw SQL error leaked into state"


def check_plan_validation_error_persists_nothing() -> None:
    store = _store()
    graph = _graph()
    patchers = _override(
        _happy_patchers(store),
        "validate_plan",
        patch.object(
            nodes,
            "validate_plan",
            side_effect=PlanValidationError("plan is not connected"),
        ),
    )
    state = _run(patchers, graph, "how many accused are female", "conv-plan-error")

    assert state["status"] == "error", state
    assert state["error"]["code"] == "plan_invalid", state
    assert state["answer"] == "I couldn't build a reliable query for that question."
    assert store.recent_messages("conv-plan-error", 10) == []


def check_retrieval_error_persists_nothing() -> None:
    store = _store()
    graph = _graph()
    patchers = _override(
        _happy_patchers(store),
        "retrieve",
        patch.object(
            nodes,
            "retrieve",
            side_effect=RetrievalValidationError("unknown table"),
        ),
    )
    state = _run(patchers, graph, "how many accused are female", "conv-ret-error")

    assert state["status"] == "error", state
    assert state["error"]["code"] == "retrieval_failed", state
    assert store.recent_messages("conv-ret-error", 10) == []


def check_context_error() -> None:
    graph = _graph()
    with patch.object(nodes, "get_store", side_effect=RuntimeError("store down")):
        state = run_turn("hello", conversation_id="conv-ctx-error", graph=graph)
    assert state["status"] == "error", state
    assert state["error"]["code"] == "turn_failed", state
    json.dumps(state)


def check_finalize_error_routes_to_error() -> None:
    store = _store()
    graph = _graph()
    patchers = _happy_patchers(store)
    patchers.append(
        patch.object(store, "append_turn", side_effect=RuntimeError("disk full"))
    )
    state = _run(patchers, graph, "how many accused are female", "conv-fin-error")

    assert state["status"] == "error", state
    assert state["error"]["code"] == "turn_failed", state
    assert state["answer"] == "I couldn't complete that request. Please try again."


def check_checkpoint_isolation() -> None:
    store = _store()
    graph = _graph()
    patchers = _happy_patchers(store)
    for patcher in patchers:
        patcher.start()
    try:
        first = run_turn("how many accused are female", conversation_id="conv-a", graph=graph)
        second = run_turn("how many accused are female", conversation_id="conv-b", graph=graph)
    finally:
        for patcher in reversed(patchers):
            patcher.stop()

    assert first["conversation_id"] == "conv-a"
    assert second["conversation_id"] == "conv-b"
    assert graph.get_state(thread_config("conv-a")).values["conversation_id"] == "conv-a"
    assert graph.get_state(thread_config("conv-b")).values["conversation_id"] == "conv-b"


# ---- runner ---------------------------------------------------------------


CHECKS = [
    ("happy path", check_happy_path),
    ("failed turn does not poison the next question", check_failed_turn_does_not_poison_next_question),
    ("plan node propagates added dimension tables", check_plan_node_propagates_added_dimension_tables),
    ("out of scope", check_out_of_scope),
    ("clarification and follow-up", check_clarification_and_follow_up),
    ("SQL error persists nothing", check_sql_error_persists_nothing),
    ("plan validation error persists nothing", check_plan_validation_error_persists_nothing),
    ("retrieval error persists nothing", check_retrieval_error_persists_nothing),
    ("context error", check_context_error),
    ("finalize error routes to error", check_finalize_error_routes_to_error),
    ("checkpoint isolation", check_checkpoint_isolation),
]


def main() -> int:
    passed = 0
    failed = 0
    for name, check in CHECKS:
        started = time.time()
        try:
            check()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name}  ({time.time() - started:.1f}s)")
            print(f"      {exc}")
        except Exception as exc:  # noqa: BLE001 - report, do not mask
            failed += 1
            print(f"ERROR {name}  ({time.time() - started:.1f}s)")
            print(f"      {type(exc).__name__}: {exc}")
        else:
            passed += 1
            print(f"PASS  {name}  ({time.time() - started:.1f}s)")

    total = passed + failed
    print(f"\n{passed}/{total} checks passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
