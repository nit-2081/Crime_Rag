"""Google Gemini provider.

Uses the REST ``generateContent`` endpoint. Gemini's ``responseSchema`` is a
reduced OpenAPI-style schema: property types are uppercase and it rejects
``$defs``/``$ref``/``additionalProperties``/``$schema``. Schemas are converted
before being sent, so callers can pass plain JSON Schema.
"""

from __future__ import annotations

import time
from typing import Any

from app.llm.base import (
    BaseProvider,
    LLMResponse,
    Message,
    ProviderAuthError,
    ProviderError,
    StructuredOutputError,
    elapsed_ms,
    normalise_messages,
)

_TYPE_MAP = {
    "object": "OBJECT",
    "array": "ARRAY",
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "null": "STRING",
}

# Keys Gemini's responseSchema does not accept.
_UNSUPPORTED_KEYS = {
    "$schema",
    "$id",
    "$defs",
    "definitions",
    "additionalProperties",
    "title",
    "default",
    "examples",
    "const",
    "prefixItems",
}


def to_gemini_schema(node: Any) -> Any:
    """Convert JSON Schema to the subset Gemini accepts."""
    if isinstance(node, list):
        return [to_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {}

    # Flatten nullable unions to their single non-null branch.
    union = node.get("anyOf") or node.get("oneOf")
    if isinstance(union, list):
        branches = [b for b in union if isinstance(b, dict) and b.get("type") != "null"]
        if len(branches) == 1:
            merged = {k: v for k, v in node.items() if k not in {"anyOf", "oneOf"}}
            merged.update(branches[0])
            return to_gemini_schema(merged)
        node = dict(union[0]) if union else node

    for key, value in node.items():
        if key in _UNSUPPORTED_KEYS:
            continue
        if key == "type" and isinstance(value, str):
            out["type"] = _TYPE_MAP.get(value, value.upper())
        elif key == "properties" and isinstance(value, dict):
            out["properties"] = {
                name: to_gemini_schema(spec) for name, spec in value.items()
            }
        elif key == "items":
            out["items"] = to_gemini_schema(value)
        elif key == "required" and isinstance(value, list):
            out["required"] = [str(v) for v in value]
        else:
            out[key] = value

    # Gemini requires OBJECT nodes to declare properties.
    if out.get("type") == "OBJECT" and "properties" not in out:
        out["properties"] = {}
    return out


class GeminiProvider(BaseProvider):
    name = "gemini"

    def is_available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "GEMINI_API_KEY is not configured"
        try:
            response = self._get(
                f"{self.base_url}/v1beta/models",
                params={"key": self.api_key},
                timeout=10,
            )
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

        if response.status_code in (401, 403):
            return False, "authentication failed (check GEMINI_API_KEY)"
        if response.status_code != 200:
            return False, f"HTTP {response.status_code}"

        names = [m.get("name", "") for m in response.json().get("models", [])]
        if f"models/{self.model}" in names:
            return True, ""
        return False, f"model {self.model!r} not available to this key"

    # ---- payload --------------------------------------------------------

    def _payload(
        self,
        messages: list[Message],
        temperature: float,
        max_tokens: int | None,
        schema: dict[str, Any] | None,
    ) -> dict[str, Any]:
        messages = normalise_messages(messages)
        system_parts = [m["content"] for m in messages if m["role"] == "system"]

        contents = [
            {
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m["role"] != "system"
        ]
        if not contents:
            contents = [{"role": "user", "parts": [{"text": ""}]}]

        generation: dict[str, Any] = {"temperature": temperature}
        if max_tokens is not None:
            generation["maxOutputTokens"] = max_tokens
        if schema is not None:
            generation["responseMimeType"] = "application/json"
            generation["responseSchema"] = to_gemini_schema(schema)

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation,
        }
        if system_parts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n\n".join(system_parts)}]
            }
        return payload

    def _generate(
        self,
        messages: list[Message],
        *,
        temperature: float,
        max_tokens: int | None,
        schema: dict[str, Any] | None,
    ) -> LLMResponse:
        self.require_api_key()
        start = time.perf_counter()
        response = self._post(
            f"{self.base_url}/v1beta/models/{self.model}:generateContent",
            json_body=self._payload(messages, temperature, max_tokens, schema),
            params={"key": self.api_key},
        )
        data = response.json()

        candidates = data.get("candidates") or []
        if not candidates:
            blocked = data.get("promptFeedback", {})
            raise ProviderError(f"gemini: no candidates returned ({blocked})")

        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(part.get("text", "") for part in parts)
        usage = data.get("usageMetadata", {}) or {}

        return LLMResponse(
            text=text,
            provider=self.name,
            model=self.model,
            latency_ms=elapsed_ms(start),
            prompt_tokens=usage.get("promptTokenCount"),
            completion_tokens=usage.get("candidatesTokenCount"),
            raw={"finish_reason": candidates[0].get("finishReason")},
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
        return self._generate(
            messages, temperature=temperature, max_tokens=max_tokens, schema=None
        )

    def complete_structured(
        self,
        messages: list[Message],
        schema: dict[str, Any],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        result = self._generate(
            messages, temperature=temperature, max_tokens=max_tokens, schema=schema
        )
        if not result.text.strip():
            raise StructuredOutputError(
                "gemini: empty structured response", raw_text=result.text
            )
        return result
