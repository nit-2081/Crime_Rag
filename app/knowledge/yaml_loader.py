"""Loaders for the YAML knowledge files.

``metadata.yml`` holds table and column descriptions, aliases and coded-value
notes. ``business_rules.yml`` holds domain rules and interpretation guidance.

These files are authoritative, human-maintainable knowledge. The loaders are
deterministic and tolerant of missing files (returning empty structures) so the
rest of the system degrades gracefully before the files are populated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

KNOWLEDGE_BASE_DIR = Path(__file__).resolve().parents[2] / "knowledge_base"
DEFAULT_METADATA_PATH = KNOWLEDGE_BASE_DIR / "metadata.yml"
DEFAULT_RULES_PATH = KNOWLEDGE_BASE_DIR / "business_rules.yml"


@dataclass
class ColumnMetadata:
    name: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    example: str | None = None
    null_pct: float | None = None
    master_table: str | None = None
    master_column: str | None = None


@dataclass
class TableMetadata:
    name: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    is_core: bool = False
    is_lookup: bool = False
    row_count: int | None = None
    indexes: list[dict[str, Any]] = field(default_factory=list)
    columns: dict[str, ColumnMetadata] = field(default_factory=dict)

    def get_column(self, name: str) -> ColumnMetadata | None:
        lowered = name.lower()
        for key, col in self.columns.items():
            if key.lower() == lowered:
                return col
        return None


@dataclass
class KnowledgeMetadata:
    tables: dict[str, TableMetadata] = field(default_factory=dict)
    verified_relationships: list[dict[str, Any]] = field(default_factory=list)
    verified_composite_relationships: list[dict[str, Any]] = field(default_factory=list)

    def get_table(self, name: str) -> TableMetadata | None:
        lowered = name.lower()
        for key, table in self.tables.items():
            if key.lower() == lowered:
                return table
        return None


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data or {}


def load_metadata(path: Path = DEFAULT_METADATA_PATH) -> KnowledgeMetadata:
    data = _read_yaml(path)
    metadata = KnowledgeMetadata(
        verified_relationships=list(
            data.get("verified_relationships", []) or []
        ),
        verified_composite_relationships=list(
            data.get("verified_composite_relationships", []) or []
        )
    )

    tables = data.get("tables", {}) or {}
    for table_name, table_data in tables.items():
        table_data = table_data or {}
        columns: dict[str, ColumnMetadata] = {}
        for col_name, col_data in (table_data.get("columns", {}) or {}).items():
            col_data = col_data or {}
            columns[col_name] = ColumnMetadata(
                name=col_name,
                description=col_data.get("description", "") or "",
                aliases=list(col_data.get("aliases", []) or []),
                example=col_data.get("example"),
                null_pct=col_data.get("null_pct"),
                master_table=col_data.get("master_table"),
                master_column=col_data.get("master_column"),
            )
        metadata.tables[table_name] = TableMetadata(
            name=table_name,
            description=table_data.get("description", "") or "",
            aliases=list(table_data.get("aliases", []) or []),
            is_core=bool(table_data.get("is_core", False)),
            is_lookup=bool(table_data.get("is_lookup", False)),
            row_count=table_data.get("row_count"),
            indexes=list(table_data.get("indexes", []) or []),
            columns=columns,
        )
    return metadata


def load_business_rules(path: Path = DEFAULT_RULES_PATH) -> list[str]:
    data = _read_yaml(path)
    rules = data.get("business_rules", []) or []
    return [str(rule) for rule in rules]


def load_domain_terms(path: Path = DEFAULT_RULES_PATH) -> dict[str, str]:
    """Load the optional domain terminology map from the rules file."""
    data = _read_yaml(path)
    terms = data.get("domain_terms", {}) or {}
    return {str(k): str(v) for k, v in terms.items()}


if __name__ == "__main__":
    meta = load_metadata()
    rules = load_business_rules()
    core = [t for t in meta.tables.values() if t.is_core]
    lookup = [t for t in meta.tables.values() if t.is_lookup]
    print(f"Metadata tables: {len(meta.tables)} (core={len(core)}, lookup={len(lookup)})")
    print(f"Business rules: {len(rules)}")
