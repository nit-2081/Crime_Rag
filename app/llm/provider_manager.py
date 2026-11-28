"""Single entry point for all LLM calls.

One provider serves every agent (see ``llm_config``); the ``agent`` argument is
a log label only and never changes routing. There is no cross-provider
fallback: if the configured provider fails, the error surfaces.

Structured calls are validated with Pydantic. A failed validation triggers one
repair attempt (the model sees its own output and the error), then raises
``StructuredOutputError``.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from threading import RLock
from typing import Any

from pydantic import BaseModel, ValidationError

from app.config.llm_config import ActiveLLM, get_active_llm, get_llm_override
from app.llm.base import (
    BaseProvider,
    LLMResponse,
    Message,
    StructuredOutputError,
    parse_json_text,
)
from app.llm.gemini_provider import GeminiProvider
from app.llm.ollama_provider import OllamaProvider
from app.llm.openai_provider import OpenAICompatibleProvider
from app.llm.openrouter_provider import OpenRouterProvider

logger = logging.getLogger("app.llm")

# Keep prompts/responses out of logs; truncate anything echoed into errors.
_RAW_TEXT_LIMIT = 3000


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve ``$ref``/``$defs`` into a self-contained schema.

    Small models and some gateways (notably Gemini's ``responseSchema``) do not
    understand ``$defs`` references, so Pydantic's nested schemas are inlined.
    """
    defs = schema.get("$defs") or schema.get("definitions") or {}

    def resolve(node: Any, depth: int = 0) -> Any:
        if depth > 12:
            return node
        if isinstance(node, list):
            return [resolve(item, depth + 1) for item in node]
        if not isinstance(node, dict):
            return node

        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            name = ref.rsplit("/", 1)[-1]
            target = defs.get(name)
            if isinstance(target, dict):
                merged = resolve(target, depth + 1)
                overrides = {
                    k: resolve(v, depth + 1)
                    for k, v in node.items()
                    if k != "$ref"
                }
                if isinstance(merged, dict):
                    merged.update(overrides)
                return merged
            return node

        return {
            key: resolve(value, depth + 1)
            for key, value in node.items()
            if key not in {"$defs", "definitions"}
        }

    resolved = resolve(schema)
    return resolved if isinstance(resolved, dict) else schema


def build_provider(active: ActiveLLM) -> BaseProvider:
    """Instantiate the provider selected by ``LLM_PROVIDER``."""
    common = {
        "model": active.model,
        "base_url": active.base_url,
        "api_key": active.api_key,
        "timeout": active.timeout,
        "max_retries": active.max_retries,
    }

    if active.provider == "ollama":
        return OllamaProvider(think=active.think, **common)
    if active.provider == "gemini":
        return GeminiProvider(**common)
    if active.provider == "openrouter":
        return OpenRouterProvider(**common)
    if active.provider == "openai":
        return OpenAICompatibleProvider(**common)

    raise ValueError(f"Unsupported provider: {active.provider!r}")


class ProviderManager:
    """Routes calls to the single active provider."""

    def __init__(self, active: ActiveLLM | None = None) -> None:
        self.active = active or get_active_llm()
        self._provider = build_provider(self.active)
        self._providers = {self.active: self._provider}
        self._providers_lock = RLock()

    def _provider_for_call(self) -> BaseProvider:
        active = get_llm_override()
        if active is None or active == self.active:
            return self._provider
        with self._providers_lock:
            provider = self._providers.get(active)
            if provider is None:
                provider = build_provider(active)
                self._providers[active] = provider
            return provider

    @property
    def provider(self) -> BaseProvider:
        return self._provider

    def _log(self, agent: str, response: LLMResponse, kind: str) -> None:
        logger.info(
            "llm.%s agent=%s provider=%s model=%s latency=%dms tokens=%s/%s",
            kind,
            agent,
            response.provider,
            response.model,
            response.latency_ms,
            response.prompt_tokens,
            response.completion_tokens,
        )

    # ---- plain completion ----------------------------------------------

    def complete(
        self,
        messages: list[Message],
        *,
        agent: str = "generic",
        temperature: float = 0.0,
        max_tokens: int | None = None,
        think: bool | None = None,
    ) -> LLMResponse:
        response = self._provider_for_call().complete(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            think=think,
        )
        self._log(agent, response, "complete")
        return response

    # ---- structured completion -----------------------------------------

    def complete_structured(
        self,
        messages: list[Message],
        output_model: type[BaseModel],
        *,
        agent: str = "generic",
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> BaseModel:
        """Return a validated instance of ``output_model``.

        One repair attempt is made if the first response fails validation.
        """
        schema = inline_schema(output_model.model_json_schema())
        provider = self._provider_for_call()

        response = provider.complete_structured(
            messages, schema, temperature=temperature, max_tokens=max_tokens
        )
        self._log(agent, response, "structured")

        parsed = self._validate(output_model, response.text)
        if parsed is not None:
            return parsed

        # Repair: show the model its output and the validation error.
        repair_messages = list(messages) + [
            {"role": "assistant", "content": response.text[:_RAW_TEXT_LIMIT]},
            {
                "role": "user",
                "content": (
                    "That response did not match the required JSON schema. "
                    "Return corrected JSON only, with no commentary."
                ),
            },
        ]
        retry = provider.complete_structured(
            repair_messages, schema, temperature=temperature, max_tokens=max_tokens
        )
        self._log(agent, retry, "structured-repair")

        parsed = self._validate(output_model, retry.text)
        if parsed is not None:
            return parsed

        raise StructuredOutputError(
            f"{output_model.__name__} validation failed after one repair attempt",
            raw_text=retry.text[:_RAW_TEXT_LIMIT],
        )

    @staticmethod
    def _validate(
        output_model: type[BaseModel], text: str
    ) -> BaseModel | None:
        try:
            payload = parse_json_text(text)
        except StructuredOutputError:
            return None
        try:
            return output_model.model_validate(payload)
        except ValidationError as exc:
            logger.warning(
                "llm validation failed for %s: %s",
                output_model.__name__,
                exc.errors()[:3],
            )
            return None

    # ---- health ---------------------------------------------------------

    def status(self) -> dict[str, Any]:
        ok, reason = self._provider.is_available()
        return {
            "provider": self.active.provider,
            "model": self.active.model,
            "base_url": self.active.base_url,
            "available": ok,
            "reason": reason,
        }


@lru_cache
def get_manager() -> ProviderManager:
    """Process-wide manager for the configured provider."""
    return ProviderManager()
