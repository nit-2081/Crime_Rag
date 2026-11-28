"""Resolve the one active LLM provider for the whole application.

``LLM_PROVIDER`` selects a single provider; every agent uses that provider and
its configured model. Nothing is mixed per agent, and there is no cross-provider
fallback - a failure surfaces instead of silently changing model quality.

Supported values: ``ollama`` | ``gemini`` | ``openrouter`` | ``openai``.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from collections.abc import Iterator

from app.config.settings import get_settings

SUPPORTED_PROVIDERS = ("ollama", "gemini", "openrouter", "openai")
_MODEL_OVERRIDE: ContextVar[ActiveLLM | None] = ContextVar(
    "llm_model_override", default=None
)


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


def available_llm_models() -> list[dict[str, str]]:
    """Configured model choices safe to expose to the frontend (no secrets)."""
    settings = get_settings()
    candidates = [
        ("ollama", settings.ollama_model.strip(), bool(settings.ollama_model.strip())),
        ("openai", settings.openai_model.strip(), bool(settings.openai_api_key.get_secret_value())),
        ("openrouter", settings.openrouter_model.strip(), bool(settings.openrouter_api_key.get_secret_value())),
        ("gemini", settings.gemini_model.strip(), bool(settings.gemini_api_key.get_secret_value())),
    ]
    return [
        {"id": f"{provider}:{model}", "provider": provider, "model": model,
         "label": f"{model} ({provider})"}
        for provider, model, configured in candidates
        if model and configured
    ]


def get_active_llm(model_id: str | None = None) -> ActiveLLM:
    """Resolve ``LLM_PROVIDER`` plus the matching model settings.

    Raises ``ValueError`` when the provider is unknown or its model is unset, so
    misconfiguration fails at start-up rather than mid-request.
    """
    settings = get_settings()
    provider = (settings.llm_provider or "ollama").strip().lower()
    selected_model = ""
    if model_id:
        selected = next(
            (item for item in available_llm_models() if item["id"] == model_id),
            None,
        )
        if selected is None:
            raise ValueError("The selected model is not configured on this server")
        provider = selected["provider"]
        selected_model = selected["model"]

    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM_PROVIDER {provider!r}. "
            f"Choose one of: {', '.join(SUPPORTED_PROVIDERS)}"
        )

    if provider == "ollama":
        model = selected_model or settings.ollama_model.strip()
        base_url = settings.ollama_base_url
        api_key = ""
    elif provider == "gemini":
        model = selected_model or settings.gemini_model.strip()
        base_url = settings.gemini_base_url
        api_key = settings.gemini_api_key.get_secret_value()
    elif provider == "openrouter":
        model = selected_model or settings.openrouter_model.strip()
        base_url = settings.openrouter_base_url
        api_key = settings.openrouter_api_key.get_secret_value()
    else:  # openai
        model = selected_model or settings.openai_model.strip()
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


@contextmanager
def use_llm_model(model_id: str | None) -> Iterator[None]:
    """Apply a validated model choice to LLM calls in this request context."""
    active = get_active_llm(model_id) if model_id else None
    token: Token[ActiveLLM | None] = _MODEL_OVERRIDE.set(active)
    try:
        yield
    finally:
        _MODEL_OVERRIDE.reset(token)


def get_llm_override() -> ActiveLLM | None:
    return _MODEL_OVERRIDE.get()


@lru_cache
def describe_active_llm() -> str:
    """Human-readable one-liner for logs and health output."""
    active = get_active_llm()
    return f"{active.provider}/{active.model}"
