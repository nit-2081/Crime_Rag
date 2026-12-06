"""Generate ``knowledge_base/schema/database.dbml`` from the source documents.

Sources (read-only):
  * ``knowledge_base/schema/01 DB_ICDS_CrimeKundli Schema.sql``  - tables/columns/PKs
  * ``knowledge_base/documents/03 — Database Relationships.md``  - relationships
  * ``knowledge_base/documents/excludeded_tables.md``            - exclusions
  * ``knowledge_base/documents/02 — Database Entities.md``       - table purposes

The source schema declares primary keys but **no foreign-key constraints**. Every
``Ref`` written here is therefore a documented relationship, not an enforced
constraint. Names are prefixed ``ref_documented_`` or ``ref_inferred_`` so the
distinction is visible to both humans and the retrieval pipeline.

Usage:
    python scripts/generate_dbml.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "knowledge_base"
SCHEMA_SQL = KB / "schema" / "01 DB_ICDS_CrimeKundli Schema.sql"
RELATIONSHIPS_MD = KB / "documents" / "03 — Database Relationships.md"
EXCLUDED_MD = KB / "documents" / "excludeded_tables.md"
ENTITIES_MD = KB / "documents" / "02 — Database Entities.md"
OUTPUT = KB / "schema" / "database.dbml"

TABLE_RE = re.compile(r"CREATE TABLE\s+\[dbo\]\.\[([^\]]+)\]\s*\(", re.IGNORECASE)
COLUMN_RE = re.compile(r"^\s*\[([^\]]+)\]\s+\[([^\]]+)\](?:\s*\(([^)]*)\))?\s*(.*)$")
PK_RE = re.compile(r"PRIMARY KEY\s+(?:NONCLUSTERED|CLUSTERED)?\s*\(([^)]*)\)", re.IGNORECASE)
BRACKETED_RE = re.compile(r"\[([^\]]+)\]")
BACKTICK_RE = re.compile(r"`([^`]+)`")

# Generic column names are never treated as inferred keys.
_GENERIC_COLUMNS = {
    "id", "sno", "code", "statuscode", "createdby", "updatedby", "remark",
    "remarks", "name", "description", "type", "value", "date", "time",
}

_NUMERIC_TYPES = {
    "int", "bigint", "smallint", "tinyint", "bit",
    "numeric", "decimal", "money", "smallmoney",
}


def _is_numeric(col_type: str) -> bool:
    return col_type.split("(")[0].strip().lower() in _NUMERIC_TYPES

# Composite detail-table joins described in prose in the relationships doc.
_DOCUMENTED_COMPOSITES = (
    ("tblCADB_PCI", ("PID", "SNo"), "tblCADB_PCI_ActSection", ("PID", "PCI_SNo")),
    ("tblCADB_PCI", ("PID", "SNo"), "tblCADB_PCI_MajorMinorHead", ("PID", "PCI_SNo")),
)


def parse_schema() -> dict[str, dict]:
    """Return ``{table: {columns: [(name, type, not_null)], pk: [cols]}}``."""
    text = SCHEMA_SQL.read_text(encoding="utf-8", errors="replace")
    tables: dict[str, dict] = {}
    matches = list(TABLE_RE.finditer(text))

    for index, match in enumerate(matches):
        name = match.group(1)
        end = text.find("\nGO", match.end())
        body = text[match.end(): end if end != -1 else len(text)]

        columns: list[tuple[str, str, bool]] = []
        for line in body.splitlines():
            column = COLUMN_RE.match(line)
            if not column:
                continue
            column_name, base_type, params, rest = column.groups()
            if column_name.upper() in {"CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK"}:
                continue
            col_type = f"{base_type}({params})" if params else base_type
            columns.append((column_name, col_type, "NOT NULL" in rest.upper()))

        pk: list[str] = []
        pk_match = PK_RE.search(body)
        if pk_match:
            pk = BRACKETED_RE.findall(pk_match.group(1))

        tables[name] = {"columns": columns, "pk": pk}

    return tables


def parse_excluded() -> set[str]:
    text = EXCLUDED_MD.read_text(encoding="utf-8")
    return {name.lower() for name in BACKTICK_RE.findall(text)}


def parse_purposes() -> dict[str, str]:
    """Map table name -> one-line purpose from the entities document."""
    purposes: dict[str, str] = {}
    current: str | None = None
    for line in ENTITIES_MD.read_text(encoding="utf-8").splitlines():
        table = re.search(r"\|\s*Table\s*\|\s*`dbo\.([^`]+)`", line)
        if table:
            current = table.group(1)
            continue
        purpose = re.match(r"\|\s*Purpose\s*\|\s*(.+?)\s*\|", line)
        if purpose and current and current not in purposes:
            purposes[current] = purpose.group(1).strip()
    return purposes


def _clean(cell: str) -> str:
    return cell.strip().strip("`").strip()


def _pipe_rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        cells = [_clean(cell) for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells if cell):
            continue  # separator row
        rows.append(cells)
    return rows


def parse_documented_refs(tables: dict[str, dict], excluded: set[str]) -> list[dict]:
    """Collect documented relationships from the relationship document tables."""
    text = RELATIONSHIPS_MD.read_text(encoding="utf-8")
    refs: list[dict] = []

    for cells in _pipe_rows(text):
        if len(cells) == 4:
            source, source_col, target, target_col = cells
            if source.lower() in excluded or target.lower() in excluded:
                continue
            if source in tables and target in tables and source != target:
                refs.append(
                    {
                        "kind": "documented",
                        "source": source,
                        "source_cols": (source_col,),
                        "target": target,
                        "target_cols": (target_col,),
                    }
                )
        elif len(cells) == 3:
            source, join_col, _ = cells
            if source in tables and source != "tblCADB_Personal":
                if join_col == "PID" and "tblCADB_Personal" not in excluded:
                    refs.append(
                        {
                            "kind": "documented",
                            "source": source,
                            "source_cols": ("PID",),
                            "target": "tblCADB_Personal",
                            "target_cols": ("PID",),
                        }
                    )

    for source, source_cols, target, target_cols in _DOCUMENTED_COMPOSITES:
        if source in tables and target in tables:
            refs.append(
                {
                    "kind": "documented",
                    "source": source,
                    "source_cols": source_cols,
                    "target": target,
                    "target_cols": target_cols,
                }
            )

    refs.extend(_geographic_refs(text, tables, excluded))
    return _dedupe(refs)


def _geographic_refs(text: str, tables: dict[str, dict], excluded: set[str]) -> list[dict]:
    """Build State/District/PS refs from the geographic column table."""
    refs: list[dict] = []
    if not all(name in tables for name in ("State", "District", "PS")):
        return refs
    state_pk = tables["State"]["pk"] or ["State_Code"]
    district_pk = tables["District"]["pk"] or ["State_Code", "District_Code"]
    ps_pk = tables["PS"]["pk"] or ["State_Code", "District_Code", "PS_Code"]

    in_section = False
    for cells in _pipe_rows(text):
        if len(cells) == 4 and "State Column" in cells[1]:
            in_section = True
            continue
        if not in_section or len(cells) != 4:
            continue
        source, state_col, district_col, ps_col = cells
        if source.lower() in excluded or source not in tables:
            continue
        refs.append(
            {
                "kind": "documented",
                "source": source,
                "source_cols": (state_col,),
                "target": "State",
                "target_cols": (state_pk[0],),
            }
        )
        if len(district_pk) >= 2:
            refs.append(
                {
                    "kind": "documented",
                    "source": source,
                    "source_cols": (state_col, district_col),
                    "target": "District",
                    "target_cols": (district_pk[0], district_pk[1]),
                }
            )
        if len(ps_pk) >= 3:
            refs.append(
                {
                    "kind": "documented",
                    "source": source,
                    "source_cols": (state_col, district_col, ps_col),
                    "target": "PS",
                    "target_cols": (ps_pk[0], ps_pk[1], ps_pk[2]),
                }
            )
    return refs


def infer_refs(tables: dict[str, dict], excluded: set[str], known: list[dict]) -> list[dict]:
    """Infer only unambiguous column-name matches against single-column PKs.

    A match requires: the column is not part of the table's own PK, the name is
    not generic, it equals exactly one other table's single-column primary key,
    and the pair is not already documented. These are labelled ``inferred``.
    """
    single_pk: dict[str, list[str]] = {}
    for name, table in tables.items():
        if name.lower() in excluded:
            continue
        if len(table["pk"]) == 1:
            single_pk.setdefault(table["pk"][0].lower(), []).append(name)

    documented = {
        (ref["source"], ref["target"], tuple(ref["source_cols"]), tuple(ref["target_cols"]))
        for ref in known
    }

    refs: list[dict] = []
    for name, table in tables.items():
        if name.lower() in excluded:
            continue
        own_pk = {col.lower() for col in table["pk"]}
        column_types = {col.lower(): col_type for col, col_type, _ in table["columns"]}
        for column in table["columns"]:
            col_name = column[0]
            key = col_name.lower()
            if key in own_pk or key in _GENERIC_COLUMNS or len(key) < 4:
                continue
            targets = single_pk.get(key) or []
            if len(targets) != 1:
                continue
            target = targets[0]
            if target == name:
                continue
            target_pk = tables[target]["pk"][0]
            target_type = next(
                (col_type for col, col_type, _ in tables[target]["columns"] if col == target_pk),
                None,
            )
            if target_type != column_types.get(key):
                continue
            if not _is_numeric(target_type):
                continue  # names/text are not reliable keys
            if (name, target, (col_name,), (target_pk,)) in documented:
                continue
            refs.append(
                {
                    "kind": "inferred",
                    "source": name,
                    "source_cols": (col_name,),
                    "target": target,
                    "target_cols": (target_pk,),
                }
            )
    return refs


def _dedupe(refs: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    unique: list[dict] = []
    for ref in refs:
        key = (
            ref["kind"], ref["source"], tuple(ref["source_cols"]),
            ref["target"], tuple(ref["target_cols"]),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(ref)
    return unique


def _ref_line(ref: dict, index: int) -> str:
    name = (
        f"ref_{ref['kind']}_{index}_"
        f"{ref['source'].lower()}_{ref['target'].lower()}"
    )
    name = re.sub(r"[^a-z0-9_]", "_", name)
    source_cols = ", ".join(ref["source_cols"])
    target_cols = ", ".join(ref["target_cols"])
    return (
        f"Ref {name}: dbo.{ref['source']}.({source_cols}) "
        f"> dbo.{ref['target']}.({target_cols})"
    )


def build_dbml(tables: dict[str, dict], excluded: set[str], purposes: dict[str, str],
               refs: list[dict]) -> str:
    lines: list[str] = [
        "// Generated by scripts/generate_dbml.py - do not edit by hand.",
        f"// Source schema: {SCHEMA_SQL.name}",
        "// Relationships: 03 - Database Relationships.md",
        "// Excluded tables are omitted (see excludeded_tables.md).",
        "",
        "Project crimekundli {",
        "  database_type: 'Microsoft SQL Server'",
        "  Note: '''",
        "  Database: DB_ICDS_CrimeKundli (schema dbo).",
        "",
        "  The source schema declares primary keys but NO foreign-key constraints.",
        "  Every Ref below is therefore a documented or inferred relationship, not an",
        "  enforced constraint. Refs named ref_documented_* come from the relationship",
        "  documentation; refs named ref_inferred_* are name/type matches that must be",
        "  validated against live data. Excluded tables are not present.",
        "  '''",
        "}",
        "",
    ]

    for name in sorted(tables, key=str.lower):
        if name.lower() in excluded:
            continue
        table = tables[name]
        lines.append(f"Table dbo.{name} {{")
        pk = {col.lower() for col in table["pk"]}
        for column, col_type, not_null in table["columns"]:
            settings = []
            if column.lower() in pk:
                settings.append("pk")
            if not_null:
                settings.append("not null")
            suffix = f" [{', '.join(settings)}]" if settings else ""
            lines.append(f"  {column} {col_type}{suffix}")
        purpose = purposes.get(name)
        if purpose:
            lines.append(f"  Note: '{purpose.replace(chr(39), chr(39) * 2)}'")
        lines.append("}")
        lines.append("")

    if refs:
        lines.append("// Relationships (documented/inferred - no FK constraints exist)")
        for index, ref in enumerate(refs, start=1):
            lines.append(_ref_line(ref, index))
        lines.append("")

    return "\n".join(lines)


def main() -> int:
    tables = parse_schema()
    excluded = parse_excluded()
    purposes = parse_purposes()

    documented = parse_documented_refs(tables, excluded)
    inferred = infer_refs(tables, excluded, documented)
    refs = documented + inferred

    missing = sorted(
        {ref["source"] for ref in refs} - set(tables)
    )
    OUTPUT.write_text(build_dbml(tables, excluded, purposes, refs), encoding="utf-8")

    included = [name for name in tables if name.lower() not in excluded]
    print(f"Tables in schema: {len(tables)}")
    print(f"Excluded tables:  {len(excluded)}")
    print(f"Tables in DBML:   {len(included)}")
    print(f"Refs: {len(documented)} documented, {len(inferred)} inferred")
    if missing:
        print(f"Warning: refs reference unknown tables: {missing}", file=sys.stderr)
    print(f"Wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
