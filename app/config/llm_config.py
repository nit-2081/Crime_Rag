"""Resolve the one active LLM provider for the whole application.

``LLM_PROVIDER`` selects a single provider; every agent uses that provider and
its configured model. Nothing is mixed per agent, and there is no cross-provider
fallback - a failure surfaces instead of silently changing model quality.

Supported values: ``ollama`` | ``gemini`` | ``openrouter`` | ``openai``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from app.config.settings import get_settings

SUPPORTED_PROVIDERS = ("ollama", "gemini", "openrouter", "openai")


@dataclass(frozen=True)
class ActiveLLM:
    """The resolved provider configuration shared by every agent."""

    provider: str
    model: str
    base_url: str
    api_key: str
    timeout: int
    max_retries: int
    think: bool


def get_active_llm() -> ActiveLLM:
    """Resolve ``LLM_PROVIDER`` plus the matching model settings.

    Raises ``ValueError`` when the provider is unknown or its model is unset, so
    misconfiguration fails at start-up rather than mid-request.
    """
    settings = get_settings()
    provider = (settings.llm_provider or "ollama").strip().lower()

    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM_PROVIDER {provider!r}. "
            f"Choose one of: {', '.join(SUPPORTED_PROVIDERS)}"
        )

    if provider == "ollama":
        model = settings.ollama_model.strip()
        base_url = settings.ollama_base_url
        api_key = ""
    elif provider == "gemini":
        model = settings.gemini_model.strip()
        base_url = settings.gemini_base_url
        api_key = settings.gemini_api_key.get_secret_value()
    elif provider == "openrouter":
        model = settings.openrouter_model.strip()
        base_url = settings.openrouter_base_url
        api_key = settings.openrouter_api_key.get_secret_value()
    else:  # openai
        model = settings.openai_model.strip()
        base_url = settings.openai_base_url
        api_key = settings.openai_api_key.get_secret_value()

    if not model:
        raise ValueError(
            f"No model configured for LLM_PROVIDER={provider!r}. "
            "Set the matching *_MODEL environment variable."
        )

    return ActiveLLM(
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        think=settings.ollama_think if provider == "ollama" else False,
    )


@lru_cache
def describe_active_llm() -> str:
    """Human-readable one-liner for logs and health output."""
    active = get_active_llm()
    return f"{active.provider}/{active.model}"
