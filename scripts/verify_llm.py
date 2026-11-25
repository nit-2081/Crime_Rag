"""Verify the LLM layer: is the configured provider actually working?

Checks, in order:

1. Configuration resolves (``LLM_PROVIDER`` + matching model).
2. The provider is reachable and the model is installed/available.
3. A plain completion returns text.
4. A structured completion passes Pydantic validation.

Exits non-zero on failure. Unconfigured/disabled providers are reported but do
not fail the run - only the *active* provider is graded.

Usage:
    python scripts/verify_llm.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from typing import Literal  # noqa: E402

from pydantic import BaseModel, Field  # noqa: E402

from app.llm.base import (  # noqa: E402
    ProviderAuthError,
    ProviderError,
    ProviderUnavailable,
    StructuredOutputError,
)
from app.llm.provider_manager import get_manager  # noqa: E402


class _Probe(BaseModel):
    """Tiny structured-output probe."""

    status: Literal["ok"] = Field(description="Always 'ok'")
    message: str = Field(description="A short greeting")


def _line(passed: bool, label: str, detail: str = "") -> None:
    mark = "PASS" if passed else "FAIL"
    suffix = f"  ({detail})" if detail else ""
    print(f"  [{mark}] {label}{suffix}")


def main() -> int:
    print("=== LLM layer verification ===\n")

    # 1. Configuration.
    try:
        manager = get_manager()
        active = manager.active
    except Exception as exc:  # noqa: BLE001
        print(f"  [FAIL] configuration: {exc}")
        print("\nRESULT: FAIL - cannot resolve LLM configuration")
        return 1

    print(f"ACTIVE PROVIDER: {active.provider}")
    print(f"MODEL          : {active.model}")
    print(f"BASE URL       : {active.base_url}")
    print(f"TIMEOUT/RETRIES: {active.timeout}s / {active.max_retries}")
    if active.provider == "ollama":
        print(f"THINK MODE     : {active.think}")
    print()

    failures = 0

    # 2. Availability.
    ok, reason = manager.provider.is_available()
    _line(ok, "provider reachable and model available", reason)
    if not ok:
        failures += 1

    # 3. Plain completion.
    if ok:
        started = time.perf_counter()
        try:
            response = manager.complete(
                [
                    {
                        "role": "user",
                        "content": "Reply with exactly one word: READY",
                    }
                ],
                agent="verify",
                max_tokens=600,
            )
            took = time.perf_counter() - started
            text = response.text.strip()
            passed = bool(text)
            _line(
                passed,
                "plain completion returns text",
                f"{response.latency_ms}ms, {text[:40]!r}",
            )
            if not passed:
                failures += 1
        except (ProviderAuthError, ProviderUnavailable, ProviderError) as exc:
            _line(False, "plain completion returns text", str(exc))
            failures += 1

    # 4. Structured completion + Pydantic validation.
    if ok:
        try:
            result = manager.complete_structured(
                [
                    {
                        "role": "system",
                        "content": "Return only JSON matching the schema.",
                    },
                    {
                        "role": "user",
                        "content": (
                            "Set status to 'ok' and message to 'hello'."
                        ),
                    },
                ],
                _Probe,
                agent="verify",
                max_tokens=600,
            )
            passed = isinstance(result, _Probe) and result.status == "ok"
            _line(
                passed,
                "structured output validates (Pydantic)",
                f"message={getattr(result, 'message', '')!r}",
            )
            if not passed:
                failures += 1
        except StructuredOutputError as exc:
            _line(False, "structured output validates (Pydantic)", str(exc))
            failures += 1
        except (ProviderAuthError, ProviderUnavailable, ProviderError) as exc:
            _line(False, "structured output validates (Pydantic)", str(exc))
            failures += 1

    print("\n" + "-" * 60)
    if failures == 0:
        print("RESULT: PASS - active provider is working")
        return 0
    print(f"RESULT: FAIL - {failures} check(s) failed")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
