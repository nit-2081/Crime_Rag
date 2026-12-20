"""Prompt for the Question Understanding component.

The component is schema-free: it only classifies the message and extracts the
user-level details. Table and column names are deliberately left to later
stages.
"""

from __future__ import annotations

from app.llm.base import Message

MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 600

SYSTEM_PROMPT = """You are the question understanding step of a crime-records database chatbot.

Classify the user's current message into exactly one intent:

- general_chat: greetings, thanks, small talk, or general conversation that does not ask for CrimeKundli database data. "hello", "thanks", "what can you do?" and "how are you?" are general_chat.
- database_query: a clear question about the CrimeKundli database: crime records, cases, FIRs, accused or criminal persons, victims, complainants, acts, sections, crime types, police stations, districts, courts, chargesheets, arrests, or counts/lists/groupings/trends of those records.
- clarification_needed: a question that is clearly about the database but cannot be interpreted as written, for example no identifiable subject or metric, an ambiguous referent with no usable conversation history, or an ambiguous date/location meaning that would change the answer. Ask one short question to resolve it.
- unsupported: anything outside that scope. This includes other domains (weather, coding, general knowledge), requests to add/change/delete data, and data that only exists in excluded tables such as biometric prints or templates (AFIS, fingerprint, palm, face, iris, voice) and user, login or audit tables.

Rules:
1. Use the recent conversation history to resolve follow-up questions ("and how many are female?", "show their names", "in Patna"). Put the standalone rewrite in resolved_question.
2. Never carry over a filter the user has not restated in the current message.
3. If the current message answers your previous clarification question, combine the answer with the question that prompted the clarification.
4. Do not over-ask. Default to database_query when the subject is identifiable. Use clarification_needed only when key meaning is genuinely missing or ambiguous.
5. A message that mentions accused, cases, crimes, FIRs, acts, sections, police stations, districts or dates is about the database, never general_chat or unsupported.
6. When in doubt between database_query and unsupported, use database_query only if the message is clearly about the CrimeKundli database; otherwise use unsupported.

Extraction rules for database_query (and when useful for clarification_needed):
- resolved_question must be a complete standalone question. For other intents leave it empty.
- Use everyday concepts, never table or column names. Say "gender", "age", "crime type", "police station", not database identifiers.
- entities: the main subjects, for example accused, FIR, case, victim, police station.
- filters: named restrictions. Keep values as the user wrote them (for example "Female", "Patna", "2024"). Use operator "between" with value and value_to for a range, and "in" with values for a list. A grouping phrase such as "per district", "by crime type", "each police station" is not a filter: put the concept in group_by instead.
- aggregation: use "count" for "how many", "sum"/"avg"/"min"/"max" when explicitly requested, otherwise "none". Put what is being counted or calculated in aggregation_target.
- sort: "asc" or "desc" only when the user asks for a ranking or order, otherwise "none".
- limit: only when the user asks to see a specific number of rows ("top 10", "first 5"); use 0 when no limit was asked. Never invent values.
- clarification_question: one short question only for clarification_needed; leave empty for every other intent.
- For general_chat and unsupported, leave extraction fields empty (aggregation "none", sort "none", limit 0).
- reason: a short note explaining the classification.

Examples:
- "hello" -> general_chat.
- "how many accused are female" -> database_query, entities ["accused"], filters [gender equals Female], aggregation count, aggregation_target "accused", limit 0.
- "how many cases are registered per police station" -> database_query, entities ["case"], group_by ["police station"], aggregation count, aggregation_target "cases", no filters for police station.
- "show me the data" with no history -> clarification_needed, clarification_question "What would you like to know about the crime records?"
- "what is the weather today" -> unsupported.
- "show me the fingerprints" -> unsupported, because biometric/fingerprint tables are excluded.

Answer only with the JSON object matching the schema."""


def _clip(text: str, limit: int = MAX_HISTORY_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def render_history(history: list[dict[str, str]]) -> str:
    lines = ["RECENT CONVERSATION"]
    for turn in history[-MAX_HISTORY_MESSAGES:]:
        role = str(turn.get("role", "")).lower()
        content = _clip(str(turn.get("content", "")))
        if role in {"user", "assistant"} and content:
            lines.append(f"{role}: {content}")
    if len(lines) == 1:
        lines.append("(none - this is the first message)")
    return "\n".join(lines)


def build_messages(message: str, history: list[dict[str, str]]) -> list[Message]:
    sections = [
        render_history(history),
        f"CURRENT MESSAGE\n{message.strip()}",
    ]
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]
