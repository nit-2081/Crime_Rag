"""Endpoints for the local user's saved conversations and preferences."""

from fastapi import APIRouter, HTTPException

from app.storage.sqlite_memory import (
    conversation_exists,
    create_conversation,
    get_memories,
    get_messages,
    list_conversations,
)

router = APIRouter()


@router.get("/conversations", summary="List saved conversations")
def conversations() -> dict:
    return {"conversations": list_conversations()}


@router.post("/conversations", summary="Create a conversation")
def new_conversation() -> dict[str, str]:
    return create_conversation()


@router.get("/conversations/{conversation_id}", summary="Load a conversation")
def conversation(conversation_id: str) -> dict:
    if not conversation_exists(conversation_id):
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"conversation_id": conversation_id, "messages": get_messages(conversation_id)}


@router.get("/memory", summary="List saved user preferences")
def memory() -> dict[str, list[str]]:
    return {"memories": get_memories()}
