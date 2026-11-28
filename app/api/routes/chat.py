"""Chat endpoints.

Both the buffered JSON endpoint and the SSE streaming endpoint run one turn
through the Phase 7 LangGraph workflow and map its state onto the public
contract. Neither re-implements business logic.

The graph already handles component-level failures and returns
``status="error"`` rather than raising, so these handlers only translate state
into the response shape. SQL statements, bound parameters, provider responses
and stack traces never leave the graph, so they cannot appear here.
"""

import json
import logging
from typing import Any, Iterator

from fastapi import APIRouter, HTTPException
from sse_starlette.sse import EventSourceResponse

from app.config.llm_config import get_active_llm, use_llm_model
from app.graph.state import AgentState
from app.graph.workflow import run_turn, stream_turn
from app.schemas.api_models import ChatRequest, ChatResponse

logger = logging.getLogger("app.api.chat")

router = APIRouter()

_FALLBACK_ANSWER = "I couldn't complete that request. Please try again."

# Internal graph node name -> public stage name and human label. Only the nodes
# that represent real work are streamed. ``load_context`` and ``finalize`` are
# internal bookkeeping; ``error`` is reported through the error event, not a
# stage. ``understand`` is published as ``understanding`` for a friendlier name.
_STAGES: dict[str, tuple[str, str]] = {
    "understand": ("understanding", "Understanding your question"),
    "retrieve": ("retrieve", "Retrieving database knowledge"),
    "plan": ("plan", "Planning the query"),
    "validate_plan": ("validate", "Validating the query plan"),
    "execute": ("execute", "Running the query"),
    "analyze": ("analyze", "Analyzing the results"),
}


def _normalise_status(state: AgentState) -> str:
    status = state.get("status", "error")
    if status not in {"ok", "clarification", "out_of_scope", "error"}:
        logger.error("Graph returned unexpected status %r", status)
        return "error"
    return status


def _response_data(
    state: AgentState, *, include_sql: bool = False
) -> dict[str, Any] | None:
    """Build the sanitized structured payload for a successful turn.

    Only successful turns carry a plan and result. The result has already had
    its SQL statements and bound parameters stripped inside the graph.
    """
    if state.get("status") != "ok":
        return None

    plan = state.get("plan")
    result = state.get("result")
    if plan is None or result is None:
        return None

    data = {
        "query_type": state.get("query_type", ""),
        "plan": plan,
        "result": result,
    }
    if include_sql:
        data["generated_sql"] = state.get("generated_sql", [])
    return data


def _final_payload(
    state: AgentState,
    fallback_conversation_id: str,
    *,
    include_sql: bool = False,
) -> dict[str, Any]:
    return {
        "conversation_id": state.get("conversation_id") or fallback_conversation_id or "",
        "answer": state.get("answer") or _FALLBACK_ANSWER,
        "status": _normalise_status(state),
        "data": _response_data(state, include_sql=include_sql),
    }


def _validate_model_id(model_id: str | None) -> None:
    if model_id:
        try:
            get_active_llm(model_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="model is not configured") from None


@router.post("/chat", response_model=ChatResponse, summary="Submit a chat message")
def chat(request: ChatRequest) -> ChatResponse:
    _validate_model_id(request.model_id)
    try:
        with use_llm_model(request.model_id):
            state = run_turn(request.message, conversation_id=request.conversation_id)
    except Exception:  # noqa: BLE001 - never leak an internal failure to the client
        logger.exception(
            "Chat turn failed before the graph could return a result"
        )
        return ChatResponse(
            conversation_id=request.conversation_id or "",
            answer=_FALLBACK_ANSWER,
            status="error",
            data=None,
        )

    payload = _final_payload(
        state, request.conversation_id or "", include_sql=request.include_sql
    )
    return ChatResponse(
        conversation_id=payload["conversation_id"],
        answer=payload["answer"],
        status=payload["status"],  # type: ignore[arg-type]
        data=payload["data"],
    )


def _sse(event: str, data: dict[str, Any]) -> dict[str, str]:
    """Shape one Server-Sent Event for ``EventSourceResponse``."""
    return {"event": event, "data": json.dumps(data, ensure_ascii=False)}


def _stage_output(node_name: str, state: AgentState) -> dict[str, Any]:
    """Return a small, safe summary of a completed agent/node output.

    Deliberately excludes SQL, parameters, provider internals and free-form
    model notes/reasoning. Result row values remain in the existing final data.
    """
    if node_name == "understand":
        understanding = state.get("understanding") or {}
        keys = (
            "query_type", "resolved_query", "intent", "entities", "attributes",
            "filters", "group_by", "order_by", "limit", "location_type",
            "person_role", "date_type", "result_granularity",
        )
        return {key: understanding[key] for key in keys if key in understanding}
    if node_name == "retrieve":
        retrieval = state.get("retrieval") or {}
        return {
            "tables": [
                {"name": table.get("name"), "reason": table.get("reason", "")}
                for table in retrieval.get("tables", [])
            ],
            "relationship_count": len(retrieval.get("relationships", []))
            + len(retrieval.get("composite_relationships", [])),
        }
    if node_name == "plan":
        plan = state.get("plan") or {}
        return {
            key: value
            for key, value in plan.items()
            if key not in {"notes", "statements", "params", "sql"}
        }
    if node_name == "validate_plan":
        return {"valid": not bool(state.get("error"))}
    if node_name == "execute":
        result = state.get("result") or {}
        return {
            "result_sets": [
                {
                    "label": item.get("label"),
                    "row_count": item.get("row_count", len(item.get("rows", []))),
                    "truncated": item.get("truncated", False),
                }
                for item in result.get("result_sets", [])
            ],
            "elapsed_ms": result.get("elapsed_ms"),
        }
    if node_name == "analyze":
        return {"answer": state.get("answer", "")}
    return {}


def _stream_events(chat_request: ChatRequest) -> Iterator[dict[str, str]]:
    """Yield SSE events for one turn: stage events, then ``final`` or ``error``.

    Runs in a worker thread via ``EventSourceResponse``. Any failure is caught
    and reported as a sanitized ``error`` event so the stream always closes
    cleanly without leaking internals.
    """
    conversation_id = chat_request.conversation_id or ""
    final_state: AgentState | None = None

    try:
        updates = iter(
            stream_turn(
                chat_request.message, conversation_id=chat_request.conversation_id
            )
        )
        while True:
            try:
                # EventSourceResponse may resume a sync generator in a copied
                # worker context. Keep each ContextVar token within one next()
                # call; never hold it across a yielded SSE event.
                with use_llm_model(chat_request.model_id):
                    node_name, state = next(updates)
            except StopIteration:
                break

            conversation_id = state.get("conversation_id") or conversation_id
            final_state = state

            stage = _STAGES.get(node_name)
            if stage is not None:
                name, label = stage
                yield _sse(
                    "stage",
                    {
                        "stage": name,
                        "label": label,
                        "output": _stage_output(node_name, state),
                    },
                )
    except GeneratorExit:
        # EventSourceResponse closes the generator when the client disconnects.
        # Let the graph's own work finish/unwind; do not emit further events.
        logger.info("Client disconnected from chat stream; closing")
        raise
    except Exception:  # noqa: BLE001 - never leak an internal failure
        logger.exception("Streaming chat turn failed")
        yield _sse(
            "error",
            {"code": "turn_failed", "message": _FALLBACK_ANSWER},
        )
        return

    if final_state is None:
        yield _sse(
            "error",
            {"code": "turn_failed", "message": _FALLBACK_ANSWER},
        )
        return

    status = _normalise_status(final_state)
    if status == "error":
        error = final_state.get("error") or {}
        message = (
            error.get("message")
            if isinstance(error, dict) and error.get("message")
            else _FALLBACK_ANSWER
        )
        yield _sse("error", {"code": "turn_failed", "message": message})
        return

    yield _sse(
        "final",
        _final_payload(
            final_state,
            conversation_id,
            include_sql=chat_request.include_sql,
        ),
    )


@router.post("/chat/stream", summary="Submit a chat message (SSE stream)")
async def chat_stream(chat_request: ChatRequest) -> EventSourceResponse:
    _validate_model_id(chat_request.model_id)
    return EventSourceResponse(_stream_events(chat_request))
