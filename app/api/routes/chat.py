"""Chat endpoint.

The endpoint currently defines the contract only. In a later phase it will
invoke the LangGraph workflow (classify -> retrieve -> plan -> SQL -> analyze).
"""

import uuid

from fastapi import APIRouter

from app.schemas.api_models import ChatRequest, ChatResponse

router = APIRouter()


@router.post("/chat", response_model=ChatResponse, summary="Submit a chat message")
def chat(request: ChatRequest) -> ChatResponse:
    conversation_id = request.conversation_id or str(uuid.uuid4())

    return ChatResponse(
        conversation_id=conversation_id,
        answer=(
            "The chat workflow is not implemented yet. This endpoint will be "
            "connected to the LangGraph pipeline in a later phase."
        ),
        status="not_implemented",
        data=None,
    )
