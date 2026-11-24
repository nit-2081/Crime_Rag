"""Conversation history endpoint.

Placeholder contract for now; persistent conversation memory is implemented in
Phase 6.
"""

from fastapi import APIRouter

from app.schemas.api_models import ConversationHistory

router = APIRouter()


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationHistory,
    summary="Retrieve conversation history",
)
def get_conversation(conversation_id: str) -> ConversationHistory:
    return ConversationHistory(
        conversation_id=conversation_id,
        messages=[],
        status="not_implemented",
    )
