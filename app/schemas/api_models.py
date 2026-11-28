"""Pydantic models for the FastAPI request/response contract.

These models define the frontend-facing API only. Agent-internal structured
outputs belong in ``agent_models.py`` and ``query_models.py``.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

ResponseStatus = Literal["ok", "clarification", "out_of_scope", "error"]


class ChatRequest(BaseModel):
    conversation_id: str | None = Field(
        default=None,
        description=(
            "Existing conversation identifier. Omit or leave empty to start "
            "a new conversation."
        ),
    )
    message: str = Field(
        min_length=1,
        description="Natural-language message from the user.",
    )
    model_id: str | None = Field(
        default=None,
        description="Optional configured model id returned by GET /api/models.",
    )
    include_sql: bool = Field(
        default=False,
        description="Include generated parameterized SQL in successful response data.",
    )


class LLMModelOption(BaseModel):
    id: str
    provider: str
    model: str
    label: str


class LLMModelsResponse(BaseModel):
    models: list[LLMModelOption]
    default_model_id: str


class ChatResponse(BaseModel):
    conversation_id: str = Field(
        description="Conversation identifier to send back on the next turn.",
    )
    answer: str = Field(description="Natural-language answer for the user.")
    status: ResponseStatus = "ok"
    data: dict[str, Any] | None = Field(
        default=None,
        description="Optional structured result payload (rows, plan, SQL, etc.).",
    )


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str


class ConversationHistory(BaseModel):
    conversation_id: str
    messages: list[ConversationMessage] = Field(default_factory=list)
    status: ResponseStatus = "ok"


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    app_env: str
    version: str
