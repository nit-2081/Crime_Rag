"""Split knowledge documents into chunks, keeping source metadata."""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

_MAX_CHARS = 900
_OVERLAP_CHARS = 120
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_DBML_TABLE = re.compile(r"^Table\s+([A-Za-z0-9_.]+)\s*\{")
_REFS_PER_CHUNK = 25
_SQL_MAX_CHARS = 1200
_SQL_INSERT = re.compile(
    r"^INSERT\s+\[dbo\]\.\[([^\]]+)\]\s*\(([^)]*)\)\s*VALUES\s*",
    re.IGNORECASE,
)


def _sections(text: str) -> list[tuple[str, str]]:
    """Split on Markdown headings; return ``[(heading_path, body)]``."""
    sections: list[tuple[str, str]] = []
    heading = ""
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            sections.append((heading, body))

    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            flush()
            buffer = []
            heading = match.group(2).strip()
        else:
            buffer.append(line)
    flush()
    return sections


def _split_body(body: str) -> list[str]:
    """Split long text on paragraph boundaries with a small overlap."""
    if len(body) <= _MAX_CHARS:
        return [body]

    chunks: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", body):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) > _MAX_CHARS:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(paragraph), _MAX_CHARS - _OVERLAP_CHARS):
                chunks.append(paragraph[start:start + _MAX_CHARS])
            continue
        if current and len(current) + len(paragraph) + 2 > _MAX_CHARS:
            chunks.append(current)
            current = current[-_OVERLAP_CHARS:] + "\n\n" + paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current.strip():
        chunks.append(current)
    return chunks


def _split_dbml(document: dict[str, str]) -> list[dict[str, str]]:
    """One chunk per ``Table`` block, plus chunks of ``Ref`` lines."""
    chunks: list[dict[str, str]] = []
    table_lines: list[str] = []
    table_name = ""
    refs: list[str] = []

    def flush_table() -> None:
        if table_name and table_lines:
            header = (
                f"Table {table_name} (dbo) - column definitions, data types "
                f"and primary key."
            )
            chunks.append(
                {
                    "source": document["source"],
                    "heading": table_name,
                    "text": header + "\n" + "\n".join(table_lines).strip(),
                }
            )

    for line in document["text"].splitlines():
        start = _DBML_TABLE.match(line.strip())
        if start:
            flush_table()
            table_name = start.group(1).replace("dbo.", "")
            table_lines = [line.strip()]
            continue
        if table_name:
            table_lines.append(line)
            if line.strip() == "}":
                flush_table()
                table_name = ""
                table_lines = []
            continue
        if line.strip().startswith("Ref "):
            refs.append(line.strip())

    for index in range(0, len(refs), _REFS_PER_CHUNK):
        part = refs[index:index + _REFS_PER_CHUNK]
        header = (
            "Database relationships between tables (documented; the schema "
            "declares no foreign-key constraints):"
        )
        chunks.append(
            {
                "source": document["source"],
                "heading": f"Relationships {index + 1}-{index + len(part)}",
                "text": header + "\n" + "\n".join(part),
            }
        )
    return chunks


def _sql_statements(text: str) -> list[str]:
    """Split a SQL Server script into statements on ``GO`` batch separators."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in text.splitlines():
        if line.strip().upper() == "GO":
            statement = "\n".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
        else:
            buffer.append(line)
    statement = "\n".join(buffer).strip()
    if statement:
        statements.append(statement)
    return statements


def _read_quoted(body: str, index: int) -> tuple[str, int]:
    """Read a quoted SQL string and return ``(value, next_index)``."""
    index += 1  # skip the opening quote
    parts: list[str] = []
    while index < len(body):
        char = body[index]
        if char == "'":
            if index + 1 < len(body) and body[index + 1] == "'":
                parts.append("'")
                index += 2
                continue
            index += 1
            break
        parts.append(char)
        index += 1
    return "".join(parts), index


def _parse_sql_rows(body: str) -> list[list[str]]:
    """Parse one or more ``VALUES`` tuples, keeping raw values exact."""
    rows: list[list[str]] = []
    index, length = 0, len(body)

    while True:
        while index < length and body[index] != "(":
            index += 1
        if index >= length:
            break

        index += 1
        row: list[str] = []
        while index < length:
            while index < length and body[index] in " \t\r\n":
                index += 1
            if index >= length:
                break
            if body[index] == ")":
                index += 1
                break

            if body[index] in "Nn" and index + 1 < length and body[index + 1] == "'":
                value, index = _read_quoted(body, index + 1)
                row.append(value)
            elif body[index] == "'":
                value, index = _read_quoted(body, index)
                row.append(value)
            else:
                start, depth = index, 0
                while index < length:
                    char = body[index]
                    if char == "(":
                        depth += 1
                    elif char == ")":
                        if depth == 0:
                            break
                        depth -= 1
                    elif char == "," and depth == 0:
                        break
                    index += 1
                row.append(body[start:index].strip())

            while index < length and body[index] in " \t\r\n":
                index += 1
            if index < length and body[index] == ",":
                index += 1
                continue
            if index < length and body[index] == ")":
                index += 1
                break

        rows.append(row)

        while index < length and body[index] in " \t\r\n;":
            index += 1
        if index < length and body[index] == ",":
            index += 1
            continue
        break

    return rows


def _sql_row_text(columns: list[str], values: list[str]) -> str:
    """Render one record as ``Column=value | Column=value`` on a single line."""
    cells = []
    for name, value in zip(columns, values):
        clean = value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
        cells.append(f"{name}={clean}")
    return " | ".join(cells)


def _split_sql(document: dict[str, str]) -> list[dict[str, str]]:
    """Chunk master-data ``INSERT`` statements one table at a time.

    Every chunk repeats the table name, source file and column names so the
    table and its records can be retrieved together.
    """
    source = document["source"]
    table_columns: dict[str, list[str]] = {}
    table_rows: dict[str, list[list[str]]] = {}

    for statement in _sql_statements(document["text"]):
        if not statement.lstrip().upper().startswith("INSERT"):
            continue
        match = _SQL_INSERT.match(statement)
        if not match:
            logger.warning("%s: skipped unrecognised statement", source)
            continue

        table = match.group(1)
        columns = [column.strip().strip("[]") for column in match.group(2).split(",")]
        known_columns = table_columns.setdefault(table, columns)
        if known_columns != columns:
            logger.warning("%s: %s has inconsistent columns; statement skipped", source, table)
            continue

        rows = table_rows.setdefault(table, [])
        for values in _parse_sql_rows(statement[match.end():]):
            if len(values) != len(columns):
                logger.warning(
                    "%s: %s skipped malformed record (%d values for %d columns)",
                    source, table, len(values), len(columns),
                )
                continue
            rows.append(values)

    chunks: list[dict[str, str]] = []
    for table, rows in table_rows.items():
        columns = table_columns[table]
        logger.info("%s: %s - parsed %d record(s)", source, table, len(rows))

        chunks.append(
            {
                "source": source,
                "heading": table,
                "text": (
                    f"Master data table: {table} (dbo)\n"
                    f"Source: {source}\n"
                    f"Columns: {', '.join(columns)}\n"
                    f"Records: {len(rows)}"
                ),
            }
        )

        start = 0
        while start < len(rows):
            lines: list[str] = []
            length = 0
            while start + len(lines) < len(rows):
                line = _sql_row_text(columns, rows[start + len(lines)])
                if lines and length + len(line) + 1 > _SQL_MAX_CHARS:
                    break
                lines.append(line)
                length += len(line) + 1

            first = start + 1
            last = start + len(lines)
            header = (
                f"Master data table: {table} (dbo)\n"
                f"Source: {source}\n"
                f"Columns: {', '.join(columns)}\n"
                f"Rows {first}-{last} of {len(rows)}:\n"
            )
            chunks.append(
                {
                    "source": source,
                    "heading": table,
                    "text": header + "\n".join(lines),
                }
            )
            start = last

    return chunks


def split_documents(documents: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return chunk dicts with ``source``, ``heading`` and ``text``."""
    chunks: list[dict[str, str]] = []
    for document in documents:
        if document["source"].lower().endswith(".dbml"):
            chunks.extend(_split_dbml(document))
            continue
        if document["source"].lower().endswith(".sql"):
            chunks.extend(_split_sql(document))
            continue
        for heading, body in _sections(document["text"]):
            for part in _split_body(body):
                chunks.append(
                    {
                        "source": document["source"],
                        "heading": heading,
                        "text": part.strip(),
                    }
                )
    return chunks
