"""Verify Phase 6 result analysis, grounding and conversation persistence.

Deterministic checks cover evidence shaping, grounding rejection, the single
repair, and the truncation caveat without an LLM. End-to-end checks run real
turns through ``answer_turn`` (plan -> execute -> analyze -> persist) against the
database and assert on the answer, the result and the stored conversation.

There is no fallback: a provider or grounding failure is reported as a failure.

Usage:
    python scripts/verify_response.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.agents import result_analyzer  # noqa: E402
from app.agents.result_analyzer import analyze  # noqa: E402
from app.analysis.evidence import (  # noqa: E402
    append_truncation_caveat,
    build_evidence,
    find_grounding_violations,
    validate_grounding,
)
from app.analysis.pipeline import answer_turn  # noqa: E402
from app.database.connection import get_engine  # noqa: E402
from app.memory.conversation_memory import SqliteConversationStore  # noqa: E402
from app.planning import pipeline as planning_pipeline  # noqa: E402
from app.planning.pipeline import OUT_OF_SCOPE_MESSAGE  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    JoinPair,
    PlanColumn,
    PlanFilter,
    PlanJoin,
    QueryPlan,
    UnderstandOutput,
)
from app.schemas.response_models import (  # noqa: E402
    AnalysisError,
    GroundingError,
    ResponseDraft,
)
from app.schemas.sql_models import (  # noqa: E402
    QueryResult,
    ResultColumn,
    ResultSet,
)
from app.sql.pipeline import execute_plan  # noqa: E402


# ---- helpers --------------------------------------------------------------


def _store() -> SqliteConversationStore:
    path = Path(tempfile.gettempdir()) / f"verify_response_{uuid.uuid4().hex}.db"
    return SqliteConversationStore(path)


def _direct(query: str, **params) -> list[dict]:
    with get_engine().connect() as connection:
        return [
            dict(row)
            for row in connection.execute(text(query), params).mappings().all()
        ]


def _single_value(query: str, **params):
    rows = _direct(query, **params)
    return next(iter(rows[0].values())) if rows else None


def _plan(**kwargs) -> QueryPlan:
    base = {
        "original_question": "verify",
        "resolved_query": "verify",
        "intent": "retrieve",
    }
    base.update(kwargs)
    return QueryPlan(**base)


def _result_set(
    rows: list[dict],
    *,
    label: str = "result",
    truncated: bool = False,
    columns: list[str] | None = None,
    row_count: int | None = None,
) -> ResultSet:
    names = columns or (list(rows[0].keys()) if rows else ["value"])
    return ResultSet(
        label=label,
        columns=[ResultColumn(name=name) for name in names],
        rows=rows,
        row_count=len(rows) if row_count is None else row_count,
        truncated=truncated,
    )


def _result(*result_sets: ResultSet) -> QueryResult:
    return QueryResult(result_sets=list(result_sets))


def _count_evidence(value: int) -> dict:
    plan = _plan(intent="count", tables=["tblCADB_Personal"])
    result = _result(_result_set([{"count": value}], columns=["count"]))
    return build_evidence("how many accused are female", plan, result)


class _StubManager:
    """Returns scripted answers so repair behaviour is deterministic."""

    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.calls = 0

    def complete_structured(self, messages, model, **kwargs):
        if self.calls >= len(self.answers):
            raise AssertionError("analyzer made more calls than scripted")
        answer = self.answers[self.calls]
        self.calls += 1
        return ResponseDraft(answer=answer)


# ---- deterministic checks -------------------------------------------------


def check_evidence_shaping() -> None:
    rows = [{"PID": index, "Name": "x" * 300} for index in range(25)]
    result = _result(
        _result_set(rows, truncated=True, columns=["PID", "Name"])
    )
    plan = _plan(tables=["tblCADB_Personal"])
    evidence = build_evidence("list the accused", plan, result)

    result_set = evidence["result_sets"][0]
    assert result_set["row_count"] == 25, "row_count was not preserved"
    assert result_set["truncated"] is True, "truncation was not preserved"
    assert result_set["rows_shown"] == 10, "evidence did not cap at ten rows"
    assert len(result_set["rows"]) == 10, "too many rows in the evidence packet"
    assert len(result_set["rows"][0]["Name"]) <= 120, "cell was not clipped"
    assert result_set["rows"][0]["Name"].endswith("\u2026")

    serialized = json.dumps(evidence).lower()
    assert "statements" not in serialized, "SQL statements leaked into evidence"
    assert "params" not in serialized, "SQL parameters leaked into evidence"
    assert evidence["result_set_count"] == 1
    assert evidence["empty"] is False


def check_grounding_rejects_invented_number() -> None:
    evidence = _count_evidence(816)

    assert find_grounding_violations(
        "There are 816 female accused.", evidence
    ) == [], "a grounded number was rejected"

    violations = find_grounding_violations(
        "There are 861 female accused.", evidence
    )
    assert violations, "an invented number was accepted"
    assert any("861" in item for item in violations)

    quoted = find_grounding_violations(
        "The case 'FIR/999/2024' is listed.", evidence
    )
    assert any("quoted" in item for item in quoted), (
        f"an invented quoted value was accepted: {quoted}"
    )

    apostrophe = find_grounding_violations(
        "The accused's 816 cases aren't listed.", evidence
    )
    assert apostrophe == [], (
        f"an apostrophe in prose was treated as a quote: {apostrophe}"
    )

    missing = find_grounding_violations("Some accused are female.", evidence)
    assert any("must state the result value 816" in item for item in missing), (
        "a scalar count was not required in the answer"
    )

    try:
        validate_grounding("There are 861 female accused.", evidence)
    except GroundingError:
        pass
    else:
        raise AssertionError("validate_grounding accepted an invented number")


def check_grounding_repair_once() -> None:
    plan = _plan(intent="count", tables=["tblCADB_Personal"])
    result = _result(_result_set([{"count": 816}], columns=["count"]))
    stub = _StubManager(
        [
            "There are 861 female accused.",
            "There are 816 female accused.",
        ]
    )
    with patch.object(result_analyzer, "get_manager", return_value=stub):
        answer = analyze("how many accused are female", plan, result)

    assert stub.calls == 2, f"expected one repair (2 calls), got {stub.calls}"
    assert "816" in answer, f"repaired answer lost the count: {answer}"


def check_grounding_repair_raises() -> None:
    plan = _plan(intent="count", tables=["tblCADB_Personal"])
    result = _result(_result_set([{"count": 816}], columns=["count"]))
    stub = _StubManager(
        [
            "There are 861 female accused.",
            "There are 862 female accused.",
        ]
    )
    with patch.object(result_analyzer, "get_manager", return_value=stub):
        try:
            analyze("how many accused are female", plan, result)
        except AnalysisError:
            pass
        else:
            raise AssertionError("a second grounding failure did not raise")

    assert stub.calls == 2, f"repair ran {stub.calls} times, expected 2"


def check_truncation_caveat() -> None:
    truncated = _result_set(
        [{"n": 1}], columns=["n"], truncated=True, row_count=200
    )
    answer = append_truncation_caveat("Here are the rows.", [truncated])
    assert answer.startswith("Here are the rows.")
    assert answer.count("Note:") == 1, "caveat was not appended exactly once"
    assert "first 200 rows" in answer, f"caveat is missing the cap: {answer}"

    complete = _result_set([{"n": 1}], columns=["n"], row_count=1)
    assert append_truncation_caveat("Here.", [complete]) == "Here."


# ---- end-to-end checks ----------------------------------------------------


def check_count_and_persistence() -> None:
    store = _store()
    turn = answer_turn("how many accused are female", store=store)

    assert turn.status == "ok", f"count turn status is {turn.status}"
    assert turn.plan is not None, "count turn produced no plan"
    assert turn.plan.intent == "count", f"intent is {turn.plan.intent}"
    assert turn.result is not None, "count turn produced no result"

    rows = turn.result.result_sets[0].rows
    assert len(rows) == 1, f"count returned {len(rows)} rows"
    expected = _single_value(
        "SELECT COUNT(*) AS n FROM dbo.tblCADB_Personal p "
        "JOIN dbo.tblCADB_Physical ph ON p.PID = ph.PID "
        "JOIN dbo.Gender g ON ph.GenderCode = g.GenderCode "
        "WHERE g.GenderName = 'Female'"
    )
    assert rows[0]["count"] == expected, (
        f"count {rows[0]['count']} != direct query {expected}"
    )
    assert str(expected) in turn.answer, (
        f"answer does not state the count {expected}: {turn.answer}"
    )
    assert "Note:" not in turn.answer, "a complete count was marked truncated"

    messages = store.recent_messages(turn.conversation_id, 10)
    assert [message["role"] for message in messages] == ["user", "assistant"], (
        f"unexpected stored messages: {messages}"
    )
    assert messages[1]["content"] == turn.answer, (
        "the stored assistant message is not the final answer"
    )
    assert not any(
        message["content"].startswith("Planned ") for message in messages
    ), "the intermediate plan summary was persisted"

    payload = store.last_plan(turn.conversation_id)
    assert payload is not None, "no payload was persisted"
    assert "plan" in payload and "result" in payload, (
        f"payload is missing plan/result: {list(payload)}"
    )
    assert payload["plan"]["intent"] == "count"


def check_grouped_truncated() -> None:
    turn = answer_turn(
        "how many cases are registered per police station", store=_store()
    )
    assert turn.plan is not None, "grouped turn produced no plan"
    assert turn.plan.intent == "aggregate", f"intent is {turn.plan.intent}"
    result_set = turn.result.result_sets[0]
    assert result_set.row_count == 200, (
        f"expected the 200-row cap, got {result_set.row_count}"
    )
    assert result_set.truncated is True, "a full page was not flagged truncated"
    assert "limited to the first 200 rows" in turn.answer, (
        f"truncation caveat missing: {turn.answer}"
    )
    assert turn.answer.count("Note:") == 1


def check_list_truncated() -> None:
    turn = answer_turn("show me the accused", store=_store())
    assert turn.plan is not None, "list turn produced no plan"
    assert turn.plan.intent == "retrieve", f"intent is {turn.plan.intent}"
    result_set = turn.result.result_sets[0]
    assert result_set.row_count == 200, (
        f"expected the 200-row cap, got {result_set.row_count}"
    )
    assert result_set.truncated is True, "a full page was not flagged truncated"
    assert "limited to the first 200 rows" in turn.answer, (
        f"truncation caveat missing: {turn.answer}"
    )


def check_empty_result() -> None:
    plan = _plan(
        tables=["tblCADB_Personal"],
        columns=[
            PlanColumn(table="tblCADB_Personal", column="PID"),
            PlanColumn(table="tblCADB_Personal", column="FullName"),
        ],
        filters=[
            PlanFilter(
                table="tblCADB_Personal",
                column="FullName",
                operator="equals",
                value="__no_such_person__",
            )
        ],
    )
    result = execute_plan(plan)
    assert result.result_sets[0].row_count == 0, "expected an empty result"

    answer = analyze(
        "list the accused named __no_such_person__", plan, result
    )
    lowered = answer.lower()
    assert any(
        phrase in lowered
        for phrase in (
            "no matching",
            "no record",
            "none",
            "could not find",
            "couldn't find",
            "not find",
        )
    ), f"empty result was not explained: {answer}"
    assert "Note:" not in answer, "an empty result was marked truncated"


def _both_plan() -> QueryPlan:
    return _plan(
        tables=["tblCADB_Personal", "tblCADB_PCI"],
        columns=[
            PlanColumn(table="tblCADB_Personal", column="PID"),
            PlanColumn(table="tblCADB_Personal", column="FullName"),
            PlanColumn(table="tblCADB_PCI", column="FIR_No"),
            PlanColumn(table="tblCADB_PCI", column="FIR_Date"),
        ],
        joins=[
            PlanJoin(
                from_table="tblCADB_PCI",
                to_table="tblCADB_Personal",
                pairs=[JoinPair(from_column="PID", to_column="PID")],
            )
        ],
        distinct_on=[PlanColumn(table="tblCADB_Personal", column="PID")],
        output_structure="both",
        primary_entity="tblCADB_Personal",
    )


def check_two_result_sets() -> None:
    plan = _both_plan()
    result = execute_plan(plan)
    assert len(result.result_sets) == 2, (
        f"expected two result sets, got {len(result.result_sets)}"
    )

    answer = analyze("list the accused with their cases", plan, result)
    assert answer.strip(), "analyzer returned an empty answer"
    assert "limited to the first 200 rows" in answer, (
        f"truncation caveat missing: {answer}"
    )
    assert answer.count("Note:") == 1, "caveat was appended more than once"


def check_out_of_scope() -> None:
    store = _store()
    turn = answer_turn("hello there", store=store)

    assert turn.status == "out_of_scope", f"status is {turn.status}"
    assert turn.plan is None, "an out-of-scope turn produced a plan"
    assert turn.result is None, "an out-of-scope turn produced a result"
    assert turn.answer == OUT_OF_SCOPE_MESSAGE

    messages = store.recent_messages(turn.conversation_id, 10)
    assert [message["role"] for message in messages] == ["user", "assistant"], (
        f"unexpected stored messages: {messages}"
    )
    assert messages[1]["content"] == turn.answer, (
        "the out-of-scope reply was not persisted"
    )


def check_clarification() -> None:
    store = _store()
    understanding = UnderstandOutput(
        query_type="new_question",
        resolved_query="",
        needs_clarification=True,
        clarification_question="Which district do you mean?",
    )
    with patch.object(
        planning_pipeline, "understand", return_value=understanding
    ):
        turn = answer_turn("which one?", store=store)

    assert turn.status == "clarification", f"status is {turn.status}"
    assert turn.plan is None, "a clarification turn produced a plan"
    assert turn.answer == "Which district do you mean?"

    messages = store.recent_messages(turn.conversation_id, 10)
    assert [message["role"] for message in messages] == ["user", "assistant"], (
        f"unexpected stored messages: {messages}"
    )
    assert store.pending_clarification(turn.conversation_id) == (
        "Which district do you mean?"
    ), "the pending clarification was not stored"


def check_follow_up_no_inheritance() -> None:
    store = _store()
    first = answer_turn("how many accused are female", store=store)
    assert first.plan is not None, "first turn produced no plan"

    second = answer_turn(
        "and how many are there in total",
        conversation_id=first.conversation_id,
        store=store,
    )
    assert second.plan is not None, "follow-up produced no plan"
    assert not any(
        item.column.lower() == "gendername" for item in second.plan.filters
    ), f"gender filter leaked into the follow-up: {second.plan.filters}"

    expected = _single_value("SELECT COUNT(*) AS n FROM dbo.tblCADB_Personal")
    actual = second.result.result_sets[0].rows[0]["count"]
    assert actual == expected, f"follow-up count {actual} != total {expected}"
    assert str(expected) in second.answer, (
        f"answer does not state the total {expected}: {second.answer}"
    )


# ---- runner ---------------------------------------------------------------


CHECKS = [
    ("evidence shaping", check_evidence_shaping),
    ("grounding rejects invented number", check_grounding_rejects_invented_number),
    ("grounding repair once", check_grounding_repair_once),
    ("grounding repair raises", check_grounding_repair_raises),
    ("truncation caveat", check_truncation_caveat),
    ("count and persistence", check_count_and_persistence),
    ("grouped truncated", check_grouped_truncated),
    ("list truncated", check_list_truncated),
    ("empty result", check_empty_result),
    ("two result sets", check_two_result_sets),
    ("out of scope", check_out_of_scope),
    ("clarification", check_clarification),
    ("follow-up no inheritance", check_follow_up_no_inheritance),
]


def main() -> int:
    passed = 0
    failed = 0
    for name, check in CHECKS:
        started = time.time()
        try:
            check()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name}  ({time.time() - started:.1f}s)")
            print(f"      {exc}")
        except Exception as exc:  # noqa: BLE001 - report, do not mask
            failed += 1
            print(f"ERROR {name}  ({time.time() - started:.1f}s)")
            print(f"      {type(exc).__name__}: {exc}")
        else:
            passed += 1
            print(f"PASS  {name}  ({time.time() - started:.1f}s)")

    total = passed + failed
    print(f"\n{passed}/{total} checks passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
