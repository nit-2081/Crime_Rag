"""Streamlit frontend for the simple model-select chatbot.

Run the backend and this app from the project root:

    pyvenv\\Scripts\\python.exe -m uvicorn app.main:app --reload
    pyvenv\\Scripts\\python.exe -m streamlit run frontend\\app.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import streamlit as st

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from frontend.client import BackendError, ChatClient, DEFAULT_BASE_URL  # noqa: E402

st.set_page_config(page_title="Chatbot", page_icon="💬", layout="centered")


def _init_state() -> None:
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "backend_url" not in st.session_state:
        st.session_state.backend_url = os.getenv("BACKEND_URL", DEFAULT_BASE_URL)
    if "selected_model_id" not in st.session_state:
        st.session_state.selected_model_id = None
    if "conversation_id" not in st.session_state:
        st.session_state.conversation_id = None


def main() -> None:
    _init_state()
    client = ChatClient(st.session_state.backend_url)

    with st.sidebar:
        st.title("💬 Chatbot")
        st.text_input("Backend URL", key="backend_url")

        try:
            payload = client.models()
            options = payload.get("models", [])
            model_ids = [item["id"] for item in options]
            labels = {item["id"]: item["label"] for item in options}
            default_model = payload.get("default_model_id")
            if st.session_state.selected_model_id not in model_ids:
                st.session_state.selected_model_id = (
                    default_model if default_model in model_ids
                    else (model_ids[0] if model_ids else None)
                )
            if model_ids:
                st.selectbox(
                    "Model",
                    options=model_ids,
                    key="selected_model_id",
                    format_func=lambda mid: labels.get(mid, mid),
                )
            else:
                st.warning("No models are configured on the backend.")
        except BackendError as exc:
            st.warning(f"Could not load models: {exc}")

        if client.is_healthy():
            st.success("Backend online")
        else:
            st.error("Backend offline")

        try:
            saved_conversations = client.conversations()
            ids = [item["id"] for item in saved_conversations]
            if not ids:
                created = client.new_conversation()
                saved_conversations = [created]
                ids = [created["id"]]

            if st.session_state.conversation_id not in ids:
                st.session_state.conversation_id = ids[0]
                st.session_state.messages = client.conversation(ids[0])["messages"]

            labels = {item["id"]: item["title"] for item in saved_conversations}
            selected = st.selectbox(
                "Saved conversations",
                options=ids,
                index=ids.index(st.session_state.conversation_id),
                format_func=lambda conversation_id: labels.get(
                    conversation_id, conversation_id
                ),
            )
            if selected != st.session_state.conversation_id:
                st.session_state.conversation_id = selected
                st.session_state.messages = client.conversation(selected)["messages"]

            memories = client.memories()
            if memories:
                with st.expander("Remembered preferences"):
                    for item in memories:
                        st.caption(f"• {item}")
        except BackendError as exc:
            st.warning(f"Could not load saved conversations: {exc}")

        if st.button("New chat", use_container_width=True):
            try:
                created = client.new_conversation()
                st.session_state.conversation_id = created["id"]
                st.session_state.messages = []
                st.rerun()
            except BackendError as exc:
                st.error(f"Could not create a conversation: {exc}")

    st.subheader("Chat")

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

    prompt = st.chat_input("Type a message…")
    if prompt:
        persisted = False
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Thinking…"):
                try:
                    result = client.chat(
                        prompt,
                        model_id=st.session_state.selected_model_id,
                        conversation_id=st.session_state.conversation_id,
                    )
                    answer = result.get("answer", "")
                    st.session_state.conversation_id = result.get(
                        "conversation_id", st.session_state.conversation_id
                    )
                    if result.get("status") == "ok":
                        st.session_state.messages = client.conversation(
                            st.session_state.conversation_id
                        )["messages"]
                        persisted = True
                except BackendError as exc:
                    answer = f"Something went wrong: {exc}"
            st.markdown(answer)

        if not persisted:
            st.session_state.messages.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    main()
