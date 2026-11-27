"""Conversation history endpoint.

Returns the full transcript for a conversation from the SQLite conversation
store. An unknown conversation id returns ``404``.
"""

import logging

from fastapi import APIRouter, HTTPException

from app.memory.conversation_memory import get_store
from app.schemas.api_models import ConversationHistory, ConversationMessage

logger = logging.getLogger("app.api.conversations")

router = APIRouter()


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationHistory,
    summary="Retrieve conversation history",
)
def get_conversation(conversation_id: str) -> ConversationHistory:
    store = get_store()

    try:
        exists = store.conversation_exists(conversation_id)
    except Exception:  # noqa: BLE001 - never leak an internal failure
        logger.exception(
            "Failed to look up conversation %s", conversation_id
        )
        raise HTTPException(status_code=500, detail="conversation lookup failed")

    if not exists:
        raise HTTPException(status_code=404, detail="conversation not found")

    try:
        messages = store.all_messages(conversation_id)
    except Exception:  # noqa: BLE001 - never leak an internal failure
        logger.exception(
            "Failed to load messages for conversation %s", conversation_id
        )
        raise HTTPException(status_code=500, detail="conversation load failed")

    return ConversationHistory(
        conversation_id=conversation_id,
        messages=[
            ConversationMessage(role=message["role"], content=message["content"])
            for message in messages
        ],
        status="ok",
    )
