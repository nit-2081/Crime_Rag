"""Conversational reply agent for out-of-scope / small-talk messages.

The model generates a short, natural reply. For Qwen3, thinking is returned in
a separate Ollama field; only the reply content is exposed to the user.
"""

from __future__ import annotations

from app.llm.provider_manager import get_manager
from app.prompts.smalltalk_prompt import build_messages

DEFAULT_MAX_TOKENS = 1500
DEFAULT_TEMPERATURE = 0.7


class SmalltalkReplyError(Exception):
    """The conversational reply was unusable (e.g. empty)."""


def smalltalk_reply(
    question: str,
    history: list[dict[str, str]],
    *,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> str:
    """Generate a short small-talk reply without exposing model reasoning."""
    response = get_manager().complete(
        build_messages(question, history),
        agent="smalltalk",
        temperature=temperature,
        max_tokens=max_tokens,
        think=True,
    )
    reply = response.text.strip()
    if not reply:
        raise SmalltalkReplyError("conversational reply was empty")
    return reply
