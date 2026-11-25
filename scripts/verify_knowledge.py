"""Single pass/fail verification of the knowledge layer (Phase 2).

Runs structural, completeness, correctness and retrieval checks and prints one
PASS/FAIL table. Exits non-zero if any check fails, so it can gate further work.

Usage (from the project root, with the venv active):

    python scripts/verify_knowledge.py            # full run (rebuilds nothing)
    python scripts/verify_knowledge.py --no-semantic   # skip Chroma/Ollama

The semantic section queries the existing Chroma index; it does not rebuild it.
Build the index first with:  python -m app.retrieval.semantic_retriever
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Make the project importable when run as "python scripts/verify_knowledge.py".
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from app.knowledge.dataset_profile import load_dataset_profile  # noqa: E402
from app.knowledge.dbml_parser import parse_dbml_file  # noqa: E402
from app.knowledge.drift_check import check_drift  # noqa: E402
from app.knowledge.graph_builder import (  # noqa: E402
    build_graph,
    find_join_paths,
    graph_stats,
)
from app.knowledge.schema_catalog import get_catalog  # noqa: E402

KNOWLEDGE_BASE_DIR = Path(__file__).resolve().parents[1] / "knowledge_base"
METADATA_PATH = KNOWLEDGE_BASE_DIR / "metadata.yml"
RETRIEVAL_CHECKS_PATH = KNOWLEDGE_BASE_DIR / "retrieval_checks.yml"


@dataclass
class Result:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Section:
    title: str
    results: list[Result] = field(default_factory=list)

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.results.append(Result(name, passed, detail))

    @property
    def ok(self) -> bool:
        return all(r.passed for r in self.results)


def _expect(actual, expected) -> tuple[bool, str]:
    ok = actual == expected
    return ok, f"got {actual}, expected {expected}"


# ---- structural -------------------------------------------------------------


def verify_structure() -> Section:
    section = Section("Structure & fidelity")

    drift = check_drift()
    section.check("No schema drift", not drift.has_drift, str(drift.summary()))

    parsed = parse_dbml_file()
    table_count = len(parsed.tables)
    col_count = sum(len(t.columns) for t in parsed.tables.values())

    section.check("DBML parses (>= 200 tables)", table_count >= 200,
                  f"{table_count} tables")
    section.check("Columns parsed (>= 1800)", col_count >= 1800,
                  f"{col_count} columns")

    # DBML column total must equal the live total (drift guarantees this, but
    # assert it directly as an independent guard against silent drops).
    section.check(
        "DBML column count matches live schema",
        not drift.columns_only_in_db and not drift.columns_only_in_dbml,
        "no per-table column differences",
    )

    personal = parsed.get_table("tblCADB_Personal")
    ok = bool(personal) and personal.primary_key_columns == ["PID"]
    section.check("tblCADB_Personal PK = PID", ok,
                  f"pk={personal.primary_key_columns if personal else None}")

    # Quoted special-character columns survive the round trip.
    scrb = parsed.get_table("District_Data_Scrb")
    ok = bool(scrb) and scrb.get_column("Application Name") is not None
    section.check('Quoted column "Application Name" preserved', ok)

    # Exclusions: logs/AFIS dropped, lookalikes kept.
    excluded = ["tblCADB_Personal_Log", "tblAFIS_Demographic", "tblUserLogin_Logs"]
    kept = ["tblUserLogin_2FA", "tblUserLogin_Role"]
    excl_ok = all(parsed.get_table(t) is None for t in excluded)
    kept_ok = all(parsed.get_table(t) is not None for t in kept)
    section.check("Log/AFIS tables excluded", excl_ok, str(excluded))
    section.check("Non-log lookalikes kept", kept_ok, str(kept))

    return section


# ---- relationships & catalog ------------------------------------------------


def verify_catalog() -> Section:
    section = Section("Catalog & relationships")

    profile = load_dataset_profile()
    section.check("Dataset profile has 15 detail tables",
                  *_expect(len(profile.tables), 15))

    declared = sum(
        1 for t in profile.tables.values() for c in t.columns if c.master_table
    )
    unparsed = [
        (t.name, c.name)
        for t in profile.tables.values()
        for c in t.columns
        if c.raw_master
        and "dbo." in c.raw_master.lower()
        and not c.master_table
    ]
    section.check("Analyst edges parsed (>= 80)", declared >= 80,
                  f"{declared} edges")
    section.check("No unparsed master notes", not unparsed, str(unparsed))

    catalog = get_catalog()
    stats = catalog.stats()
    section.check("Catalog core tables = 15",
                  *_expect(stats["core_tables"], 15))
    section.check("Catalog lookup tables = 53",
                  *_expect(stats["lookup_tables"], 53))
    section.check("Analyst relationships >= 89",
                  stats["relationships_analyst"] >= 89,
                  f"{stats['relationships_analyst']}")
    section.check("Inferred relationships present",
                  stats["relationships_inferred"] > 0,
                  f"{stats['relationships_inferred']}")

    # Every relationship endpoint must exist (validity invariant).
    invalid = []
    for rel in catalog.relationships:
        ft = catalog.get_table(rel.from_table)
        tt = catalog.get_table(rel.to_table)
        if (
            not ft
            or not tt
            or not ft.get_column(rel.from_column)
            or not tt.get_column(rel.to_column)
        ):
            invalid.append(rel.key())
    section.check("All relationships reference real tables/columns",
                  not invalid, f"{len(invalid)} invalid")

    # A known analyst edge must be present and high confidence.
    phys = [
        r
        for r in catalog.relationships_for("tblCADB_Physical")
        if r.from_column == "GenderCode" and r.to_table == "Gender"
    ]
    section.check("tblCADB_Physical.GenderCode -> Gender (analyst)",
                  bool(phys) and phys[0].source == "analyst",
                  f"{phys[0].confidence if phys else 'missing'}")

    return section


# ---- metadata completeness --------------------------------------------------


def verify_metadata() -> Section:
    section = Section("Metadata completeness")

    data = yaml.safe_load(METADATA_PATH.read_text(encoding="utf-8")) or {}
    tables = data.get("tables", {})
    core = [t for t in tables.values() if t.get("is_core")]
    lookup = [t for t in tables.values() if t.get("is_lookup")]

    section.check("Core tables in metadata = 15", *_expect(len(core), 15))
    section.check("Lookup tables in metadata = 53", *_expect(len(lookup), 53))

    total_cols = sum(len(t.get("columns", {})) for t in core)
    described = sum(
        1
        for t in core
        for c in t.get("columns", {}).values()
        if c.get("description")
    )
    section.check("All core columns described",
                  described == total_cols and total_cols > 0,
                  f"{described}/{total_cols}")

    lookup_desc = sum(1 for t in lookup if t.get("description"))
    section.check("All lookup tables described",
                  lookup_desc == len(lookup) and len(lookup) > 0,
                  f"{lookup_desc}/{len(lookup)}")

    # Every core table must have a non-empty table-level description.
    core_desc = sum(1 for t in core if t.get("description"))
    section.check("All core tables described",
                  core_desc == len(core), f"{core_desc}/{len(core)}")

    return section


# ---- graph ------------------------------------------------------------------


def verify_graph() -> Section:
    section = Section("Knowledge graph")

    graph = build_graph()
    stats = graph_stats(graph)

    section.check("Table nodes >= 200", stats["table_nodes"] >= 200,
                  f"{stats['table_nodes']}")
    section.check("Column nodes present", stats["column_nodes"] > 0,
                  f"{stats['column_nodes']}")
    section.check("Relationship edges present",
                  stats["relationship_edges"] > 0,
                  f"{stats['relationship_edges']}")

    # A known direct join must exist as a one-hop path.
    paths = find_join_paths(graph, "tblCADB_ModusOperandi", "CrimeMajor")
    direct = any(len(p) == 2 for p in paths)
    section.check("Direct join MO -> CrimeMajor exists", direct,
                  f"{len(paths)} paths")

    # Person connects to Gender (person -> physical -> gender style).
    person_paths = find_join_paths(graph, "tblCADB_Personal", "Gender", cutoff=3)
    section.check("Path tblCADB_Personal -> Gender exists",
                  bool(person_paths), f"{len(person_paths)} paths")

    return section


# ---- semantic retrieval -----------------------------------------------------


def verify_semantic() -> Section:
    section = Section("Semantic retrieval (golden set)")

    try:
        from app.retrieval.semantic_retriever import query
    except Exception as exc:  # noqa: BLE001
        section.check("Import semantic retriever", False, str(exc))
        return section

    spec = yaml.safe_load(RETRIEVAL_CHECKS_PATH.read_text(encoding="utf-8")) or {}
    checks = spec.get("checks", [])
    if not checks:
        section.check("Golden checks defined", False, "none found")
        return section

    for item in checks:
        q = item["query"]
        expected = item["expect"]
        top_k = int(item.get("top_k", 5))
        require_rank = item.get("require_rank")

        try:
            results = query(q, n_results=top_k)
        except Exception as exc:  # noqa: BLE001
            section.check(f"[{expected}] {q!r}", False, f"query error: {exc}")
            continue

        ids = [r.doc_id for r in results]
        if expected in ids:
            rank = ids.index(expected) + 1
            ok = require_rank is None or rank <= int(require_rank)
            detail = f"rank {rank}" + (
                f" (<= {require_rank})" if require_rank else ""
            )
        else:
            ok = False
            detail = f"missing; top={ids[:3]}"
        section.check(f"[{expected}] {q[:40]!r}", ok, detail)

    return section


# ---- reporting --------------------------------------------------------------


def print_report(sections: list[Section]) -> bool:
    all_ok = True
    for section in sections:
        print(f"\n=== {section.title} ===")
        for r in section.results:
            mark = "PASS" if r.passed else "FAIL"
            if not r.passed:
                all_ok = False
            detail = f"  ({r.detail})" if r.detail else ""
            print(f"  [{mark}] {r.name}{detail}")

    total = sum(len(s.results) for s in sections)
    failed = sum(1 for s in sections for r in s.results if not r.passed)
    print("\n" + "-" * 60)
    print(f"TOTAL: {total - failed}/{total} checks passed")
    print("RESULT: " + ("PASS - knowledge layer is complete" if all_ok
                         else f"FAIL - {failed} check(s) failed"))
    return all_ok


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the knowledge layer.")
    parser.add_argument(
        "--no-semantic",
        action="store_true",
        help="Skip semantic (ChromaDB/Ollama) checks.",
    )
    args = parser.parse_args()

    sections = [
        verify_structure(),
        verify_catalog(),
        verify_metadata(),
        verify_graph(),
    ]
    if not args.no_semantic:
        sections.append(verify_semantic())

    ok = print_report(sections)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
