"""Live SQL Server schema introspection and DBML generation.

Reads structural metadata from ``sys``/``INFORMATION_SCHEMA`` and emits a DBML
file describing tables, columns, data types, nullability and primary keys.

The source database declares no foreign keys, so no ``Ref:`` lines are produced
here. Relationships are handled later as analyst-declared (from the dataset
spreadsheet) or name-inferred mappings in the schema catalog.

Log and AFIS/AFPIS tables are dropped entirely from the knowledge layer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import text

from app.config.settings import get_settings
from app.database.connection import get_engine

KNOWLEDGE_BASE_DIR = Path(__file__).resolve().parents[2] / "knowledge_base"
DEFAULT_DBML_PATH = KNOWLEDGE_BASE_DIR / "schema.dbml"

# Patterns for tables excluded from the knowledge layer.
_LOG_PATTERNS = (
    re.compile(r"_Logs?$", re.IGNORECASE),
    re.compile(r"Log$", re.IGNORECASE),
    re.compile(r"_Log_", re.IGNORECASE),
)
_AFIS_PATTERNS = (
    re.compile(r"^tblAFIS", re.IGNORECASE),
    re.compile(r"^tblAFPIS", re.IGNORECASE),
)

# Types that carry a length/precision/scale in DBML output.
_LENGTH_TYPES = {"char", "varchar", "nchar", "nvarchar", "binary", "varbinary"}
_PRECISION_TYPES = {"decimal", "numeric"}


def is_excluded_table(name: str) -> bool:
    """Return True if a table is a log or AFIS table and should be dropped."""
    for pattern in _LOG_PATTERNS:
        if pattern.search(name):
            return True
    for pattern in _AFIS_PATTERNS:
        if pattern.search(name):
            return True
    return False


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    is_nullable: bool
    is_primary_key: bool = False
    max_length: int | None = None
    precision: int | None = None
    scale: int | None = None
    is_identity: bool = False

    def dbml_type(self) -> str:
        base = self.data_type.lower()
        if base in _LENGTH_TYPES and self.max_length is not None:
            length = "max" if self.max_length == -1 else str(self.max_length)
            return f"{base}({length})"
        if base in _PRECISION_TYPES and self.precision is not None:
            if self.scale:
                return f"{base}({self.precision},{self.scale})"
            return f"{base}({self.precision})"
        return base


@dataclass
class TableInfo:
    name: str
    schema: str = "dbo"
    columns: list[ColumnInfo] = field(default_factory=list)
    row_count: int = 0

    @property
    def primary_key_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.is_primary_key]


def _fetch_row_counts(connection) -> dict[str, int]:
    rows = connection.execute(
        text(
            """
            SELECT t.name AS table_name, SUM(p.rows) AS row_count
            FROM sys.tables t
            JOIN sys.partitions p
              ON p.object_id = t.object_id AND p.index_id IN (0, 1)
            GROUP BY t.name
            """
        )
    ).all()
    return {r.table_name: int(r.row_count or 0) for r in rows}


def _fetch_primary_keys(connection) -> dict[str, set[str]]:
    rows = connection.execute(
        text(
            """
            SELECT tc.TABLE_NAME AS table_name, kcu.COLUMN_NAME AS column_name
            FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
            JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
              ON tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
             AND tc.TABLE_SCHEMA = kcu.TABLE_SCHEMA
            WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
            """
        )
    ).all()
    pks: dict[str, set[str]] = {}
    for r in rows:
        pks.setdefault(r.table_name, set()).add(r.column_name)
    return pks


def _fetch_columns(connection) -> dict[str, list[ColumnInfo]]:
    rows = connection.execute(
        text(
            """
            SELECT
                t.name  AS table_name,
                c.name  AS column_name,
                ty.name AS data_type,
                c.is_nullable,
                c.is_identity,
                c.max_length,
                c.precision,
                c.scale,
                c.column_id
            FROM sys.tables t
            JOIN sys.columns c   ON c.object_id = t.object_id
            JOIN sys.types ty    ON ty.user_type_id = c.user_type_id
            ORDER BY t.name, c.column_id
            """
        )
    ).all()

    columns: dict[str, list[ColumnInfo]] = {}
    for r in rows:
        max_length = r.max_length
        # sys.columns stores byte length; nchar/nvarchar use 2 bytes per char.
        if r.data_type.lower() in {"nchar", "nvarchar"} and max_length not in (None, -1):
            max_length = max_length // 2

        columns.setdefault(r.table_name, []).append(
            ColumnInfo(
                name=r.column_name,
                data_type=r.data_type,
                is_nullable=bool(r.is_nullable),
                max_length=max_length,
                precision=r.precision,
                scale=r.scale,
                is_identity=bool(r.is_identity),
            )
        )
    return columns


def introspect_schema(include_excluded: bool = False) -> list[TableInfo]:
    """Read the live schema and return structured table information.

    By default, log and AFIS tables are omitted.
    """
    with get_engine().connect() as connection:
        columns = _fetch_columns(connection)
        pks = _fetch_primary_keys(connection)
        row_counts = _fetch_row_counts(connection)

    tables: list[TableInfo] = []
    for name, cols in columns.items():
        if not include_excluded and is_excluded_table(name):
            continue
        pk_cols = pks.get(name, set())
        for col in cols:
            col.is_primary_key = col.name in pk_cols
        tables.append(
            TableInfo(
                name=name,
                columns=cols,
                row_count=row_counts.get(name, 0),
            )
        )

    tables.sort(key=lambda t: t.name.lower())
    return tables


_SIMPLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_name(name: str) -> str:
    """Quote a column name if it is not a simple identifier."""
    return name if _SIMPLE_NAME_RE.match(name) else f'"{name}"'


def _column_to_dbml(column: ColumnInfo) -> str:
    attributes: list[str] = []
    if column.is_primary_key:
        attributes.append("pk")
    if column.is_identity:
        attributes.append("increment")
    if not column.is_nullable:
        attributes.append("not null")

    line = f"  {_quote_name(column.name)} {column.dbml_type()}"
    if attributes:
        line += f" [{', '.join(attributes)}]"
    return line


def _table_to_dbml(table: TableInfo) -> str:
    header = f"Table {table.name} {{"
    note = f"  Note: 'rows: {table.row_count}'"
    body = "\n".join(_column_to_dbml(c) for c in table.columns)
    return f"{header}\n{body}\n{note}\n}}"


def generate_dbml(tables: list[TableInfo] | None = None) -> str:
    """Render the DBML document for the given (or freshly introspected) tables."""
    tables = tables if tables is not None else introspect_schema()
    settings = get_settings()

    preamble = (
        "// Auto-generated from the live SQL Server schema.\n"
        "// Source database: "
        f"{settings.sql_server_db}\n"
        "// Log and AFIS/AFPIS tables are excluded.\n"
        "// The database declares no foreign keys; relationships are maintained\n"
        "// in the schema catalog (analyst-declared and name-inferred).\n"
        f"// Tables: {len(tables)}\n"
    )
    blocks = [_table_to_dbml(t) for t in tables]
    return preamble + "\n" + "\n\n".join(blocks) + "\n"


def write_dbml(path: Path = DEFAULT_DBML_PATH) -> tuple[Path, int]:
    """Generate the DBML file and return its path and the table count."""
    tables = introspect_schema()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(generate_dbml(tables), encoding="utf-8")
    return path, len(tables)


if __name__ == "__main__":
    out_path, count = write_dbml()
    print(f"Wrote {count} tables to {out_path}")
