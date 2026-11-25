"""OpenRouter provider.

OpenRouter exposes an OpenAI-compatible ``/chat/completions`` API, so the
transport is inherited. Only the attribution headers and the provider name
differ.

Inactive while ``LLM_PROVIDER`` selects a different provider. Note: a 401 from
OpenRouter means the API key is invalid/expired; that surfaces as
``ProviderAuthError`` rather than being retried.
"""

from __future__ import annotations

from app.llm.openai_provider import OpenAICompatibleProvider


class OpenRouterProvider(OpenAICompatibleProvider):
    name = "openrouter"

    def headers(self) -> dict[str, str]:
        headers = super().headers()
        # Optional attribution headers recommended by OpenRouter.
        headers["HTTP-Referer"] = "http://localhost:8000"
        headers["X-Title"] = "Crime Chatbot"
        return headers
