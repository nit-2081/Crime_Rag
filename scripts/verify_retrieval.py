"""Verify Phase 3 agentic retrieval end-to-end.

Runs every golden query from ``knowledge_base/retrieval_checks.yml`` through the
full pipeline (Chroma candidates -> LLM selection -> catalog validation) and
asserts the expected table or column is present. Multi-table cases are defined
here because they need set expectations rather than a single id.

No fallback is involved: a provider or validation failure is reported as a
failure, exactly as it would be at runtime.

Usage:
    python scripts/verify_retrieval.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from app.knowledge.knowledge_retriever import retrieve  # noqa: E402
from app.llm.base import ProviderError  # noqa: E402
from app.schemas.query_models import (  # noqa: E402
    RetrievalResult,
    RetrievalValidationError,
)

CHECKS_PATH = (
    Path(__file__).resolve().parents[1]
    / "knowledge_base"
    / "retrieval_checks.yml"
)

# Multi-table expectations: every name in ``all_of`` must be selected, and at
# least one name in ``any_of`` when that key is present.
MULTI_TABLE_CHECKS: list[dict] = [
    {
        "query": "female accused aged 20 to 25 involved in theft cases",
        "all_of": ["tblCADB_Personal"],
        "note": "gender is a code on the person record, not a filterable name",
    },
    {
        "query": "cases where the same person is both an accused and a receiver "
        "of stolen property",
        "all_of": ["tblCADB_StolenPropertyReceiver"],
        "any_of": ["tblCADB_PCI", "tblCADB_Personal"],
        "note": (
            "PCI holds prior cases, Personal holds the accused; both are "
            "defensible anchors, the receiver table is the discriminating one"
        ),
    },
    {
        "query": "sections charged under the Arms Act",
        "all_of": ["tblCADB_PCI_ActSection"],
    },
    {
        "query": "number of criminal cases registered per police station",
        "all_of": ["tblCADB_PCI"],
    },
    {
        "query": "known associates and family members of a person",
        "all_of": ["tblCADB_Associate", "tblCADB_Family"],
    },
]


def _resolve(
    result: RetrievalResult, expect: str
) -> tuple[bool, int | None]:
    """Return (found, 1-based rank) for a document-style expectation id."""
    kind, _, target = expect.partition(":")

    if kind == "table":
        for rank, table in enumerate(result.tables, start=1):
            if table.name.lower() == target.lower():
                return True, rank
        return False, None

    if kind == "column":
        table_name, _, column_name = target.rpartition(".")
        for rank, table in enumerate(result.tables, start=1):
            if table.name.lower() != table_name.lower():
                continue
            for column in table.columns:
                if column.name.lower() == column_name.lower():
                    return True, rank
        return False, None

    if kind == "term":
        return any(term.lower() == target.lower() for term in result.domain_terms), None

    return False, None


def _short(result: RetrievalResult) -> str:
    names = ", ".join(table.name for table in result.tables)
    return names if len(names) <= 90 else names[:87] + "..."


def main() -> int:
    print("=== Agentic retrieval verification (Phase 3) ===\n")

    checks = (yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8")) or {}).get(
        "checks", []
    )
    # Term expectations are vocabulary presence, not retrieval ranking; the
    # semantic layer's own suite (verify_knowledge.py) grades those.
    semantic_checks = [c for c in checks if not str(c["expect"]).startswith("term:")]
    skipped = len(checks) - len(semantic_checks)
    if skipped:
        print(f"Skipping {skipped} term check(s): covered by verify_knowledge.py.\n")

    failures = 0
    total_ms = 0

    for i, check in enumerate(semantic_checks, start=1):
        query = check["query"]
        expect = check["expect"]
        require_rank = check.get("require_rank")
        started = time.perf_counter()
        try:
            result = retrieve(query)
        except (ProviderError, RetrievalValidationError) as exc:
            failures += 1
            print(f"[{i:2}/{len(semantic_checks)}] FAIL  {query}")
            print(f"        error: {exc}\n")
            continue

        elapsed = int((time.perf_counter() - started) * 1000)
        total_ms += elapsed
        found, rank = _resolve(result, expect)
        passed = found and (require_rank is None or (rank or 99) <= require_rank)
        if not passed:
            failures += 1

        mark = "PASS" if passed else "FAIL"
        rank_text = f" rank={rank}" if rank else ""
        print(f"[{i:2}/{len(semantic_checks)}] {mark}  {query}")
        print(f"        expect {expect}{rank_text} | {elapsed}ms")
        print(f"        got: {_short(result)}")
        if result.ambiguity:
            print(f"        ambiguity: {result.ambiguity[:160]}")
        print()

    print("-" * 70)
    print("Multi-table cases\n")
    for j, check in enumerate(MULTI_TABLE_CHECKS, start=1):
        query = check["query"]
        started = time.perf_counter()
        try:
            result = retrieve(query)
        except (ProviderError, RetrievalValidationError) as exc:
            failures += 1
            print(f"[M{j}] FAIL  {query}")
            print(f"      error: {exc}\n")
            continue

        elapsed = int((time.perf_counter() - started) * 1000)
        total_ms += elapsed
        selected = {table.name.lower() for table in result.tables}
        missing = [n for n in check["all_of"] if n.lower() not in selected]
        any_of = check.get("any_of") or []
        if any_of and not any(n.lower() in selected for n in any_of):
            missing.append(" or ".join(any_of))
        passed = not missing
        if not passed:
            failures += 1
        print(f"[M{j}] {'PASS' if passed else 'FAIL'}  {query}")
        print(f"      {elapsed}ms | got: {_short(result)}")
        if missing:
            print(f"      missing: {', '.join(missing)}")
        if result.relationships:
            seen = {
                f"{r.from_table}.{r.from_column}->{r.to_table}.{r.to_column}"
                for r in result.relationships
            }
            print(f"      joins available: {len(seen)}")
        print()

    total = len(semantic_checks) + len(MULTI_TABLE_CHECKS)
    print("-" * 70)
    if failures == 0:
        print(f"RESULT: PASS - {total} checks, avg {total_ms // total}ms per query")
        return 0
    print(f"RESULT: FAIL - {failures}/{total} check(s) failed")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
