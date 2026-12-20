"""Chat endpoints for a simple model-select chatbot.

No database, retrieval, or planning: the user's messages are sent straight to
the selected LLM provider and the reply is streamed back.
"""

import json
import logging
from typing import Iterator

from fastapi import APIRouter, HTTPException
from sse_starlette.sse import EventSourceResponse

from app.agents.question_understanding import display_understanding, understand_question
from app.config.llm_config import get_active_llm, use_llm_model
from app.config.settings import get_settings
from app.knowledge.retriever import RetrievalUnavailable, retrieve
from app.llm.base import Message, ProviderError, StructuredOutputError
from app.llm.provider_manager import get_manager
from app.schemas.api_models import ChatRequest, ChatResponse
from app.schemas.understanding_models import QuestionUnderstanding
from app.storage.sqlite_memory import (
    conversation_exists,
    create_conversation,
    get_memories,
    get_messages,
    save_turn,
)

logger = logging.getLogger("app.api.chat")

router = APIRouter()

_FALLBACK_ANSWER = "I couldn't complete that request. Please try again."

_UNSUPPORTED_ANSWER = (
    "I can only answer questions about the crime records database, such as "
    "cases, FIRs, accused persons, acts, sections and police stations. "
    "I can't help with that request."
)

_CLARIFICATION_FALLBACK = (
    "Could you clarify what you would like to know about the crime records?"
)

SYSTEM_PROMPT = (
    "You are a friendly, helpful assistant. Reply naturally and "
    "conversationally. Keep answers clear and concise unless asked for detail."
)

_RAG_INSTRUCTIONS = (
    "\n\nAnswer using the retrieved knowledge below when it is relevant. "
    "When schema or relationship information is retrieved, use it to choose "
    "tables and join columns, and respect any exclusions it states. "
    "If the knowledge does not contain the answer, say that you could not "
    "find it in the knowledge base instead of guessing."
)

_RAG_EMPTY_NOTE = (
    "\n\nNo relevant knowledge base entries were found for this question. "
    "Tell the user you could not find it in the knowledge base."
)

_RAG_FAILED_NOTE = (
    "\n\nKnowledge retrieval is currently unavailable, so this answer is NOT "
    "grounded in the knowledge base. Tell the user you could not check the "
    "knowledge base."
)

_MAX_HISTORY = 12


def _validate_model_id(model_id: str | None) -> None:
    if model_id:
        try:
            get_active_llm(model_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="model is not configured") from None


def _understand(
    message: str, history: list[dict[str, str]]
) -> QuestionUnderstanding | None:
    """Classify the message; return None when the existing chat flow should run."""
    try:
        result = understand_question(message, history)
    except StructuredOutputError as exc:
        logger.warning(
            "Question understanding returned invalid output; using chat flow: %s", exc
        )
        return None
    except ProviderError as exc:
        logger.warning(
            "Question understanding unavailable; using chat flow: %s", exc
        )
        return None
    display_understanding(message, result)
    return result


def _short_circuit_answer(understanding: QuestionUnderstanding | None) -> str | None:
    if understanding is None:
        return None
    if understanding.intent == "clarification_needed":
        return understanding.clarification_question or _CLARIFICATION_FALLBACK
    if understanding.intent == "unsupported":
        return _UNSUPPORTED_ANSWER
    return None


def _retrieve_context(question: str) -> tuple[list[dict[str, str]], str]:
    """Return ``(chunks, state)`` where state is ok | empty | failed | disabled."""
    if not get_settings().rag_enabled:
        return [], "disabled"
    try:
        chunks = retrieve(question, k=get_settings().rag_top_k)
    except RetrievalUnavailable as exc:
        logger.warning("Knowledge retrieval unavailable: %s", exc)
        return [], "failed"
    return chunks, ("ok" if chunks else "empty")


def _format_context(chunks: list[dict[str, str]]) -> str:
    blocks = []
    for index, chunk in enumerate(chunks, start=1):
        label = " > ".join(
            part for part in (chunk.get("source", ""), chunk.get("heading", "")) if part
        )
        blocks.append(f"[{index}] {label}\n{chunk.get('text', '')}")
    return "\n\n".join(blocks)


def _build_messages(
    request: ChatRequest,
    history: list[dict[str, str]],
    memories: list[str],
    chunks: list[dict[str, str]],
    retrieval_state: str,
) -> list[Message]:
    system = SYSTEM_PROMPT
    if memories:
        memory_text = "\n".join(f"- {memory}" for memory in memories)
        system += "\n\nSaved user preferences (use when relevant):\n" + memory_text

    if retrieval_state == "ok":
        system += _RAG_INSTRUCTIONS + "\n\nRetrieved knowledge:\n" + _format_context(chunks)
    elif retrieval_state == "empty":
        system += _RAG_EMPTY_NOTE
    elif retrieval_state == "failed":
        system += _RAG_FAILED_NOTE

    messages: list[Message] = [{"role": "system", "content": system}]
    for turn in history[-_MAX_HISTORY:]:
        role = str(turn.get("role", "")).lower()
        content = str(turn.get("content", "")).strip()
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": request.message})
    return messages


def _conversation_id(request: ChatRequest) -> str:
    if request.conversation_id:
        if not conversation_exists(request.conversation_id):
            raise HTTPException(status_code=404, detail="conversation not found")
        return request.conversation_id
    return create_conversation()["id"]


@router.post("/chat", response_model=ChatResponse, summary="Send a chat message")
def chat(request: ChatRequest) -> ChatResponse:
    _validate_model_id(request.model_id)
    conversation_id = _conversation_id(request)
    history = get_messages(conversation_id)
    try:
        with use_llm_model(request.model_id):
            understanding = _understand(request.message, history)
            answer = _short_circuit_answer(understanding)
            if answer is None:
                chunks, retrieval_state = _retrieve_context(request.message)
                response = get_manager().complete(
                    _build_messages(
                        request,
                        history,
                        get_memories(),
                        chunks,
                        retrieval_state,
                    ),
                    agent="chat",
                    temperature=0.6,
                    max_tokens=1500,
                )
                answer = response.text.strip() or _FALLBACK_ANSWER
        save_turn(conversation_id, request.message, answer)
        return ChatResponse(
            answer=answer,
            conversation_id=conversation_id,
            status="ok",
        )
    except Exception:  # noqa: BLE001 - never leak internals to the client
        logger.exception("Chat completion failed")
        return ChatResponse(
            answer=_FALLBACK_ANSWER,
            conversation_id=conversation_id,
            status="error",
        )


def _sse(event: str, data: dict) -> dict:
    return {"event": event, "data": json.dumps(data, ensure_ascii=False)}


def _stream_events(request: ChatRequest) -> Iterator[dict]:
    conversation_id = _conversation_id(request)
    history = get_messages(conversation_id)
    try:
        with use_llm_model(request.model_id):
            understanding = _understand(request.message, history)
            answer = _short_circuit_answer(understanding)
            if answer is None:
                chunks, retrieval_state = _retrieve_context(request.message)
                response = get_manager().complete(
                    _build_messages(
                        request,
                        history,
                        get_memories(),
                        chunks,
                        retrieval_state,
                    ),
                    agent="chat",
                    temperature=0.6,
                    max_tokens=1500,
                )
                answer = response.text.strip() or _FALLBACK_ANSWER
        save_turn(conversation_id, request.message, answer)
        yield _sse(
            "final",
            {
                "answer": answer,
                "conversation_id": conversation_id,
                "status": "ok",
            },
        )
    except ProviderError:
        logger.exception("Streaming chat failed (provider)")
        yield _sse(
            "error",
            {"message": _FALLBACK_ANSWER, "conversation_id": conversation_id},
        )
    except Exception:  # noqa: BLE001
        logger.exception("Streaming chat failed")
        yield _sse(
            "error",
            {"message": _FALLBACK_ANSWER, "conversation_id": conversation_id},
        )


@router.post("/chat/stream", summary="Send a chat message (SSE stream)")
async def chat_stream(request: ChatRequest) -> EventSourceResponse:
    _validate_model_id(request.model_id)
    conversation_id = _conversation_id(request)
    request.conversation_id = conversation_id
    return EventSourceResponse(_stream_events(request))
