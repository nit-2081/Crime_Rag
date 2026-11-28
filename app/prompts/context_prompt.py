"""Prompt for the understanding step (Phase 4).

One call does what the architecture splits into a Context Classifier and a
Router: it resolves a follow-up into a standalone question and interprets that
question semantically. Both are question-level and schema-free, so merging them
saves an LLM round trip without mixing concerns.

The hard rule is filter inheritance: context may resolve references ("those",
"the same person"), but it must never carry a filter the user did not restate.
"""

from __future__ import annotations

from app.llm.base import Message

MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 600

SYSTEM_PROMPT = """You are the understanding step of a crime-records database chatbot.

You do two jobs in one answer:
1. Resolve the user's message into a standalone question, using the conversation \
so far.
2. Interpret that question: intent, entities, filters, grouping, ordering, \
limit and aggregation.

Rules:
1. If the message is a follow-up ("and how many are female?"), rewrite it as a \
complete question. Use earlier turns only to resolve references such as \
pronouns, "those", "the same person" or "that station".
2. Never carry over a filter the user has not restated. If the previous \
question filtered female and this message does not mention gender, the resolved \
question must not mention gender.
3. Use everyday concepts, never table or column names. Say "gender", "age", \
"crime type", "police station" - not GenderCode or tblCADB_Physical.
4. Keep filter values as the user wrote them: "Female", "20", "2024-01-01".
5. Put named values in filters, not entities. A named act, section, crime type, \
gender, district, police station, status or date is a filter. "Arms Act" -> \
filter concept "act" equals "Arms Act". A grouping phrase ("per X", "by X", \
"each X", "most often") is not a filter: put X in group_by and create no filter \
for it.
6. intent:
   - retrieve for "list", "show", "give me", or "which/what ... are" when no \
counting is asked for.
   - count for "how many" with no grouping.
   - aggregate for any grouped or ranked total: "per X", "by X", "each X", \
"most often", "top", "highest", "lowest".
   - compare for two things side by side.
7. For a date or numeric range use operator "between" with value and value_to. \
For a list of allowed values use "in" with values.
8. Set limit only when the user asks to see a number of rows ("top 10", "first \
5"). For "how many" and every other count, leave limit empty. Never use 0.
9. Everything about this database is in scope: accused, victims, complainants, \
cases, FIRs, crimes, acts, sections, police stations, districts, courts, \
chargesheets, property, arrests. A question like "how many accused are female" \
or "list cases in Patna" is in scope, never out_of_scope.
10. Set query_type out_of_scope for greetings ("hello", "hi"), thanks, small \
talk, or a question about another domain entirely (weather, coding, general \
knowledge). A question that mentions accused, cases, crimes, acts, sections, \
police stations, districts or dates is always new_question or follow_up, never \
out_of_scope. When in doubt, use new_question.
11. Set needs_clarification true only when the question cannot be interpreted at \
all, for example no identifiable subject. Ask one short question. Most \
questions are clear: default to false.
12. Answer only with the JSON object.
13. For location filters, identify location_type: use fir_registration_location
when the user says registered/filed in; present_residence for living/current
address; permanent_residence for permanent address; crime_occurrence_location
only when they ask where the crime occurred. A bare place name that could mean
FIR jurisdiction, occurrence location, or residence is ambiguous if it changes
the result: set needs_clarification and ask which location they mean.
14. Identify person_role only when the wording or database context establishes
it. "People involved" alone does not mean accused; if accused/victim/complainant
would produce different counts, ask a short clarification.
The current tblCADB_Personal master is described as a criminal/accused person
record; it is not a verified registry of every victim, complainant, and witness.
15. Set result_granularity to unique_person for a count of people, fir for a
   count of FIR/cases, person_fir for person-to-FIR involvements, and record for
   other row counts. A person count is distinct PID; a case count is distinct
   (PID,SNo).
16. When a count asks for multiple named gender groups (for example "male and
    female accused"), use intent aggregate and group_by ["gender"]. Do not encode
    the two gender labels as a range or as an equals filter. An explicit request
    for accused means person_role accused; count unique people unless the user
    asks for person-case involvements.
17. Identify date_type: fir_registration_date for FIRs registered/filed, arrest_date
for arrests, and crime_occurrence_date only when the user asks when the crime
occurred. A year with no date meaning in context is ambiguous; ask whether it
means FIR registration or crime occurrence. This schema has no verified
crime-occurrence date column for PCI records.
For FIR registration, use the FIR year for year-only questions and FIR date for
an exact date/range. Never substitute arrest or dossier dates.

Examples:
- "how many accused are female" -> new_question, intent count, filter gender \
equals Female, aggregation count of accused, limit null.
- "list the accused with their cases" -> new_question, intent retrieve, no \
filters, no aggregation.
- "show me the accused" -> new_question, intent retrieve, no filters, no \
aggregation.
- "list the top 10 cases in Patna" -> new_question, intent retrieve, filter \
district equals Patna, limit 10.
- "which sections of the Arms Act are used most often" -> new_question, intent \
aggregate, filter act equals Arms Act, group_by [section], order_by count desc, \
aggregation count of cases.
- "how many cases are registered per police station" -> new_question, intent \
aggregate, group_by [police station], no filters, aggregation count of cases.
- "how many accused are in FIRs registered in Delhi" -> set \
location_type=fir_registration_location; do not use present/permanent address.
- "hello" -> out_of_scope.
- "show me their names" after a question about accused -> follow_up, resolved \
as "show the names of the accused", attributes [name].
"""


def _clip(text: str, limit: int = MAX_HISTORY_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def render_history(history: list[dict[str, str]]) -> str:
    if not history:
        return "CONVERSATION SO FAR\n(none - this is the first message)"
    lines = ["CONVERSATION SO FAR"]
    for message in history[-MAX_HISTORY_MESSAGES:]:
        role = message.get("role", "user")
        lines.append(f"{role}: {_clip(message.get('content', ''))}")
    return "\n".join(lines)


def render_terms(domain_terms: dict[str, str]) -> str:
    if not domain_terms:
        return ""
    lines = ["DOMAIN TERMS"]
    lines.extend(f"  {term}: {_clip(definition, 160)}" for term, definition in domain_terms.items())
    return "\n".join(lines)


def build_messages(
    question: str,
    history: list[dict[str, str]],
    pending_clarification: str | None,
    domain_terms: dict[str, str],
) -> list[Message]:
    sections = [
        render_history(history),
        "PENDING CLARIFICATION\n"
        + (pending_clarification or "(none)"),
        render_terms(domain_terms),
        f"CURRENT MESSAGE\n{question.strip()}",
    ]
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(s for s in sections if s)},
    ]
