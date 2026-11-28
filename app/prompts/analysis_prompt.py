"""Prompt for the result analyzer (Phase 6).

The analyzer sees the resolved question, a plan summary and a bounded slice of
the executed result. It never sees SQL. Numbers are checked deterministically
after generation, so the prompt tells the model to copy them exactly.
"""

from __future__ import annotations

import json
from typing import Any

from app.llm.base import Message
from app.schemas.response_models import ResponseDraft

SYSTEM_PROMPT = """You are the result analyst of a crime-records database chatbot.

You receive the user's question and an EVIDENCE packet built from the executed \
query. Write a short, natural answer for the user.

Rules:
1. Use only facts in EVIDENCE. Never invent a record, name, date, count or value.
2. Copy every number exactly as it appears in EVIDENCE. Do not add, subtract, \
estimate, round or convert numbers.
3. If a result set has rows, describe what they show. If a result set has \
row_count 0, say that no matching records were found for it.
4. row_count and rows_shown describe the rows returned, not how many records \
exist in the database. Never treat them as a count of entities.
4a. If a grouped dimension has a null value, describe it as unrecorded/unknown; \
do not omit that group.
5. When empty is true, report that the requested query returned no rows. If \
EVIDENCE includes diagnostics, describe them as checks or possible causes, not as \
proof that matching rows exist; the original query was not relaxed.
6. When there are two result sets, describe each one briefly.
7. Do not write SQL. Do not mention table names, column names, the plan, or the \
word EVIDENCE.
8. Do not mention row limits or truncation. The system adds that note itself.
9. Keep the answer to one to three sentences unless the question asks for a list. \
For a list, name a few examples instead of every row.
10. Return only the JSON object with an "answer" field.
"""


def render_evidence(evidence: dict[str, Any]) -> str:
    return json.dumps(evidence, ensure_ascii=False, indent=2)


def build_messages(question: str, evidence: dict[str, Any]) -> list[Message]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"QUESTION\n{question.strip()}\n\n"
                f"EVIDENCE\n{render_evidence(evidence)}"
            ),
        },
    ]


def build_repair_messages(
    messages: list[Message],
    draft: ResponseDraft,
    violations: list[str],
) -> list[Message]:
    return list(messages) + [
        {"role": "assistant", "content": draft.model_dump_json()},
        {
            "role": "user",
            "content": (
                "That answer is not grounded in EVIDENCE: "
                + "; ".join(violations)
                + ". Rewrite it using only facts and numbers from EVIDENCE. "
                "Return the JSON object with the corrected answer."
            ),
        },
    ]
