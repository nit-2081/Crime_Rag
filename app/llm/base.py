"""Provider-agnostic LLM interface and shared plumbing.

Every provider implements the same two operations:

* ``complete()``            - plain text completion
* ``complete_structured()`` - completion constrained to a JSON schema

The manager layer (``provider_manager``) adds agent labelling, Pydantic
validation and repair retries. Providers here deal only with transport,
authentication, retries and response parsing.

All providers use ``httpx`` directly so behaviour (timeouts, retry policy,
error mapping) is identical across them and no vendor SDKs are required.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

Message = dict[str, str]

# HTTP statuses worth retrying (transient / rate limiting).
_RETRY_STATUSES = {408, 409, 429, 500, 502, 503, 504}
_AUTH_STATUSES = {401, 403}
_VALID_ROLES = {"system", "user", "assistant"}

# Never let a backend error body flood logs or exceptions.
_ERROR_BODY_LIMIT = 300


class ProviderError(RuntimeError):
    """Base class for LLM provider failures."""


class ProviderAuthError(ProviderError):
    """Credentials are missing, invalid or expired."""


class ProviderUnavailable(ProviderError):
    """Provider could not be reached or kept failing transiently."""


class StructuredOutputError(ProviderError):
    """The model's output could not be parsed or failed validation."""

    def __init__(self, message: str, raw_text: str = "") -> None:
        super().__init__(message)
        self.raw_text = raw_text


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    latency_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def normalise_messages(messages: list[Message]) -> list[Message]:
    """Validate and copy a message list into the canonical shape."""
    normalised: list[Message] = []
    for message in messages:
        role = str(message.get("role", "user")).lower()
        if role not in _VALID_ROLES:
            raise ValueError(f"Unsupported message role: {role!r}")
        content = message.get("content", "")
        normalised.append({"role": role, "content": "" if content is None else str(content)})
    if not normalised:
        raise ValueError("At least one message is required")
    return normalised


def parse_json_text(text: str) -> Any:
    """Extract JSON from model output, tolerating code fences and prose."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise StructuredOutputError("Model returned an empty response")

    if cleaned.startswith("```"):
        # Drop the opening fence (```json / ```JSON / ```).
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Last resort: slice from the first brace/bracket to the last.
    for opener, closer in (("{", "}"), ("[", "]")):
        start = cleaned.find(opener)
        end = cleaned.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                continue

    raise StructuredOutputError("Response was not valid JSON", raw_text=text)


class BaseProvider(ABC):
    """Common transport, retry and error-handling behaviour."""

    name: str = "base"

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str = "",
        timeout: int = 120,
        max_retries: int = 2,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key or ""
        self.timeout = timeout
        self.max_retries = max(0, max_retries)

    @property
    def api_key(self) -> str:
        return self._api_key

    def require_api_key(self) -> None:
        if not self._api_key:
            raise ProviderAuthError(f"{self.name}: API key is not configured")

    # ---- to implement in subclasses -------------------------------------

    @abstractmethod
    def complete(
        self,
        messages: list[Message],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        think: bool | None = None,
    ) -> LLMResponse:
        """Return a plain-text completion.

        ``think`` is an optional per-call override for thinking models
        (currently only honoured by the Ollama provider); other providers
        ignore it.
        """

    @abstractmethod
    def complete_structured(
        self,
        messages: list[Message],
        schema: dict[str, Any],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Return a completion constrained to ``schema`` (JSON Schema)."""

    # ---- optional -------------------------------------------------------

    def is_available(self) -> tuple[bool, str]:
        """Cheap reachability check. Returns ``(ok, reason)``."""
        return True, ""

    # ---- shared transport ----------------------------------------------

    def _post(
        self,
        url: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        """POST with bounded retries on transient failures.

        Auth failures raise immediately (retrying a bad key is pointless).
        """
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = httpx.post(
                    url,
                    json=json_body,
                    headers=headers or {},
                    params=params,
                    timeout=self.timeout,
                )
            except httpx.TransportError as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    raise ProviderUnavailable(
                        f"{self.name}: cannot reach {url} ({exc.__class__.__name__})"
                    ) from exc
                time.sleep(min(2**attempt, 4))
                continue

            if response.status_code in _AUTH_STATUSES:
                raise ProviderAuthError(
                    f"{self.name}: authentication failed "
                    f"(HTTP {response.status_code})"
                )

            if response.status_code in _RETRY_STATUSES and attempt < self.max_retries:
                time.sleep(min(2**attempt, 4))
                continue

            if response.status_code >= 400:
                body = response.text[:_ERROR_BODY_LIMIT]
                raise ProviderError(
                    f"{self.name}: HTTP {response.status_code}: {body}"
                )

            return response

        raise ProviderUnavailable(f"{self.name}: request failed ({last_error})")

    def _get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> httpx.Response:
        try:
            return httpx.get(
                url, params=params, headers=headers or {}, timeout=timeout or 10
            )
        except httpx.TransportError as exc:
            raise ProviderUnavailable(
                f"{self.name}: cannot reach {url} ({exc.__class__.__name__})"
            ) from exc


def elapsed_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)
