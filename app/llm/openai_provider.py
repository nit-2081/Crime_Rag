"""OpenAI-compatible chat provider.

OpenAI, OpenRouter and most hosted gateways share the ``/chat/completions``
contract, so the transport lives here and vendors subclass it. Structured
output prefers ``json_schema`` and degrades to ``json_object`` when a gateway
rejects the stricter mode.

Inactive while ``LLM_PROVIDER`` selects a different provider.
"""

from __future__ import annotations

import time
from typing import Any

from app.llm.base import (
    BaseProvider,
    LLMResponse,
    Message,
    ProviderError,
    StructuredOutputError,
    elapsed_ms,
    normalise_messages,
)


class OpenAICompatibleProvider(BaseProvider):
    name = "openai"

    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def is_available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, f"{self.name.upper()}_API_KEY is not configured"
        try:
            response = self._get(
                f"{self.base_url}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=10,
            )
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        if response.status_code in (401, 403):
            return False, "authentication failed (key invalid or expired)"
        if response.status_code != 200:
            return False, f"HTTP {response.status_code}"
        return True, ""

    # ---- payload --------------------------------------------------------

    def _payload(
        self,
        messages: list[Message],
        temperature: float,
        max_tokens: int | None,
        response_format: dict[str, Any] | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": normalise_messages(messages),
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format
        return payload

    def _chat(
        self,
        messages: list[Message],
        *,
        temperature: float,
        max_tokens: int | None,
        response_format: dict[str, Any] | None,
    ) -> LLMResponse:
        self.require_api_key()
        start = time.perf_counter()
        url = f"{self.base_url}/chat/completions"
        payload = self._payload(messages, temperature, max_tokens, response_format)
        try:
            response = self._post(url, json_body=payload, headers=self.headers())
        except ProviderError as exc:
            # Newer OpenAI models reject max_tokens and explicitly require
            # max_completion_tokens. Retry only for that specific error.
            error = str(exc).lower()
            if (
                max_tokens is None
                or "max_tokens" not in error
                or "max_completion_tokens" not in error
                or "unsupported parameter" not in error
            ):
                raise
            payload = dict(payload)
            payload.pop("max_tokens", None)
            payload["max_completion_tokens"] = max_tokens
            response = self._post(url, json_body=payload, headers=self.headers())
        data = response.json()

        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(f"{self.name}: no choices returned")

        text = (choices[0].get("message") or {}).get("content") or ""
        usage = data.get("usage", {}) or {}

        return LLMResponse(
            text=text,
            provider=self.name,
            model=data.get("model", self.model),
            latency_ms=elapsed_ms(start),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            raw={"finish_reason": choices[0].get("finish_reason")},
        )

    # ---- public API -----------------------------------------------------

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        think: bool | None = None,  # noqa: ARG002 - honoured only by Ollama
    ) -> LLMResponse:
        return self._chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=None,
        )

    def complete_structured(
        self,
        messages: list[Message],
        schema: dict[str, Any],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        strict_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "structured_output",
                "schema": schema,
                "strict": False,
            },
        }
        try:
            result = self._chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=strict_format,
            )
        except ProviderError as exc:
            # Many gateways/models reject json_schema; json_object still
            # guarantees valid JSON, and Pydantic validates the shape.
            if "HTTP 400" not in str(exc):
                raise
            result = self._chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )

        if not result.text.strip():
            raise StructuredOutputError(
                f"{self.name}: empty structured response", raw_text=result.text
            )
        return result
