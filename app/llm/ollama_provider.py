"""Ollama provider (local inference).

Talks to the Ollama HTTP API directly. Two quirks matter in practice:

* ``qwen3`` and similar models are *thinking* models. Thinking tokens consume
  the output budget, so a small ``num_predict`` yields an empty answer. The
  ``think`` flag (from ``OLLAMA_THINK``) is passed through explicitly.
* Structured output uses Ollama's ``format`` field with a JSON Schema, which
  constrains decoding rather than merely asking for JSON.

No API key is required for a local Ollama server.
"""

from __future__ import annotations

import re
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


_THINK_OPEN = re.compile(r"<think(?:ing)?\b[^>]*>", re.IGNORECASE)
_THINK_CLOSE = re.compile(r"</think(?:ing)?", re.IGNORECASE)


def _strip_thinking(text: str) -> str:
    """Drop inline reasoning that qwen3 emits inside ``content``.

    With ``think=false`` the model still reasons, but writes it into the
    message content and closes it with a malformed ``</think`` marker (often
    ``</think``, ``</thinking>`` or ``</think\\n``). Everything after the last
    marker is the real answer.
    """
    if not text:
        return ""

    # Ollama/Qwen may put reasoning in content despite think=false. If there is
    # a closing marker, only the text after the final marker is user-facing.
    closing_markers = list(_THINK_CLOSE.finditer(text))
    if closing_markers:
        return text[closing_markers[-1].end():].lstrip(">\r\n\t ").strip()

    # Never expose an unfinished tagged reasoning block. Keeping any text
    # before the tag allows a model to return a short preamble plus a reply.
    opening_marker = _THINK_OPEN.search(text)
    if opening_marker:
        return text[:opening_marker.start()].strip()

    return text.strip()


class OllamaProvider(BaseProvider):
    name = "ollama"

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str = "",
        timeout: int = 120,
        max_retries: int = 2,
        think: bool = False,
    ) -> None:
        super().__init__(
            model=model,
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
        )
        self.think = think

    # ---- availability ---------------------------------------------------

    def is_available(self) -> tuple[bool, str]:
        try:
            response = self._get(f"{self.base_url}/api/tags", timeout=8)
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            return False, f"cannot reach Ollama at {self.base_url}: {exc}"

        if response.status_code != 200:
            return False, f"Ollama returned HTTP {response.status_code}"

        names = [m.get("name", "") for m in response.json().get("models", [])]
        if not names:
            return False, "Ollama is running but has no models installed"

        wanted = self.model.lower()
        wanted_base = wanted.split(":", 1)[0]
        for name in names:
            lowered = name.lower()
            if lowered == wanted or lowered.split(":", 1)[0] == wanted_base:
                return True, ""
        return False, f"model {self.model!r} not installed (available: {names})"

    # ---- payload --------------------------------------------------------

    def _payload(
        self,
        messages: list[Message],
        temperature: float,
        max_tokens: int | None,
        schema: dict[str, Any] | None,
        think: bool | None = None,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": temperature}
        if max_tokens is not None:
            options["num_predict"] = max_tokens

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": normalise_messages(messages),
            "stream": False,
            # A per-call override wins; otherwise use the configured default.
            # With think=True, Ollama returns reasoning in a separate field and
            # keeps ``content`` clean, which avoids chain-of-thought leaking.
            "think": self.think if think is None else think,
            "options": options,
        }
        if schema is not None:
            payload["format"] = schema
        return payload

    def _chat(
        self,
        messages: list[Message],
        *,
        temperature: float,
        max_tokens: int | None,
        schema: dict[str, Any] | None,
        think: bool | None = None,
    ) -> LLMResponse:
        start = time.perf_counter()
        response = self._post(
            f"{self.base_url}/api/chat",
            json_body=self._payload(
                messages, temperature, max_tokens, schema, think
            ),
        )
        data = response.json()

        message = data.get("message", {}) or {}
        text = _strip_thinking(message.get("content", "") or "")
        thinking = message.get("thinking", "") or ""

        if not text.strip() and thinking:
            raise ProviderError(
                "ollama: model produced only thinking output; "
                "increase max_tokens or set OLLAMA_THINK=false"
            )
        if not text.strip():
            raise ProviderError(
                "ollama: empty response; the model may have used its whole "
                "budget thinking. Increase max_tokens."
            )

        return LLMResponse(
            text=text,
            provider=self.name,
            model=self.model,
            latency_ms=elapsed_ms(start),
            prompt_tokens=data.get("prompt_eval_count"),
            completion_tokens=data.get("eval_count"),
            raw={"done_reason": data.get("done_reason")},
        )

    # ---- public API -----------------------------------------------------

    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        think: bool | None = None,
    ) -> LLMResponse:
        return self._chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            schema=None,
            think=think,
        )

    def complete_structured(
        self,
        messages: list[Message],
        schema: dict[str, Any],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        result = self._chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            schema=schema,
        )
        if not result.text.strip():
            raise StructuredOutputError(
                "ollama: empty structured response", raw_text=result.text
            )
        return result
