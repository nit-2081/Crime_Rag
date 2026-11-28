"""Streamlit frontend for the Agentic RAG SQL chatbot.

Run the backend and this app from the project root:

    pyvenv\\Scripts\\python.exe -m uvicorn app.main:app --reload
    pyvenv\\Scripts\\python.exe -m streamlit run frontend\\app.py

The UI streams each turn from ``POST /api/chat/stream`` and shows workflow
progress live. Query details can display parameterized SQL (without bound
values), result tables, the plan and timing from the sanitized ``final`` payload.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

# ``streamlit run frontend/app.py`` puts ``frontend/`` on sys.path, not the
# project root. Add the project root so ``frontend.client`` resolves whether
# the app is launched by Streamlit or imported as a module.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from frontend.client import ChatClient, DEFAULT_BASE_URL  # noqa: E402

st.set_page_config(page_title="Crime DB Chatbot", page_icon="🔎", layout="wide")

_STATUS_BADGE = {
    "ok": "✅",
    "clarification": "❓",
    "out_of_scope": "🚫",
    "error": "⚠️",
}


def _init_state() -> None:
    is_new_conversation = "conversation_id" not in st.session_state
    if is_new_conversation:
        st.session_state.conversation_id = str(uuid.uuid4())
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "backend_url" not in st.session_state:
        st.session_state.backend_url = os.getenv("BACKEND_URL", DEFAULT_BASE_URL)
    if "history_loaded_for" not in st.session_state:
        # A new UUID has no backend transcript yet; mark it loaded so the UI
        # doesn't make an expected GET that returns 404 on every fresh session.
        st.session_state.history_loaded_for = (
            st.session_state.conversation_id if is_new_conversation else None
        )
    if "selected_model_id" not in st.session_state:
        st.session_state.selected_model_id = None


def _client() -> ChatClient:
    return ChatClient(st.session_state.backend_url)


def _new_conversation() -> None:
    conversation_id = str(uuid.uuid4())
    st.session_state.conversation_id = conversation_id
    st.session_state.messages = []
    # This id was generated locally and cannot have stored history yet.
    st.session_state.history_loaded_for = conversation_id


def _load_history(client: ChatClient) -> None:
    """Load the transcript once per conversation id (e.g. after a refresh)."""
    conversation_id = st.session_state.conversation_id
    if st.session_state.history_loaded_for == conversation_id:
        return
    try:
        history = client.history(conversation_id)
    except Exception as exc:  # noqa: BLE001 - surface, do not crash the UI
        st.sidebar.warning(f"Could not load history: {exc}")
        history = []
    if history and not st.session_state.messages:
        st.session_state.messages = [
            {"role": m["role"], "content": m["content"]} for m in history
        ]
    st.session_state.history_loaded_for = conversation_id


def _render_data(data: dict[str, Any] | None) -> None:
    """Render plan, optional parameterized SQL, and result tables."""
    if not data:
        return
    with st.expander("Query details", expanded=False):
        query_type = data.get("query_type")
        if query_type:
            st.caption(f"Query type: `{query_type}`")

        plan = data.get("plan")
        if plan:
            st.markdown("**Plan**")
            st.json(plan, expanded=False)

        generated_sql = data.get("generated_sql") or []
        if generated_sql:
            st.markdown("**Generated SQL**")
            st.caption("Parameterized SQL; `?` placeholders are shown without values.")
            for index, statement in enumerate(generated_sql, start=1):
                if len(generated_sql) > 1:
                    st.caption(f"Statement {index}")
                st.code(statement, language="sql", wrap_lines=True)

        result = data.get("result") or {}
        result_sets = result.get("result_sets") or []
        elapsed_ms = result.get("elapsed_ms")
        if elapsed_ms is not None:
            st.caption(f"Elapsed: {elapsed_ms} ms")

        if not result_sets:
            st.caption("No result rows.")
            return

        for index, result_set in enumerate(result_sets):
            label = result_set.get("label") or f"Result {index + 1}"
            rows = result_set.get("rows") or []
            row_count = result_set.get("row_count", len(rows))
            truncated = result_set.get("truncated", False)

            st.markdown(f"**{label}**")
            if rows:
                st.dataframe(pd.DataFrame(rows), use_container_width=True)
            else:
                st.caption("No rows.")
            note = f"{row_count} row(s)"
            if truncated:
                note += " — truncated"
            st.caption(note)


def _render_history() -> None:
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            status = message.get("status")
            if status and status in _STATUS_BADGE and message["role"] == "assistant":
                st.markdown(f"{_STATUS_BADGE[status]} {message['content']}")
            else:
                st.markdown(message["content"])
            _render_data(message.get("data"))
            _render_trace(message.get("trace", []))


def _render_trace(trace: list[dict[str, Any]]) -> None:
    """Show safe, structured outputs from each completed workflow step."""
    if not trace:
        return
    with st.expander("Workflow steps and agent outputs", expanded=False):
        for step in trace:
            st.markdown(f"**{step.get('label') or step.get('stage', 'Step')}**")
            output = step.get("output")
            if output:
                st.json(output, expanded=False)


def _consume_stream(client: ChatClient, prompt: str) -> dict[str, Any]:
    """Stream one turn, updating a live status box; return the assistant message."""
    stage_label = "Working…"
    assistant: dict[str, Any] = {
        "role": "assistant",
        "content": "",
        "status": "error",
        "data": None,
        "trace": [],
    }
    trace: list[dict[str, Any]] = []

    with st.chat_message("assistant"):
        answer_box = st.empty()
        with st.status(stage_label, expanded=True) as status_box:
            final: dict[str, Any] | None = None
            error: dict[str, Any] | None = None

            try:
                events = client.stream_chat(
                    prompt,
                    conversation_id=st.session_state.conversation_id,
                    model_id=st.session_state.selected_model_id,
                    include_sql=True,
                )
                for event in events:
                    if event.event == "stage":
                        label = event.data.get("label") or event.data.get("stage", "")
                        trace.append(event.data)
                        if label:
                            status_box.update(label=label)
                            st.write(label)
                            if event.data.get("output"):
                                st.json(event.data["output"], expanded=False)
                    elif event.event == "final":
                        final = event.data
                    elif event.event == "error":
                        error = event.data
            except Exception as exc:  # noqa: BLE001 - uniform failure path
                error = {
                    "code": "client_error",
                    "message": f"Something went wrong: {exc}",
                }

            if final is not None:
                status_box.update(label="Done", state="complete")
            else:
                status_box.update(label="Failed", state="error")

        if final is not None:
            status = final.get("status", "error")
            answer = final.get("answer", "")
            assistant.update(
                content=answer,
                status=status,
                data=final.get("data"),
                trace=trace,
            )
            new_id = final.get("conversation_id")
            if new_id:
                st.session_state.conversation_id = new_id
                st.session_state.history_loaded_for = new_id

            badge = _STATUS_BADGE.get(status, "")
            answer_box.markdown(f"{badge} {answer}".strip())
            _render_data(assistant["data"])
            _render_trace(trace)
        else:
            message = (error or {}).get("message", "The request failed.")
            assistant.update(content=message, status="error", data=None, trace=trace)
            answer_box.empty()
            st.error(message)
            _render_trace(trace)

    return assistant


def main() -> None:
    _init_state()

    with st.sidebar:
        st.title("🔎 Crime DB Chatbot")
        st.text_input(
            "Backend URL",
            key="backend_url",
            help="FastAPI backend base URL.",
        )
        client = _client()

        try:
            model_payload = client.models()
            model_options = model_payload.get("models", [])
            model_ids = [item["id"] for item in model_options]
            labels = {item["id"]: item["label"] for item in model_options}
            default_model = model_payload.get("default_model_id")
            if st.session_state.selected_model_id not in model_ids:
                st.session_state.selected_model_id = (
                    default_model if default_model in model_ids else (model_ids[0] if model_ids else None)
                )
            if model_ids:
                st.selectbox(
                    "Chat model",
                    options=model_ids,
                    key="selected_model_id",
                    format_func=lambda model_id: labels.get(model_id, model_id),
                    help="Choose which configured model handles this conversation turn.",
                )
            else:
                st.warning("No chat models are configured on the backend.")
        except Exception as exc:  # noqa: BLE001 - model picker is non-fatal
            st.warning(f"Could not load models: {exc}")

        if client.is_healthy():
            st.success("Backend online")
        else:
            st.error("Backend offline")

        if st.button("New conversation", use_container_width=True):
            _new_conversation()
            st.rerun()

        st.caption(f"Conversation: `{st.session_state.conversation_id}`")

    _load_history(client)

    st.subheader("Ask about the crime database")
    _render_history()

    prompt = st.chat_input("Ask a question about the database…")
    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        assistant = _consume_stream(client, prompt)
        st.session_state.messages.append(assistant)


if __name__ == "__main__":
    main()
