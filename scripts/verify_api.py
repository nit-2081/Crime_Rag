"""Verify the Phase 7 API and SSE contract.

Deterministic checks only. The graph entry points (``run_turn`` /
``stream_turn``) and the conversation store are stubbed, so a failure points at
the API mapping and the SSE contract rather than at model variance, the
database or Chroma. No LLM, SQL Server or Chroma access occurs.

Coverage:

* POST /api/chat maps all four statuses (ok, clarification, out_of_scope,
  error) and never leaks SQL, params, internal error codes or stack traces;
* an internal failure before the graph returns is sanitized to status=error;
* an empty message is rejected with 422;
* GET /api/conversations/{id} returns the full transcript and 404 for an
  unknown id;
* POST /api/chat/stream emits stage events in workflow order, then a single
  final event on success;
* the SSE error path emits a sanitized error event and closes cleanly, and a
  failure to start the stream is sanitized too.

Usage:
    python scripts/verify_api.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import uuid
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from app.api.routes import chat as chat_route  # noqa: E402
from app.api.routes import conversations as conv_route  # noqa: E402
from app.config.llm_config import get_llm_override  # noqa: E402
from app.graph import nodes  # noqa: E402
from app.graph.workflow import build_graph, stream_turn  # noqa: E402
from app.main import app  # noqa: E402
from app.memory.conversation_memory import SqliteConversationStore  # noqa: E402
from app.planning.pipeline import OUT_OF_SCOPE_MESSAGE  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    PlanAggregation,
    QueryPlan,
    RetrievalResult,
    RetrievedTable,
    RouterAggregation,
    UnderstandOutput,
)
from app.schemas.sql_models import (  # noqa: E402
    QueryResult,
    ResultColumn,
    ResultSet,
    SQLExecutionError,
)
from frontend import app as frontend_app  # noqa: E402

client = TestClient(app)


class _FakeSessionState(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


# ---- helpers --------------------------------------------------------------


def _store() -> SqliteConversationStore:
    path = Path(tempfile.gettempdir()) / f"verify_api_{uuid.uuid4().hex}.db"
    return SqliteConversationStore(path)


def check_fresh_conversations_skip_history_lookup() -> None:
    session_state = _FakeSessionState()
    streamlit_stub = SimpleNamespace(session_state=session_state)
    client_stub = Mock()
    with patch.object(frontend_app, "st", streamlit_stub):
        frontend_app._init_state()
        first_id = session_state.conversation_id
        frontend_app._load_history(client_stub)
        client_stub.history.assert_not_called()

        frontend_app._new_conversation()
        second_id = session_state.conversation_id
        assert second_id != first_id
        assert session_state.history_loaded_for == second_id
        frontend_app._load_history(client_stub)
        client_stub.history.assert_not_called()


def _ok_state(conversation_id="conv-ok"):
    return {
        "conversation_id": conversation_id,
        "status": "ok",
        "answer": "There are 5 accused.",
        "query_type": "new_question",
        "resolved_query": "how many accused are female",
        "generated_sql": [
            "SELECT TOP (201) COUNT(*) AS [count] "
            "FROM [dbo].[tblCADB_Personal] "
            "WHERE [tblCADB_Personal].[Age] = ?"
        ],
        "plan": {
            "original_question": "count people aged 25",
            "resolved_query": "count people aged 25",
            "intent": "count",
            "tables": ["tblCADB_Personal"],
            "columns": [],
            "joins": [],
            "filters": [
                {
                    "table": "tblCADB_Personal",
                    "column": "Age",
                    "operator": "equals",
                    "value": "25",
                    "value_to": None,
                    "values": [],
                    "lookup_table": None,
                    "lookup_code_column": None,
                    "lookup_label_column": None,
                }
            ],
            "group_by": [],
            "order_by": [],
            "limit": None,
            "distinct_on": [],
            "aggregation": {"function": "count", "column": None},
            "output_structure": "combined",
            "primary_entity": None,
            "notes": "",
        },
        "result": {
            "result_sets": [
                {
                    "label": "count",
                    "columns": [{"name": "count", "type": ""}],
                    "rows": [{"count": 5}],
                    "row_count": 1,
                    "truncated": False,
                }
            ],
            "elapsed_ms": 12,
            "attempts": 1,
        },
    }


def _clarification_state(conversation_id="conv-clar"):
    return {
        "conversation_id": conversation_id,
        "status": "clarification",
        "answer": "Which district do you mean?",
        "query_type": "new_question",
    }


def _out_of_scope_state(conversation_id="conv-oos"):
    return {
        "conversation_id": conversation_id,
        "status": "out_of_scope",
        "answer": OUT_OF_SCOPE_MESSAGE,
    }


def _error_state(conversation_id="conv-err"):
    return {
        "conversation_id": conversation_id,
        "status": "error",
        "answer": "The database couldn't run that query.",
        "error": {
            "code": "sql_execution_failed",
            "message": "The database couldn't run that query.",
        },
    }


# ---- graph node stubs for the streaming checks ----------------------------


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
        statements=["SELECT COUNT(*) AS count FROM dbo.tblCADB_Personal"],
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


def _happy_node_patchers(store):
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
    for index, patcher in enumerate(patchers):
        if getattr(patcher, "attribute", None) == target:
            patchers[index] = new_patcher
            return patchers
    raise AssertionError(f"no happy-path patcher found for {target!r}")


def _parse_sse(text: str):
    """Parse raw SSE text into [(event, data), ...]; data is JSON-decoded."""
    events = []
    event_name = "message"
    data_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())
        elif line == "":
            if data_lines:
                raw = "\n".join(data_lines)
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = raw
                events.append((event_name, parsed))
            event_name = "message"
            data_lines = []
    if data_lines:
        raw = "\n".join(data_lines)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = raw
        events.append((event_name, parsed))
    return events


def _stream_request(patchers, graph, message, conversation_id=None):
    """Patch the route's stream_turn onto a test graph and collect SSE events."""
    bound = partial(stream_turn, graph=graph)
    for patcher in patchers:
        patcher.start()
    stream_patch = patch.object(chat_route, "stream_turn", bound)
    stream_patch.start()
    try:
        body = {"message": message}
        if conversation_id:
            body["conversation_id"] = conversation_id
        body["include_sql"] = True
        with client.stream("POST", "/api/chat/stream", json=body) as resp:
            assert resp.status_code == 200, resp.text
            assert "text/event-stream" in resp.headers["content-type"]
            text = "".join(chunk for chunk in resp.iter_text())
        return _parse_sse(text)
    finally:
        stream_patch.stop()
        for patcher in reversed(patchers):
            patcher.stop()


# ---- POST /api/chat checks ------------------------------------------------


def check_chat_ok_no_sql_leak() -> None:
    with patch.object(chat_route, "run_turn", return_value=_ok_state()):
        resp = client.post(
            "/api/chat",
            json={"message": "how many accused", "include_sql": True},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok", body
    assert body["conversation_id"] == "conv-ok"
    assert body["answer"] == "There are 5 accused."
    assert body["data"]["query_type"] == "new_question"
    assert body["data"]["plan"]["intent"] == "count"
    assert body["data"]["result"]["result_sets"][0]["rows"][0]["count"] == 5
    generated_sql = body["data"]["generated_sql"]
    assert len(generated_sql) == 1
    assert "SELECT" in generated_sql[0]
    assert " = ?" in generated_sql[0]

    raw = json.dumps(body)
    assert "params" not in raw, "params leaked into response"

    # Other clients keep the previous sanitized response unless they opt in.
    with patch.object(chat_route, "run_turn", return_value=_ok_state()):
        without_sql = client.post("/api/chat", json={"message": "how many accused"})
    assert "generated_sql" not in without_sql.json()["data"]


def check_chat_clarification() -> None:
    with patch.object(chat_route, "run_turn", return_value=_clarification_state()):
        resp = client.post(
            "/api/chat",
            json={"conversation_id": "conv-clar", "message": "which district?"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "clarification", body
    assert body["answer"] == "Which district do you mean?"
    assert body["data"] is None, body


def check_chat_out_of_scope() -> None:
    with patch.object(chat_route, "run_turn", return_value=_out_of_scope_state()):
        resp = client.post("/api/chat", json={"message": "hello"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "out_of_scope", body
    assert body["data"] is None, body


def check_chat_error_code_not_leaked() -> None:
    with patch.object(chat_route, "run_turn", return_value=_error_state()):
        resp = client.post("/api/chat", json={"message": "break it"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "error", body
    assert body["answer"] == "The database couldn't run that query."
    assert body["data"] is None, body
    raw = json.dumps(body)
    assert "sql_execution_failed" not in raw, "internal error code leaked into response"


def check_chat_internal_failure_sanitized() -> None:
    with patch.object(
        chat_route, "run_turn", side_effect=RuntimeError("checkpointer down")
    ):
        resp = client.post(
            "/api/chat", json={"conversation_id": "conv-x", "message": "anything"}
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "error", body
    assert body["conversation_id"] == "conv-x"
    raw = json.dumps(body)
    assert "checkpointer" not in raw, "internal detail leaked into response"
    assert "RuntimeError" not in raw, "exception type leaked into response"


def check_chat_empty_message_422() -> None:
    resp = client.post("/api/chat", json={"message": ""})
    assert resp.status_code == 422, resp.text


def check_configured_model_selection() -> None:
    models_response = client.get("/api/models")
    assert models_response.status_code == 200, models_response.text
    payload = models_response.json()
    options = payload["models"]
    assert options, "backend exposed no configured model choices"
    selected = next(
        (item for item in options if item["provider"] == "openai"), options[0]
    )
    seen = {}

    def fake_turn(message, conversation_id=None):
        active = get_llm_override()
        seen["provider"] = active.provider if active else None
        seen["model"] = active.model if active else None
        return _ok_state(conversation_id or "conv-model")

    with patch.object(chat_route, "run_turn", side_effect=fake_turn):
        response = client.post(
            "/api/chat",
            json={"message": "count accused", "model_id": selected["id"]},
        )
    assert response.status_code == 200, response.text
    assert seen == {"provider": selected["provider"], "model": selected["model"]}, seen
    assert "api_key" not in models_response.text.lower()

    invalid = client.post(
        "/api/chat", json={"message": "hello", "model_id": "openai:not-configured"}
    )
    assert invalid.status_code == 422, invalid.text


# ---- GET /api/conversations/{id} checks -----------------------------------


def check_history_and_404() -> None:
    store = _store()
    store.append_turn("conv-h", "how many accused", "There are 5.")
    store.append_turn("conv-h", "and female?", "816 female accused.")

    with patch.object(conv_route, "get_store", return_value=store):
        found = client.get("/api/conversations/conv-h")
        missing = client.get("/api/conversations/conv-missing")

    assert found.status_code == 200, found.text
    body = found.json()
    assert body["conversation_id"] == "conv-h"
    assert body["status"] == "ok"
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"], roles
    contents = [m["content"] for m in body["messages"]]
    assert contents[0] == "how many accused"
    assert contents[3] == "816 female accused."

    assert missing.status_code == 404, missing.text
    assert missing.json()["detail"] == "conversation not found"


# ---- POST /api/chat/stream checks -----------------------------------------


def check_stream_happy_order_and_final() -> None:
    store = _store()
    graph = build_graph(InMemorySaver())
    events = _stream_request(
        _happy_node_patchers(store), graph, "how many accused are female", "conv-ok"
    )

    stage_names = [d["stage"] for e, d in events if e == "stage"]
    assert stage_names == [
        "understanding",
        "retrieve",
        "plan",
        "validate",
        "execute",
        "analyze",
    ], stage_names

    names = [e for e, _ in events]
    assert names.count("final") == 1, names
    assert "error" not in names, names
    stage_events = [data for event, data in events if event == "stage"]
    assert all("output" in event for event in stage_events), stage_events
    assert stage_events[0]["output"]["intent"] == "count"
    assert stage_events[2]["output"]["tables"]

    event, final = events[-1]
    assert event == "final"
    assert final["status"] == "ok", final
    assert final["conversation_id"] == "conv-ok"
    assert final["answer"] == "There are 5 accused."
    assert final["data"]["result"]["result_sets"][0]["rows"][0]["count"] == 5
    assert "SELECT" in final["data"]["generated_sql"][0]

    stage_raw = json.dumps(stage_events)
    assert "SELECT" not in stage_raw, "SQL leaked into intermediate stage output"
    raw = json.dumps(events)
    assert "params" not in raw, "bound parameters leaked into the stream"

    assert [m["role"] for m in store.recent_messages("conv-ok", 10)] == ["user", "assistant"]


def check_stream_out_of_scope() -> None:
    store = _store()
    graph = build_graph(InMemorySaver())
    understanding = UnderstandOutput(
        query_type="out_of_scope", resolved_query="", needs_clarification=False
    )
    forbidden = AssertionError("out-of-scope reached the database path")
    reply = "Hi! Ask me about the crime records database whenever you're ready."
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
    events = _stream_request(patchers, graph, "hello", "conv-oos")

    stage_names = [d["stage"] for e, d in events if e == "stage"]
    assert stage_names == ["understanding"], stage_names
    event, final = events[-1]
    assert event == "final"
    assert final["status"] == "out_of_scope", final
    # The out-of-scope reply is now a conversational LLM answer, stubbed here.
    assert final["answer"] == reply, final
    assert final["data"] is None


def check_stream_sql_error_sanitized() -> None:
    store = _store()
    graph = build_graph(InMemorySaver())
    patchers = _override(
        _happy_node_patchers(store),
        "execute_plan",
        patch.object(
            nodes, "execute_plan", side_effect=SQLExecutionError("SQLSTATE 42000")
        ),
    )
    events = _stream_request(patchers, graph, "break it", "conv-sql")

    names = [e for e, _ in events]
    assert "final" not in names, names
    stage_names = [d["stage"] for e, d in events if e == "stage"]
    assert stage_names == ["understanding", "retrieve", "plan", "validate", "execute"], stage_names

    event, err = events[-1]
    assert event == "error", events
    assert err["code"] == "turn_failed", err
    assert err["message"] == "The database couldn't run that query."
    raw = json.dumps(events)
    assert "SQLSTATE" not in raw, "raw SQL error leaked into the stream"
    assert "sql_execution_failed" not in raw, "internal error code leaked into the stream"

    assert store.recent_messages("conv-sql", 10) == []


def check_stream_startup_failure_sanitized() -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("checkpointer down")

    stream_patch = patch.object(chat_route, "stream_turn", boom)
    stream_patch.start()
    try:
        with client.stream("POST", "/api/chat/stream", json={"message": "x"}) as resp:
            assert resp.status_code == 200, resp.text
            text = "".join(chunk for chunk in resp.iter_text())
    finally:
        stream_patch.stop()

    events = _parse_sse(text)
    assert len(events) == 1, events
    event, err = events[0]
    assert event == "error", events
    assert err["code"] == "turn_failed", err
    raw = json.dumps(events)
    assert "checkpointer" not in raw, "internal detail leaked into the stream"
    assert "RuntimeError" not in raw, "exception type leaked into the stream"


def check_stream_empty_message_422() -> None:
    resp = client.post("/api/chat/stream", json={"message": ""})
    assert resp.status_code == 422, resp.text


def check_stream_model_selection() -> None:
    options = client.get("/api/models").json()["models"]
    selected = next(
        (item for item in options if item["provider"] == "openai"), options[0]
    )
    seen = {}

    def fake_stream(message, conversation_id=None):
        active = get_llm_override()
        seen["model"] = f"{active.provider}:{active.model}" if active else None
        yield "understand", {
            "conversation_id": "conv-stream-model",
            "status": "out_of_scope",
            "answer": "Hello!",
        }

    with patch.object(chat_route, "stream_turn", fake_stream):
        response = client.post(
            "/api/chat/stream",
            json={"message": "hello", "model_id": selected["id"]},
        )
    assert response.status_code == 200, response.text
    assert seen["model"] == selected["id"], seen
    assert "event: final" in response.text


# ---- runner ---------------------------------------------------------------


CHECKS = [
    ("chat ok (SQL opt-in, no parameters)", check_chat_ok_no_sql_leak),
    ("chat clarification", check_chat_clarification),
    ("chat out_of_scope", check_chat_out_of_scope),
    ("chat error (code not leaked)", check_chat_error_code_not_leaked),
    ("chat internal failure sanitized", check_chat_internal_failure_sanitized),
    ("chat rejects empty message (422)", check_chat_empty_message_422),
    ("configured model selection", check_configured_model_selection),
    ("history and 404", check_history_and_404),
    ("fresh conversations skip history lookup", check_fresh_conversations_skip_history_lookup),
    ("stream stages in order then final", check_stream_happy_order_and_final),
    ("stream out_of_scope", check_stream_out_of_scope),
    ("stream SQL error sanitized", check_stream_sql_error_sanitized),
    ("stream startup failure sanitized", check_stream_startup_failure_sanitized),
    ("stream rejects empty message (422)", check_stream_empty_message_422),
    ("SSE uses selected model", check_stream_model_selection),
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
