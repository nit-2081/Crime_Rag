"""HTTP client for the simple chatbot backend."""

from __future__ import annotations

from typing import Any

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
_TIMEOUT = httpx.Timeout(10.0, read=180.0)


class BackendError(Exception):
    """A backend request failed."""


def _normalise_base_url(base_url: str | None) -> str:
    url = (base_url or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    return url.rstrip("/")


class ChatClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = _normalise_base_url(base_url)

    def is_healthy(self) -> bool:
        try:
            response = httpx.get(f"{self.base_url}/api/health", timeout=5.0)
            response.raise_for_status()
            return response.json().get("status") == "ok"
        except httpx.HTTPError:
            return False

    def models(self) -> dict[str, Any]:
        try:
            response = httpx.get(f"{self.base_url}/api/models", timeout=10.0)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"failed to load models: {exc}") from exc

    def conversations(self) -> list[dict[str, str]]:
        return self._get("/api/conversations").get("conversations", [])

    def conversation(self, conversation_id: str) -> dict[str, Any]:
        return self._get(f"/api/conversations/{conversation_id}")

    def new_conversation(self) -> dict[str, str]:
        try:
            response = httpx.post(f"{self.base_url}/api/conversations", timeout=10.0)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"failed to create conversation: {exc}") from exc

    def memories(self) -> list[str]:
        return self._get("/api/memory").get("memories", [])

    def _get(self, path: str) -> dict[str, Any]:
        try:
            response = httpx.get(f"{self.base_url}{path}", timeout=10.0)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"failed to load saved data: {exc}") from exc

    def chat(
        self,
        message: str,
        model_id: str | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            response = httpx.post(
                f"{self.base_url}/api/chat",
                json={
                    "message": message,
                    "model_id": model_id,
                    "conversation_id": conversation_id,
                },
                timeout=_TIMEOUT,
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"chat request failed: {exc}") from exc
