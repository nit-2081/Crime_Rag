"""Prompt for conversational (non-database) replies.

Used when the understanding step classifies a message as ``out_of_scope`` -
greetings, thanks, small talk or anything that is not a database question.
Instead of a fixed canned sentence, the assistant answers naturally and, when it
fits, gently points the user back toward what the database can do.

The reply is plain text, short, and must never invent database facts, numbers or
results: those only ever come from the SQL pipeline on a real question.
"""

from __future__ import annotations

from app.llm.base import Message

MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 600

SYSTEM_PROMPT = """You are a friendly assistant for a crime-records database.

The user's latest message is small talk or off-topic: a greeting, thanks, a \
question about you, or chit-chat. It is not a database question.

Write ONLY your reply. Do not explain your thinking, do not restate these \
rules, do not plan out loud. Output the final message and nothing else.

Your reply must:
- respond naturally and warmly to what they said (greet back, thank them, etc.);
- be one or two short sentences;
- when it fits, lightly remind them you answer questions about the crime \
records database (people, cases, FIRs, police stations, crime types) and invite \
a question - but do not force this into a plain "hello";
- vary its wording naturally so repeated greetings differ;
- never invent database facts, counts, names or results - you have run no query;
- be plain text only, with no markdown, lists or code.
"""


def _trim_history(history: list[dict[str, str]]) -> list[Message]:
    recent = history[-MAX_HISTORY_MESSAGES:]
    messages: list[Message] = []
    for entry in recent:
        role = entry.get("role", "")
        content = (entry.get("content") or "")[:MAX_HISTORY_CHARS]
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    return messages


def build_messages(
    question: str,
    history: list[dict[str, str]],
) -> list[Message]:
    messages: list[Message] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(_trim_history(history))
    messages.append({"role": "user", "content": question})
    return messages
