"""Pydantic models for the chat API."""

from typing import Any, Literal

from pydantic import BaseModel, Field

ResponseStatus = Literal["ok", "error"]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, description="User message.")
    conversation_id: str | None = Field(
        default=None,
        description="Existing conversation id; omitted to start a new conversation.",
    )
    model_id: str | None = Field(
        default=None,
        description="Configured model id from GET /api/models.",
    )
    history: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Prior turns as {role, content} dicts.",
    )


class ChatResponse(BaseModel):
    answer: str
    conversation_id: str
    status: ResponseStatus = "ok"


class LLMModelOption(BaseModel):
    id: str
    provider: str
    model: str
    label: str


class LLMModelsResponse(BaseModel):
    models: list[LLMModelOption]
    default_model_id: str


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    app_env: str
    version: str
