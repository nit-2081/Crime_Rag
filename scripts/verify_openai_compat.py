"""Focused regression for OpenAI max_completion_tokens compatibility."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app.llm.base import ProviderError  # noqa: E402
from app.llm.openai_provider import OpenAICompatibleProvider  # noqa: E402


def check_new_model_token_parameter() -> None:
    provider = OpenAICompatibleProvider(
        model="gpt-5.4-mini",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
    )
    payloads = []

    def fake_post(url, *, json_body, headers=None, **kwargs):
        payloads.append(json_body)
        if len(payloads) == 1:
            raise ProviderError(
                "openai: HTTP 400: Unsupported parameter: 'max_tokens'. "
                "Use 'max_completion_tokens' instead."
            )
        return httpx.Response(
            200,
            json={
                "model": "gpt-5.4-mini",
                "choices": [{"message": {"content": "ok"}}],
            },
        )

    provider._post = fake_post
    result = provider.complete(
        [{"role": "user", "content": "hello"}], max_tokens=120
    )

    assert result.text == "ok"
    assert payloads[0]["max_tokens"] == 120
    assert "max_completion_tokens" not in payloads[0]
    assert payloads[1]["max_completion_tokens"] == 120
    assert "max_tokens" not in payloads[1]


if __name__ == "__main__":
    check_new_model_token_parameter()
    print("PASS OpenAI retries with max_completion_tokens when required")
