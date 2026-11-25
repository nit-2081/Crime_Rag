"""Reader for the analyst-provided dataset profile spreadsheet.

The spreadsheet (``dataset details.xlsx``) contains:

* ``TableName`` sheet: every table with a row count.
* One detail sheet per core table, with per-column statistics (null %, an
  example value) and a free-text ``MasterTable`` note that documents the
  relationship to a lookup/master table.

The ``MasterTable`` notes are hand-written and inconsistently formatted
(e.g. "cloumn named as", "coulmn", extra spaces). The parser here is tolerant
of those variants and extracts ``(master_table, master_column)`` pairs.

This is the authoritative source for analyst-declared relationships, since the
database itself declares no foreign keys.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl

# Default location of the spreadsheet relative to the repository parent.
DEFAULT_PROFILE_PATH = (
    Path(__file__).resolve().parents[3] / "dataset details.xlsx"
)

_TABLE_SHEET = "TableName"

# Matches "dbo.CrimeMajor - Column named as MajorCode" and its typo variants.
_MASTER_RE = re.compile(
    r"dbo\.(?P<table>\w+)\s*"
    r"(?:-\s*c[a-z]*n?\s*named\s*as\s*(?P<column>\w+))?",
    re.IGNORECASE,
)
_PRIMARY_KEY_MARKERS = ("primary key",)
_NO_MASTER_MARKERS = ("no master table", "no master", "none")


@dataclass
class ProfileColumn:
    name: str
    null_pct: float | None = None
    example: str | None = None
    is_primary_key: bool = False
    master_table: str | None = None
    master_column: str | None = None
    raw_master: str | None = None


@dataclass
class ProfileTable:
    name: str
    columns: list[ProfileColumn] = field(default_factory=list)

    def get_column(self, name: str) -> ProfileColumn | None:
        lowered = name.lower()
        for col in self.columns:
            if col.name.lower() == lowered:
                return col
        return None


@dataclass
class DatasetProfile:
    row_counts: dict[str, int] = field(default_factory=dict)
    tables: dict[str, ProfileTable] = field(default_factory=dict)

    @property
    def core_table_names(self) -> list[str]:
        return list(self.tables.keys())


def _parse_master(raw: object) -> tuple[bool, str | None, str | None, str | None]:
    """Return (is_pk, master_table, master_column, raw_text)."""
    if raw is None:
        return False, None, None, None
    text = str(raw).strip()
    lowered = text.lower()

    if any(marker in lowered for marker in _PRIMARY_KEY_MARKERS):
        return True, None, None, text
    if any(lowered == marker or lowered.startswith(marker) for marker in _NO_MASTER_MARKERS):
        return False, None, None, text
    if "dbo." not in lowered:
        return False, None, None, text

    match = _MASTER_RE.search(text)
    if not match:
        return False, None, None, text
    return False, match.group("table"), match.group("column"), text


def load_dataset_profile(path: Path = DEFAULT_PROFILE_PATH) -> DatasetProfile:
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    profile = DatasetProfile()

    # Row counts from the index sheet.
    if _TABLE_SHEET in workbook.sheetnames:
        sheet = workbook[_TABLE_SHEET]
        for row in sheet.iter_rows(min_row=2, values_only=True):
            if not row or len(row) < 3 or row[1] is None:
                continue
            name = str(row[1]).strip()
            try:
                profile.row_counts[name] = int(row[2] or 0)
            except (TypeError, ValueError):
                profile.row_counts[name] = 0

    # Per-table detail sheets.
    for sheet_name in workbook.sheetnames:
        if sheet_name == _TABLE_SHEET:
            continue
        sheet = workbook[sheet_name]
        table = ProfileTable(name=sheet_name)
        # Row 1 = "Table name = ...", row 2 = header, data from row 3.
        for row in sheet.iter_rows(min_row=3, values_only=True):
            if not row or len(row) < 2 or row[1] is None:
                continue
            col_name = str(row[1]).strip()
            null_pct = row[5] if len(row) > 5 else None
            example = row[6] if len(row) > 6 else None
            raw_master = row[7] if len(row) > 7 else None

            is_pk, m_table, m_col, raw = _parse_master(raw_master)
            try:
                null_val = float(null_pct) if null_pct is not None else None
            except (TypeError, ValueError):
                null_val = None

            table.columns.append(
                ProfileColumn(
                    name=col_name,
                    null_pct=null_val,
                    example=str(example)[:60] if example is not None else None,
                    is_primary_key=is_pk,
                    master_table=m_table,
                    master_column=m_col,
                    raw_master=str(raw) if raw else None,
                )
            )
        profile.tables[sheet_name] = table

    workbook.close()
    return profile


if __name__ == "__main__":
    prof = load_dataset_profile()
    print(f"Row counts: {len(prof.row_counts)} tables")
    print(f"Core detail tables: {len(prof.tables)}")
    edges = sum(
        1
        for t in prof.tables.values()
        for c in t.columns
        if c.master_table
    )
    unparsed = [
        (t.name, c.name, c.raw_master)
        for t in prof.tables.values()
        for c in t.columns
        if c.raw_master
        and "dbo." in c.raw_master.lower()
        and not c.master_table
    ]
    print(f"Analyst-declared relationship edges: {edges}")
    print(f"Unparsed dbo. notes: {len(unparsed)}")
    for row in unparsed:
        print("  UNPARSED:", row)
