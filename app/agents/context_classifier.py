"""Understanding agent (Phase 4).

Resolves the current message against conversation history and interprets it
semantically. One LLM call, validated for shape only - the semantic content is
graded by ``scripts/verify_planning.py``, and binding to real columns happens in
the planner.
"""

from __future__ import annotations

import re

from app.llm.provider_manager import get_manager
from app.prompts.context_prompt import build_messages
from app.schemas.query_models import (
    RouterAggregation,
    RouterFilter,
    UnderstandOutput,
    UnderstandingError,
)

DEFAULT_MAX_TOKENS = 800


def _normalize_grouped_count(
    result: UnderstandOutput, question: str = ""
) -> UnderstandOutput:
    """Grouped counts are aggregates, even if the model labels them count."""
    updates = {}
    question_text = f"{question} {result.resolved_query}".lower()
    asks_gender_breakdown = (
        re.search(r"\b(male|man|men)\b", question_text)
        and re.search(r"\b(female|woman|women)\b", question_text)
        and (
            result.intent in {"count", "aggregate", "compare"}
            or (
                result.aggregation is not None
                and result.aggregation.function == "count"
            )
        )
    )
    if asks_gender_breakdown:
        # "Male and female" is a requested breakdown, not a range like
        # Gender BETWEEN 'male' AND 'female'. Leave gender unfiltered so missing
        # or other gender labels remain visible as their own group.
        updates["filters"] = [
            item
            for item in result.filters
            if "gender" not in item.concept.strip().lower()
        ]
        updates["group_by"] = list(
            dict.fromkeys([*result.group_by, "gender"])
        )
        updates["intent"] = "aggregate"
        if result.aggregation is None:
            updates["aggregation"] = RouterAggregation(
                function="count", concept="accused" if "accused" in question_text else None
            )
        if "accused" in question_text:
            updates["person_role"] = "accused"
            updates["entities"] = list(
                dict.fromkeys([*result.entities, "accused"])
            )
            updates["result_granularity"] = "unique_person"

    else:
        # Small models sometimes omit an explicit gender filter even though the
        # wording names one gender. Recover only the unambiguous single value.
        mentioned_gender = (
            "Female"
            if re.search(r"\b(female|woman|women)\b", question_text)
            else "Male"
            if re.search(r"\b(male|man|men)\b", question_text)
            else None
        )
        if mentioned_gender and not any(
            "gender" in item.concept.strip().lower() for item in result.filters
        ):
            updates["filters"] = [
                *result.filters,
                RouterFilter(
                    concept="gender",
                    operator="equals",
                    value=mentioned_gender,
                ),
            ]

    if (
        re.search(r"\baccused\b", question_text)
        and not re.search(r"\b(victim|complainant|witness)\b", question_text)
        and result.person_role in (None, "unspecified")
    ):
        updates["person_role"] = "accused"
        updates["entities"] = list(dict.fromkeys([*result.entities, "accused"]))

    if result.intent == "count" and result.group_by:
        updates["intent"] = "aggregate"
    if result.group_by and re.search(r"\b(per|by|each|most often)\b", question.lower()):
        group_terms = {concept.strip().lower() for concept in result.group_by}
        filters = [
            item for item in result.filters
            if not (
                item.concept.strip().lower() in group_terms
                and not item.value
                and not item.values
            )
        ]
        if len(filters) != len(result.filters):
            updates["filters"] = filters
    if result.result_granularity is None:
        terms = " ".join(
            [*result.entities, result.aggregation.concept if result.aggregation else "", result.resolved_query]
        ).lower()
        if any(
            phrase in terms
            for phrase in ("person-fir", "person fir", "person-to-fir", "person to fir")
        ):
            updates["result_granularity"] = "person_fir"
        elif any(term in terms for term in ("person", "people", "accused", "victim", "complainant")):
            updates["result_granularity"] = "unique_person"
        elif any(term in terms for term in ("fir", "case")):
            updates["result_granularity"] = "fir"
    return result.model_copy(update=updates) if updates else result


def _drop_unrestated_followup_dimensions(
    result: UnderstandOutput, question: str
) -> UnderstandOutput:
    """Drop inherited filters/grouping not explicitly repeated this turn."""
    if result.query_type not in {"follow_up", "clarification_answer"}:
        return result
    text = question.casefold()

    def contains(value: str | None) -> bool:
        if not value:
            return False
        value = value.casefold().strip()
        if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text):
            return True
        # Common user phrasing for gender values.
        aliases = {"female": ("women", "woman"), "male": ("men", "man")}
        return any(
            re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text)
            for alias in aliases.get(value, ())
        )

    filters = []
    for item in result.filters:
        if item.operator in {"in", "not_in"} and item.values:
            stated = [value for value in item.values if contains(value)]
            if stated:
                filters.append(item.model_copy(update={"values": stated}))
                continue
            continue

        values = [value for value in (item.value, item.value_to) if value]
        if values and all(contains(value) for value in values):
            filters.append(item)
            continue
        # Date ranges are stored as ISO dates; a repeated year restates that range.
        years = {
            match.group(0)
            for value in values
            for match in [re.search(r"\b(?:19|20)\d{2}\b", value)]
            if match
        }
        if years and any(re.search(rf"\b{year}\b", text) for year in years):
            filters.append(item)

    aliases = {
        "police station": ("station", "ps"),
        "gender": ("male", "female", "men", "women"),
    }
    groups = [
        concept for concept in result.group_by
        if contains(concept) or any(contains(alias) for alias in aliases.get(concept.casefold(), ()))
    ]
    updates = {}
    if filters != result.filters:
        updates["filters"] = filters
    if groups != result.group_by:
        updates["group_by"] = groups
    return result.model_copy(update=updates) if updates else result


def _clarify_unresolved_scope(
    result: UnderstandOutput, question: str
) -> UnderstandOutput:
    """Ask rather than silently choose a materially different geography/role."""
    if result.needs_clarification or result.query_type == "out_of_scope":
        return result
    text = question.lower()
    location_concepts = ("district", "state", "police station", "location")
    location_filter = any(
        any(term in item.concept.lower() for term in location_concepts)
        for item in result.filters
    ) or any(
        any(term in concept.lower() for term in location_concepts)
        for concept in result.group_by
    )
    role_unspecified = result.person_role in (None, "unspecified")
    asks_involved_people = bool(
        re.search(r"\b(people|persons|individuals)\b.{0,45}\binvolved\b", text)
        or re.search(r"\binvolved\b.{0,45}\b(people|persons|individuals)\b", text)
    )

    if location_filter and result.location_type in (None, "unspecified"):
        if any(term in text for term in ("registered", "registration", "filed", "fir")):
            result = result.model_copy(update={"location_type": "fir_registration_location"})
        elif any(term in text for term in ("reside", "residing", "resident", "live in", "living in")):
            result = result.model_copy(update={"location_type": "present_residence"})
        elif "permanent address" in text or "permanently reside" in text:
            result = result.model_copy(update={"location_type": "permanent_residence"})
        elif any(term in text for term in ("occurred", "happened", "took place")):
            result = result.model_copy(update={"location_type": "crime_occurrence_location"})

    questions = []
    has_date_filter = any(
        "date" in item.concept.lower() or "year" in item.concept.lower()
        for item in result.filters
    ) or bool(re.search(r"\b(?:19|20)\d{2}\b", text))
    if result.date_type in (None, "unspecified") and has_date_filter:
        if any(term in text for term in ("fir", "registered", "registration", "filed")):
            result = result.model_copy(update={"date_type": "fir_registration_date"})
        elif any(term in text for term in ("arrest", "detained")):
            result = result.model_copy(update={"date_type": "arrest_date"})
        elif any(term in text for term in ("occurred", "happened", "took place")):
            result = result.model_copy(update={"date_type": "crime_occurrence_date"})
        else:
            questions.append(
                "Should that year/date mean FIR registration, arrest, or when "
                "the crime occurred?"
            )
    if result.date_type == "crime_occurrence_date" and has_date_filter:
        questions.append(
            "This schema has no verified PCI crime-occurrence date; should I use "
            "the FIR registration date instead?"
        )
    if location_filter and result.location_type == "crime_occurrence_location":
        questions.append(
            "This database has FIR registration geography but no verified "
            "crime-occurrence district; should I use the FIR registration area?"
        )
    elif location_filter and result.location_type in (None, "unspecified"):
        questions.append(
            "Do you mean the FIR registration area, where the crime occurred, "
            "or the person's residence?"
        )
    if role_unspecified and asks_involved_people:
        questions.append(
            "Do you mean accused persons? The available person master describes "
            "accused/criminal records, not every victim or complainant role."
        )
    elif result.person_role in {"victim", "complainant", "witness"}:
        questions.append(
            "The available person master is for accused/criminal records; should "
            "I count accused persons instead?"
        )
    if questions:
        return result.model_copy(
            update={
                "needs_clarification": True,
                "clarification_question": " ".join(questions),
            }
        )
    return result


def understand(
    question: str,
    history: list[dict[str, str]],
    pending_clarification: str | None,
    domain_terms: dict[str, str],
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> UnderstandOutput:
    messages = build_messages(
        question, history, pending_clarification, domain_terms
    )
    result = get_manager().complete_structured(
        messages,
        UnderstandOutput,
        agent="understand",
        temperature=0.0,
        max_tokens=max_tokens,
    )
    result = _drop_unrestated_followup_dimensions(result, question)
    result = _normalize_grouped_count(result, question)
    result = _clarify_unresolved_scope(result, question)

    if result.query_type != "out_of_scope" and not result.resolved_query.strip():
        raise UnderstandingError(
            "understanding step returned an empty resolved question"
        )
    if result.needs_clarification and not (result.clarification_question or "").strip():
        raise UnderstandingError(
            "understanding step asked for clarification without a question"
        )
    return result
