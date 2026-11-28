"""Unified schema catalog.

Merges three deterministic sources into one queryable view:

* DBML structure (tables, columns, types, primary keys) - authoritative.
* YAML metadata (descriptions, aliases, core/lookup flags).
* Relationships, resolved in two tiers:
    - analyst-declared, from the dataset profile ``MasterTable`` notes
      (high confidence);
    - name-inferred, from ``*_ID`` / ``*Code`` columns matching a primary-key
      column elsewhere (lower confidence), used only as a fallback.

No LLM is involved. The catalog is the structural authority the Plan Validator
and retrieval layers build on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.knowledge.dataset_profile import DatasetProfile, load_dataset_profile
from app.knowledge.dbml_parser import ParsedSchema, ParsedTable, parse_dbml_file
from app.knowledge.yaml_loader import KnowledgeMetadata, load_metadata

RelationshipSource = str  # "analyst" | "inferred"


@dataclass
class Relationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    source: RelationshipSource
    confidence: float
    note: str = ""

    def key(self) -> tuple[str, str, str, str]:
        return (
            self.from_table.lower(),
            self.from_column.lower(),
            self.to_table.lower(),
            self.to_column.lower(),
        )


@dataclass
class CompositeRelationship:
    """A join that needs more than one column pair (e.g. State + District)."""

    from_table: str
    to_table: str
    pairs: list[tuple[str, str]]
    source: RelationshipSource
    confidence: float
    note: str = ""

    def key(self) -> tuple[str, str, tuple[tuple[str, str], ...]]:
        return (
            self.from_table.lower(),
            self.to_table.lower(),
            tuple((a.lower(), b.lower()) for a, b in self.pairs),
        )


@dataclass
class CatalogColumn:
    name: str
    data_type: str
    is_primary_key: bool
    is_nullable: bool
    description: str = ""
    example: str | None = None
    null_pct: float | None = None


@dataclass
class CatalogTable:
    name: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    is_core: bool = False
    is_lookup: bool = False
    row_count: int = 0
    indexes: list[dict] = field(default_factory=list)
    columns: dict[str, CatalogColumn] = field(default_factory=dict)

    @property
    def primary_key_columns(self) -> list[str]:
        return [c.name for c in self.columns.values() if c.is_primary_key]

    def get_column(self, name: str) -> CatalogColumn | None:
        lowered = name.lower()
        for key, col in self.columns.items():
            if key.lower() == lowered:
                return col
        return None


# Columns ending in these suffixes are candidate foreign keys for inference.
_FK_SUFFIX_RE = re.compile(r"(?:_?ID|_?Code|_?Codes)$", re.IGNORECASE)
# Used to compare a prefixed reference with a key column, e.g. FIR_PS / PS_Code.
_KEY_SUFFIX_RE = re.compile(r"_(?:code|codes|id|ids)$", re.IGNORECASE)
_KEY_PREFIX_RE = re.compile(r"^(?:fir|case|crime|arrest)_", re.IGNORECASE)


def _column_stem(name: str) -> str:
    """Reduce a key column name to the entity it identifies."""
    stem = _KEY_SUFFIX_RE.sub("", name.strip())
    stem = _KEY_PREFIX_RE.sub("", stem)
    return stem.lower()


# Text types that can hold a readable lookup label (e.g. District_Name).
_LABEL_TEXT_TYPES = {"char", "varchar", "nchar", "nvarchar", "text", "ntext"}


def _base_sql_type(data_type: str) -> str:
    return data_type.split("(")[0].strip().lower()


# Columns that are too generic to infer safely on their own.
_GENERIC_NAMES = {"id", "sno", "code", "status", "createdby", "updatedby"}

# Surrogate keys shared by many tables that all identify the same entity, mapped
# to the analyst-declared master table. Pairwise matching would infer a clique.
_SHARED_KEY_HUBS = {"pid": "tblCADB_Personal"}


class SchemaCatalog:
    def __init__(
        self,
        schema: ParsedSchema,
        metadata: KnowledgeMetadata,
        profile: DatasetProfile,
    ) -> None:
        self._schema = schema
        self._metadata = metadata
        self._profile = profile
        self.tables: dict[str, CatalogTable] = {}
        self.relationships: list[Relationship] = []
        self.composite_relationships: list[CompositeRelationship] = []
        self._build_tables()
        self._resolve_relationships()

    # ---- table assembly -------------------------------------------------

    def _build_tables(self) -> None:
        for name, parsed in self._schema.tables.items():
            meta = self._metadata.get_table(name)
            columns: dict[str, CatalogColumn] = {}
            for col in parsed.columns:
                col_meta = meta.get_column(col.name) if meta else None
                columns[col.name] = CatalogColumn(
                    name=col.name,
                    data_type=col.data_type,
                    is_primary_key=col.is_primary_key,
                    is_nullable=col.is_nullable,
                    description=col_meta.description if col_meta else "",
                    example=col_meta.example if col_meta else None,
                    null_pct=col_meta.null_pct if col_meta else None,
                )
            self.tables[name] = CatalogTable(
                name=name,
                description=meta.description if meta else "",
                aliases=meta.aliases if meta else [],
                is_core=meta.is_core if meta else False,
                is_lookup=meta.is_lookup if meta else False,
                row_count=parsed.row_count,
                indexes=meta.indexes if meta else [],
                columns=columns,
            )

    # ---- relationship resolution ---------------------------------------

    def _resolve_relationships(self) -> None:
        seen: set[tuple[str, str, str, str]] = set()

        for rel in self._verified_relationships():
            if rel.key() not in seen and self._relationship_is_valid(rel):
                seen.add(rel.key())
                self.relationships.append(rel)

        for rel in self._analyst_relationships():
            if rel.key() not in seen and self._relationship_is_valid(rel):
                seen.add(rel.key())
                self.relationships.append(rel)

        for rel in self._inferred_relationships():
            if rel.key() not in seen and self._relationship_is_valid(rel):
                seen.add(rel.key())
                self.relationships.append(rel)

        seen_composite: set[tuple[str, str, tuple[tuple[str, str], ...]]] = set()
        for rel in self._verified_composite_relationships():
            if rel.key() not in seen_composite:
                seen_composite.add(rel.key())
                self.composite_relationships.append(rel)

        for rel in self._composite_relationships():
            if rel.key() not in seen_composite:
                seen_composite.add(rel.key())
                self.composite_relationships.append(rel)

        for rel in self._prefixed_composite_relationships():
            if rel.key() not in seen_composite:
                seen_composite.add(rel.key())
                self.composite_relationships.append(rel)

    def _verified_relationships(self):
        """Load explicit catalog-verified single-column relationships."""
        for item in self._metadata.verified_relationships:
            source = self.get_table(str(item.get("from_table", "")))
            target = self.get_table(str(item.get("to_table", "")))
            from_column = str(item.get("from_column", ""))
            to_column = str(item.get("to_column", ""))
            if (
                source is None
                or target is None
                or source.get_column(from_column) is None
                or target.get_column(to_column) is None
                or not target.get_column(to_column).is_primary_key
            ):
                continue
            yield Relationship(
                from_table=source.name,
                from_column=from_column,
                to_table=target.name,
                to_column=to_column,
                source="analyst",
                confidence=1.0,
                note=str(item.get("note", "Explicitly verified relationship.")),
            )

    def _relationship_is_valid(self, rel: Relationship) -> bool:
        from_table = self.get_table(rel.from_table)
        to_table = self.get_table(rel.to_table)
        if not from_table or not to_table:
            return False
        source_column = from_table.get_column(rel.from_column)
        if not source_column:
            return False
        if not to_table.get_column(rel.to_column):
            return False
        return True

    def _analyst_relationships(self):
        for table in self._profile.tables.values():
            for col in table.columns:
                if not col.master_table:
                    continue
                target = self.get_table(col.master_table)
                if not target:
                    continue
                to_column = col.master_column
                if not to_column or not target.get_column(to_column):
                    # Fall back to the master table's single-column PK.
                    pks = target.primary_key_columns
                    to_column = pks[0] if len(pks) == 1 else to_column
                if not to_column:
                    continue
                yield Relationship(
                    from_table=table.name,
                    from_column=col.name,
                    to_table=target.name,
                    to_column=to_column,
                    source="analyst",
                    confidence=0.95,
                    note="Declared in dataset profile MasterTable note.",
                )

    def _pk_index(self) -> dict[str, list[tuple[str, str]]]:
        """Map lowercased single-column PK name -> [(table, column)]."""
        index: dict[str, list[tuple[str, str]]] = {}
        for table in self.tables.values():
            pks = table.primary_key_columns
            if len(pks) != 1:
                continue
            index.setdefault(pks[0].lower(), []).append((table.name, pks[0]))
        return index

    def _inferred_relationships(self):
        pk_index = self._pk_index()
        declared_sources = {
            (rel.from_table.lower(), rel.from_column.lower())
            for rel in self.relationships
            if rel.source == "analyst"
        }
        for table in self.tables.values():
            for col_name, col in table.columns.items():
                # An analyst mapping is authoritative for this source column.
                # Do not infer extra targets merely because another lookup has
                # a same-named key (e.g. CrimeMajorCode vs OccurrenceMajorCode).
                if (table.name.lower(), col_name.lower()) in declared_sources:
                    continue
                if col_name.lower() in _GENERIC_NAMES:
                    continue

                hub_name = _SHARED_KEY_HUBS.get(col_name.lower())
                if hub_name is not None:
                    # PID is the primary key of 73 tables; they all identify the
                    # same person. Linking every pair would create a near-clique,
                    # so shared keys are anchored to their analyst-declared
                    # master instead of being matched pairwise.
                    if table.name.lower() == hub_name.lower():
                        continue
                    hub = self.get_table(hub_name)
                    if hub is None or hub.get_column(col_name) is None:
                        continue
                    yield Relationship(
                        from_table=table.name,
                        from_column=col_name,
                        to_table=hub.name,
                        to_column=col_name,
                        source="inferred",
                        confidence=0.55,
                        note="Shared person key; anchored to the person master.",
                    )
                    continue

                if col.is_primary_key and len(table.primary_key_columns) == 1:
                    # A table's own single-column identity is not a reference.
                    # A *component* of a composite key can be one, though
                    # (e.g. PS.State_Code -> State.State_Code).
                    continue
                if not _FK_SUFFIX_RE.search(col_name):
                    continue
                targets = pk_index.get(col_name.lower())
                if not targets:
                    continue
                for target_table, target_col in targets:
                    if target_table == table.name:
                        continue
                    yield Relationship(
                        from_table=table.name,
                        from_column=col_name,
                        to_table=target_table,
                        to_column=target_col,
                        source="inferred",
                        confidence=0.5,
                        note="Inferred from matching column/primary-key name.",
                    )

    def _composite_relationships(self):
        """Complete analyst-declared links to composite-key targets.

        ``PS`` is keyed by State_Code + District_Code + PS_Code and ``District``
        by State_Code + District_Code, so a join needs both pairs. The database
        has no foreign keys. Column-name coincidence alone is not sufficient;
        require an analyst-declared source-to-target relationship first.
        """
        for table in self.tables.values():
            lowered = {name.lower(): name for name in table.columns}
            for target in self.tables.values():
                if target.name == table.name:
                    continue
                target_pks = target.primary_key_columns
                if len(target_pks) < 2:
                    continue
                # Column-name coincidence is not enough to infer a semantic
                # composite relationship. Require an analyst-declared edge from
                # this source table to this target; verified explicit composites
                # are loaded separately.
                if not any(
                    rel.source == "analyst"
                    and rel.from_table.lower() == table.name.lower()
                    and rel.to_table.lower() == target.name.lower()
                    for rel in self.relationships
                ):
                    continue
                if any(pk.lower() in _GENERIC_NAMES for pk in target_pks):
                    # (PID, SNo) style keys are not references; SNo alone is a
                    # row counter that appears in almost every table.
                    continue
                if not all(pk.lower() in lowered for pk in target_pks):
                    continue
                pairs = [(lowered[pk.lower()], pk) for pk in target_pks]
                yield CompositeRelationship(
                    from_table=table.name,
                    to_table=target.name,
                    pairs=pairs,
                    source="inferred",
                    confidence=0.55,
                    note="All composite key columns are present on both tables.",
                )

    def _verified_composite_relationships(self):
        """Load explicit composite-key mappings verified against schema/data."""
        for item in self._metadata.verified_composite_relationships:
            source = self.get_table(str(item.get("from_table", "")))
            target = self.get_table(str(item.get("to_table", "")))
            raw_pairs = item.get("pairs", []) or []
            if source is None or target is None or len(raw_pairs) < 2:
                continue
            pairs: list[tuple[str, str]] = []
            for pair in raw_pairs:
                source_column = str(pair.get("from_column", ""))
                target_column = str(pair.get("to_column", ""))
                if not source.get_column(source_column) or not target.get_column(target_column):
                    pairs = []
                    break
                pairs.append((source_column, target_column))
            if len(pairs) != len(raw_pairs):
                continue
            yield CompositeRelationship(
                from_table=source.name,
                to_table=target.name,
                pairs=pairs,
                source="analyst",
                confidence=1.0,
                note=str(item.get("note", "Verified composite relationship.")),
            )

    def _verified_composite_relationships(self):
        """Load explicitly verified composite keys from metadata.yml."""
        for item in self._metadata.verified_composite_relationships:
            from_table = self.get_table(str(item.get("from_table", "")))
            to_table = self.get_table(str(item.get("to_table", "")))
            raw_pairs = item.get("pairs", []) or []
            if from_table is None or to_table is None or not raw_pairs:
                continue
            pairs: list[tuple[str, str]] = []
            valid = True
            for pair in raw_pairs:
                from_column = str(pair.get("from_column", ""))
                to_column = str(pair.get("to_column", ""))
                if (
                    not from_table.get_column(from_column)
                    or not to_table.get_column(to_column)
                ):
                    valid = False
                    break
                pairs.append((from_column, to_column))
            if not valid or len(pairs) < 2:
                continue
            yield CompositeRelationship(
                from_table=from_table.name,
                to_table=to_table.name,
                pairs=pairs,
                source="analyst",
                confidence=1.0,
                note=str(item.get("note", "Explicitly verified composite relationship.")),
            )

    def _prefixed_composite_relationships(self):
        """Complete a single-column analyst join into the target's full key.

        ``tblCADB_PCI`` declares ``FIR_PS -> PS.PS_Code``, but ``PS_Code`` is
        only unique within a district (842 distinct values over 21,509 rows).
        Joining on it alone multiplies case rows across districts. The same
        table also carries ``FIR_State`` and ``FIR_District``, which complete
        ``PS``'s primary key. Matching the column stems recovers the correct
        composite join without inventing a relationship the analyst did not
        already imply.

        Only pairs that already have an analyst relationship are considered, so
        this completes declared joins rather than guessing new ones.
        """
        declared_pairs = {
            frozenset((r.from_table.lower(), r.to_table.lower()))
            for r in self.relationships
            if r.source == "analyst"
        }
        if not declared_pairs:
            return

        for table in self.tables.values():
            stems = {}
            for name in table.columns:
                stems.setdefault(_column_stem(name), []).append(name)
            for target in self.tables.values():
                if target.name == table.name:
                    continue
                target_pks = target.primary_key_columns
                target_pks = target.primary_key_columns
                if len(target_pks) < 2:
                    continue
                pair_key = frozenset(
                    (table.name.lower(), target.name.lower())
                )
                if pair_key not in declared_pairs:
                    continue
                pairs: list[tuple[str, str]] = []
                for pk in target_pks:
                    candidates = stems.get(_column_stem(pk), [])
                    if len(candidates) != 1:
                        pairs = []
                        break
                    pairs.append((candidates[0], pk))
                if not pairs:
                    continue
                yield CompositeRelationship(
                    from_table=table.name,
                    to_table=target.name,
                    pairs=pairs,
                    source="inferred",
                    confidence=0.7,
                    note=(
                        "Completes a declared join with the target's full "
                        "composite key (prefix-stem match)."
                    ),
                )

    # ---- lookups --------------------------------------------------------
    def get_table(self, name: str) -> CatalogTable | None:
        if name in self.tables:
            return self.tables[name]
        lowered = name.lower()
        for key, table in self.tables.items():
            if key.lower() == lowered:
                return table
        return None

    def relationships_for(self, table_name: str) -> list[Relationship]:
        lowered = table_name.lower()
        return [
            r
            for r in self.relationships
            if r.from_table.lower() == lowered or r.to_table.lower() == lowered
        ]

    def lookup_for_column(
        self, table_name: str, column_name: str
    ) -> tuple[str, str, str] | None:
        """Resolve a coded column to its lookup (table, code column, label).

        A coded column references a lookup table via a relationship whose target
        is flagged ``is_lookup``. The label is that lookup's single readable text
        column (e.g. District.District_Name). Returns ``None`` when no single,
        unambiguous lookup with a text label exists.
        """
        source = self.get_table(table_name)
        if source is None or source.get_column(column_name) is None:
            return None

        source_l = table_name.lower()
        column_l = column_name.lower()
        for rel in self.relationships:
            if (
                rel.from_table.lower() != source_l
                or rel.from_column.lower() != column_l
            ):
                continue
            lookup = self.get_table(rel.to_table)
            if lookup is None or not lookup.is_lookup:
                continue
            label = self._label_column(lookup)
            if label is None:
                continue
            return lookup.name, rel.to_column, label
        return None

    @staticmethod
    def _label_column(lookup: CatalogTable) -> str | None:
        """Resolve the readable label, avoiding text status/flag columns."""
        text_columns = [
            col.name
            for col in lookup.columns.values()
            if not col.is_primary_key
            and _base_sql_type(col.data_type) in _LABEL_TEXT_TYPES
        ]
        described_labels = [
            col.name
            for col in lookup.columns.values()
            if not col.is_primary_key
            and _base_sql_type(col.data_type) in _LABEL_TEXT_TYPES
            and (
                "human-readable label" in col.description.lower()
                or col.name.lower().endswith(("name", "detail", "label"))
            )
        ]
        if len(described_labels) == 1:
            return described_labels[0]
        if len(text_columns) == 1:
            return text_columns[0]
        return None

    @property
    def core_tables(self) -> list[CatalogTable]:
        return [t for t in self.tables.values() if t.is_core]

    @property
    def lookup_tables(self) -> list[CatalogTable]:
        return [t for t in self.tables.values() if t.is_lookup]

    def stats(self) -> dict:
        analyst = sum(1 for r in self.relationships if r.source == "analyst")
        inferred = sum(1 for r in self.relationships if r.source == "inferred")
        return {
            "tables": len(self.tables),
            "core_tables": len(self.core_tables),
            "lookup_tables": len(self.lookup_tables),
            "relationships_total": len(self.relationships),
            "relationships_analyst": analyst,
            "relationships_inferred": inferred,
        }


@lru_cache
def get_catalog() -> SchemaCatalog:
    return SchemaCatalog(
        schema=parse_dbml_file(),
        metadata=load_metadata(),
        profile=load_dataset_profile(),
    )


if __name__ == "__main__":
    catalog = get_catalog()
    import json

    print(json.dumps(catalog.stats(), indent=2))
    print("\nSample analyst relationships:")
    for rel in [r for r in catalog.relationships if r.source == "analyst"][:8]:
        print(
            f"  {rel.from_table}.{rel.from_column} -> "
            f"{rel.to_table}.{rel.to_column} ({rel.confidence})"
        )
