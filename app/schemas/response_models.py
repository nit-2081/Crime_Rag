"""Response contracts (Phase 6).

``ResponseDraft`` is the analyzer's structured output. ``TurnResult`` is the
internal end-to-end result of one answered turn; Phase 7 maps it onto the API.
Failures raise; there is no fallback answer.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.query_models import QueryPlan
from app.schemas.sql_models import QueryResult


class AnalysisError(RuntimeError):
    """The analyzer could not produce a grounded answer."""


class GroundingError(AnalysisError):
    """The answer contains facts that are not present in the result evidence."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("answer is not grounded: " + "; ".join(violations))


class ResponseDraft(BaseModel):
    answer: str = Field(
        min_length=1,
        description="Natural-language answer grounded only in the evidence.",
    )


class TurnResult(BaseModel):
    conversation_id: str
    query_type: str
    status: Literal["ok", "clarification", "out_of_scope"]
    answer: str
    plan: QueryPlan | None = None
    result: QueryResult | None = None
