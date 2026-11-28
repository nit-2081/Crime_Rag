"""HTTP + SSE client for the chatbot backend.

This module is deliberately free of Streamlit so it can be unit-tested on its
own. It wraps the three backend endpoints the UI needs:

* ``GET  /api/health``                  - backend health indicator
* ``GET  /api/conversations/{id}``      - full transcript on refresh
* ``POST /api/chat/stream``             - one turn, streamed as SSE

The SSE parser is intentionally small and tolerant: it understands ``event:``
and ``data:`` lines, multi-line ``data`` fields and blank-line event
boundaries, which is all the backend emits.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
_DEFAULT_TIMEOUT = httpx.Timeout(10.0, read=None)


class BackendError(Exception):
    """A backend request failed in a way the UI should surface to the user."""


@dataclass
class SSEEvent:
    """One parsed Server-Sent Event."""

    event: str
    data: dict[str, Any]


@dataclass
class StreamResult:
    """The outcome of a streamed turn, collected from its SSE events.

    Exactly one of ``final`` or ``error`` is set once the stream completes
    normally. ``stages`` keeps the ordered stage events for progress display.
    """

    stages: list[dict[str, Any]] = field(default_factory=list)
    final: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


def _normalise_base_url(base_url: str | None) -> str:
    url = (base_url or DEFAULT_BASE_URL).strip()
    if not url:
        url = DEFAULT_BASE_URL
    return url.rstrip("/")


def parse_sse_stream(lines: Iterator[str]) -> Iterator[SSEEvent]:
    """Turn raw SSE text lines into :class:`SSEEvent` objects.

    Lines arrive without their trailing newline. A blank line terminates an
    event. ``data`` fields may span multiple lines and are JSON-decoded; a
    non-JSON body is wrapped as ``{"message": <text>}`` so callers always get a
    dict.
    """
    event_name = "message"
    data_lines: list[str] = []

    def flush() -> SSEEvent | None:
        nonlocal event_name, data_lines
        if not data_lines:
            event_name = "message"
            return None
        raw = "\n".join(data_lines)
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                payload = {"value": payload}
        except json.JSONDecodeError:
            payload = {"message": raw}
        event = SSEEvent(event=event_name, data=payload)
        event_name = "message"
        data_lines = []
        return event

    for line in lines:
        if line.startswith(":"):
            # Comment / keep-alive ping line.
            continue
        if line == "":
            flushed = flush()
            if flushed is not None:
                yield flushed
            continue
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())

    flushed = flush()
    if flushed is not None:
        yield flushed


class ChatClient:
    """Thin HTTP client over the chatbot backend."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: httpx.Timeout | float | None = None,
    ) -> None:
        self.base_url = _normalise_base_url(base_url)
        self._timeout = timeout if timeout is not None else _DEFAULT_TIMEOUT

    # ---- health ---------------------------------------------------------

    def health(self) -> dict[str, Any]:
        """Return the backend health payload or raise :class:`BackendError`."""
        try:
            response = httpx.get(
                f"{self.base_url}/api/health", timeout=self._timeout
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"backend health check failed: {exc}") from exc

    def is_healthy(self) -> bool:
        try:
            payload = self.health()
        except BackendError:
            return False
        return payload.get("status") == "ok"

    def models(self) -> dict[str, Any]:
        """Return configured model choices; model credentials stay server-side."""
        try:
            response = httpx.get(f"{self.base_url}/api/models", timeout=self._timeout)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"failed to load available models: {exc}") from exc

    # ---- history --------------------------------------------------------

    def history(self, conversation_id: str) -> list[dict[str, str]]:
        """Return the full transcript, or an empty list for an unknown id."""
        try:
            response = httpx.get(
                f"{self.base_url}/api/conversations/{conversation_id}",
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise BackendError(f"failed to load conversation: {exc}") from exc

        if response.status_code == 404:
            return []
        try:
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise BackendError(f"failed to load conversation: {exc}") from exc

        payload = response.json()
        return list(payload.get("messages", []))

    # ---- streaming chat -------------------------------------------------

    def stream_chat(
        self,
        message: str,
        conversation_id: str | None = None,
        model_id: str | None = None,
        include_sql: bool = False,
    ) -> Iterator[SSEEvent]:
        """Yield SSE events for one turn.

        Network and transport failures are converted into a synthetic
        ``error`` event so the UI has a single, uniform failure path.
        """
        body: dict[str, Any] = {"message": message}
        if conversation_id:
            body["conversation_id"] = conversation_id
        if model_id:
            body["model_id"] = model_id
        if include_sql:
            body["include_sql"] = True

        try:
            with httpx.stream(
                "POST",
                f"{self.base_url}/api/chat/stream",
                json=body,
                timeout=self._timeout,
            ) as response:
                if response.status_code != 200:
                    response.read()
                    yield SSEEvent(
                        event="error",
                        data={
                            "code": "backend_error",
                            "message": (
                                "The backend rejected the request "
                                f"(HTTP {response.status_code})."
                            ),
                        },
                    )
                    return
                yield from parse_sse_stream(response.iter_lines())
        except httpx.HTTPError as exc:
            yield SSEEvent(
                event="error",
                data={
                    "code": "connection_failed",
                    "message": f"Could not reach the backend: {exc}",
                },
            )

    def run_turn(
        self,
        message: str,
        conversation_id: str | None = None,
        model_id: str | None = None,
    ) -> StreamResult:
        """Consume a streamed turn into a :class:`StreamResult`.

        Convenience for callers that want the collected outcome rather than a
        live event stream.
        """
        result = StreamResult()
        for event in self.stream_chat(message, conversation_id, model_id):
            if event.event == "stage":
                result.stages.append(event.data)
            elif event.event == "final":
                result.final = event.data
            elif event.event == "error":
                result.error = event.data
        if result.final is None and result.error is None:
            result.error = {
                "code": "stream_incomplete",
                "message": "The backend closed the connection unexpectedly.",
            }
        return result
