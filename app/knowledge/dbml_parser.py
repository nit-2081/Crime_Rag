"""Deterministic DBML parser.

Parses the generated ``schema.dbml`` back into typed Python objects so the rest
of the system has a single structural source of truth. No LLM is involved.

The parser understands the subset of DBML this project emits:
``Table <name> { ... }`` blocks, ``<column> <type> [attrs]`` lines, table-level
``Note: '...'`` lines, ``//`` comments, and ``Ref:`` lines (none are produced
today, but they are parsed for forward compatibility).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

KNOWLEDGE_BASE_DIR = Path(__file__).resolve().parents[2] / "knowledge_base"
DEFAULT_DBML_PATH = KNOWLEDGE_BASE_DIR / "schema.dbml"

_TABLE_RE = re.compile(r"^Table\s+(?P<name>[\w\.]+)\s*\{", re.IGNORECASE)
_NOTE_RE = re.compile(r"^Note:\s*'(?P<note>.*)'\s*$", re.IGNORECASE)
_ROWCOUNT_RE = re.compile(r"rows:\s*(\d+)", re.IGNORECASE)
_COLUMN_RE = re.compile(
    r"^(?P<name>\"[^\"]+\"|[\w]+)\s+"
    r"(?P<type>[\w]+(?:\([^)]*\))?)"
    r"(?:\s*\[(?P<attrs>[^\]]*)\])?\s*$"
)
_REF_RE = re.compile(
    r"^Ref:\s*(?P<from_table>[\w\.]+)\.(?P<from_col>[\w]+)\s*"
    r"(?P<op>[<>-])\s*"
    r"(?P<to_table>[\w\.]+)\.(?P<to_col>[\w]+)",
    re.IGNORECASE,
)


@dataclass
class ParsedColumn:
    name: str
    data_type: str
    is_primary_key: bool = False
    is_nullable: bool = True
    is_identity: bool = False

    @property
    def base_type(self) -> str:
        return self.data_type.split("(", 1)[0].lower()


@dataclass
class ParsedRelationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    cardinality: str = "many-to-one"


@dataclass
class ParsedTable:
    name: str
    columns: list[ParsedColumn] = field(default_factory=list)
    row_count: int = 0
    note: str = ""

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    @property
    def primary_key_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.is_primary_key]

    def get_column(self, name: str) -> ParsedColumn | None:
        lowered = name.lower()
        for col in self.columns:
            if col.name.lower() == lowered:
                return col
        return None


@dataclass
class ParsedSchema:
    tables: dict[str, ParsedTable] = field(default_factory=dict)
    relationships: list[ParsedRelationship] = field(default_factory=list)

    def get_table(self, name: str) -> ParsedTable | None:
        if name in self.tables:
            return self.tables[name]
        lowered = name.lower()
        for key, table in self.tables.items():
            if key.lower() == lowered:
                return table
        return None

    @property
    def table_names(self) -> list[str]:
        return list(self.tables.keys())


def _parse_column_attrs(attrs: str | None) -> dict[str, bool]:
    flags = {"is_primary_key": False, "is_nullable": True, "is_identity": False}
    if not attrs:
        return flags
    tokens = [a.strip().lower() for a in attrs.split(",")]
    for token in tokens:
        if token == "pk" or token == "primary key":
            flags["is_primary_key"] = True
        elif token == "not null":
            flags["is_nullable"] = False
        elif token == "increment":
            flags["is_identity"] = True
    return flags


def _strip_comment(line: str) -> str:
    idx = line.find("//")
    if idx != -1:
        line = line[:idx]
    return line.strip()


def parse_dbml_text(text: str) -> ParsedSchema:
    schema = ParsedSchema()
    current: ParsedTable | None = None

    for raw_line in text.splitlines():
        line = _strip_comment(raw_line)
        if not line:
            continue

        if current is None:
            ref_match = _REF_RE.match(line)
            if ref_match:
                schema.relationships.append(
                    ParsedRelationship(
                        from_table=ref_match["from_table"].split(".")[-1],
                        from_column=ref_match["from_col"],
                        to_table=ref_match["to_table"].split(".")[-1],
                        to_column=ref_match["to_col"],
                    )
                )
                continue

            table_match = _TABLE_RE.match(line)
            if table_match:
                current = ParsedTable(name=table_match["name"].split(".")[-1])
            continue

        # Inside a table block.
        if line == "}":
            schema.tables[current.name] = current
            current = None
            continue

        note_match = _NOTE_RE.match(line)
        if note_match:
            current.note = note_match["note"]
            rc = _ROWCOUNT_RE.search(note_match["note"])
            if rc:
                current.row_count = int(rc.group(1))
            continue

        column_match = _COLUMN_RE.match(line)
        if column_match:
            name = column_match["name"].strip('"')
            flags = _parse_column_attrs(column_match["attrs"])
            current.columns.append(
                ParsedColumn(
                    name=name,
                    data_type=column_match["type"],
                    **flags,
                )
            )

    return schema


def parse_dbml_file(path: Path = DEFAULT_DBML_PATH) -> ParsedSchema:
    return parse_dbml_text(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    parsed = parse_dbml_file()
    total_cols = sum(len(t.columns) for t in parsed.tables.values())
    print(f"Parsed {len(parsed.tables)} tables, {total_cols} columns")
    print(f"Relationships: {len(parsed.relationships)}")
    sample = parsed.get_table("tblCADB_Personal")
    if sample:
        print(
            f"tblCADB_Personal: {len(sample.columns)} cols, "
            f"pk={sample.primary_key_columns}, rows={sample.row_count}"
        )
