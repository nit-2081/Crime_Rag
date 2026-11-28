"""Deterministic evidence packets and grounding checks (Phase 6).

The analyzer never sees SQL. It sees the resolved question, a human-readable
plan summary and a bounded slice of the executed result. Grounding is checked
here rather than trusted to the model: every number in the answer must exist in
the packet, and quoted values that contain digits must be copied from it.

The truncation caveat is appended by Python, so a limited result is never
reported as complete even if the model forgets.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from app.planning.summary import describe_plan
from app.schemas.query_models import QueryPlan
from app.schemas.response_models import GroundingError
from app.schemas.sql_models import QueryResult, ResultSet

MAX_EVIDENCE_ROWS = 10
MAX_CELL_CHARS = 120

# A number token: not part of a word (so "qwen3" is ignored) and not an ordinal
# suffix ("1st" is ignored). Commas are accepted as thousands separators.
_NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?!\w)")
# Double quotes, backticks, or a single-quoted value with no whitespace. The
# last form avoids treating apostrophes in prose ("the accused's 3 cases") as
# quote delimiters.
_QUOTED = re.compile(
    r"""(?:"([^"]{1,120})"|`([^`]{1,120})`|'([^'\s]{1,120})')"""
)


# ---- evidence shaping -----------------------------------------------------


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    return None


def _clip_cell(value: Any, limit: int = MAX_CELL_CHARS) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[: limit - 1] + "\u2026"
    return value


def _is_empty(result_sets: list[ResultSet]) -> bool:
    if not result_sets:
        return True
    if all(result_set.row_count == 0 for result_set in result_sets):
        return True

    # A count or aggregate that returned zero is also an empty answer, even
    # though the result set itself has one row.
    for result_set in result_sets:
        if result_set.row_count != 1 or len(result_set.rows) != 1:
            return False
        values = list(result_set.rows[0].values())
        if len(values) != 1:
            return False
        value = _to_decimal(values[0])
        if value is None or value != 0:
            return False
    return True


def build_evidence(
    question: str,
    plan: QueryPlan,
    result: QueryResult,
    *,
    max_rows: int = MAX_EVIDENCE_ROWS,
    max_cell_chars: int = MAX_CELL_CHARS,
) -> dict[str, Any]:
    """Shape the executed result into a small, SQL-free packet for the analyzer."""
    result_sets: list[dict[str, Any]] = []
    for result_set in result.result_sets:
        rows = [
            {
                key: _clip_cell(value, max_cell_chars)
                for key, value in row.items()
            }
            for row in result_set.rows[:max_rows]
        ]
        result_sets.append(
            {
                "label": result_set.label,
                "columns": [column.name for column in result_set.columns],
                "row_count": result_set.row_count,
                "truncated": result_set.truncated,
                "rows_shown": len(rows),
                "rows": rows,
            }
        )

    return {
        "question": question.strip(),
        "intent": plan.intent,
        "plan_summary": describe_plan(plan),
        "diagnostics": list(result.diagnostics),
        "result_set_count": len(result_sets),
        "empty": _is_empty(result.result_sets),
        "result_sets": result_sets,
    }


# ---- grounding ------------------------------------------------------------


def _number_tokens(text: str) -> list[tuple[str, Decimal]]:
    tokens: list[tuple[str, Decimal]] = []
    for match in _NUMBER.finditer(text):
        raw = match.group(1)
        try:
            tokens.append((raw, Decimal(raw.replace(",", ""))))
        except InvalidOperation:
            continue
    return tokens


def _collect_numbers(node: Any, out: set[Decimal]) -> None:
    if isinstance(node, bool) or node is None:
        return
    if isinstance(node, (int, float, Decimal)):
        value = _to_decimal(node)
        if value is not None:
            out.add(value)
        return
    if isinstance(node, str):
        out.update(value for _raw, value in _number_tokens(node))
        return
    if isinstance(node, dict):
        for value in node.values():
            _collect_numbers(value, out)
        return
    if isinstance(node, (list, tuple)):
        for value in node:
            _collect_numbers(value, out)


def _scalar_value(evidence: dict[str, Any]) -> Decimal | None:
    """The single numeric value of a one-row, one-column result, if any."""
    result_sets = evidence.get("result_sets") or []
    if len(result_sets) != 1:
        return None
    result_set = result_sets[0]
    rows = result_set.get("rows") or []
    if result_set.get("row_count") != 1 or len(rows) != 1:
        return None
    values = list(rows[0].values())
    if len(values) != 1:
        return None
    return _to_decimal(values[0])


def find_grounding_violations(
    answer: str, evidence: dict[str, Any]
) -> list[str]:
    """Return every claim in ``answer`` that the evidence cannot support."""
    if not answer.strip():
        return ["the answer is empty"]

    violations: list[str] = []
    allowed: set[Decimal] = set()
    _collect_numbers(evidence, allowed)

    answer_tokens = _number_tokens(answer)
    reported: set[str] = set()
    for raw, value in answer_tokens:
        if value in allowed or raw in reported:
            continue
        reported.add(raw)
        violations.append(f"number {raw} does not appear in the evidence")

    # Quoted values are only checked when they carry a digit. Plain-language
    # quotes ("the female group") are not factual citations, but an invented FIR
    # number or date is.
    evidence_text = json.dumps(evidence, ensure_ascii=False).lower()
    seen_quotes: set[str] = set()
    for match in _QUOTED.finditer(answer):
        quoted = next(
            (group for group in match.groups() if group is not None), ""
        )
        text = " ".join(quoted.split())
        if not text or not any(char.isdigit() for char in text):
            continue
        key = text.lower()
        if key in seen_quotes:
            continue
        seen_quotes.add(key)
        if key not in evidence_text:
            violations.append(
                f"quoted value {text!r} does not appear in the evidence"
            )

    # A scalar count or aggregate must be stated, not merely hinted at. A zero
    # result is exempt because "no matching records" is a complete answer.
    scalar = _scalar_value(evidence)
    if (
        scalar is not None
        and scalar != 0
        and scalar not in {value for _raw, value in answer_tokens}
    ):
        violations.append(f"the answer must state the result value {scalar}")

    return violations


def validate_grounding(answer: str, evidence: dict[str, Any]) -> None:
    violations = find_grounding_violations(answer, evidence)
    if violations:
        raise GroundingError(violations)


# ---- truncation caveat ----------------------------------------------------


def append_truncation_caveat(
    answer: str, result_sets: list[ResultSet]
) -> str:
    """Append one deterministic note when any result set was limited."""
    truncated = [result_set for result_set in result_sets if result_set.truncated]
    if not truncated:
        return answer

    caps = sorted({result_set.row_count for result_set in truncated})
    if len(caps) == 1:
        note = (
            f"Note: results were limited to the first {caps[0]:,} rows; "
            "more matching records may exist."
        )
    else:
        detail = ", ".join(
            f"{result_set.label}: {result_set.row_count:,}"
            for result_set in truncated
        )
        note = (
            f"Note: results were limited ({detail}); "
            "more matching records may exist."
        )
    return answer.rstrip() + "\n\n" + note
