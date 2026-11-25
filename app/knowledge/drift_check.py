"""Schema drift detection.

Compares the declared DBML (``schema.dbml``) against the live SQL Server
catalog and reports differences. It never rewrites the DBML: DBML is the
maintained source, and drift is surfaced for a human to reconcile.

Excluded (log/AFIS) tables are ignored, matching the generation rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.knowledge.dbml_parser import parse_dbml_file
from app.knowledge.schema_introspector import introspect_schema


@dataclass
class DriftReport:
    tables_only_in_db: list[str] = field(default_factory=list)
    tables_only_in_dbml: list[str] = field(default_factory=list)
    columns_only_in_db: dict[str, list[str]] = field(default_factory=dict)
    columns_only_in_dbml: dict[str, list[str]] = field(default_factory=dict)
    type_mismatches: dict[str, list[str]] = field(default_factory=dict)

    @property
    def has_drift(self) -> bool:
        return any(
            [
                self.tables_only_in_db,
                self.tables_only_in_dbml,
                self.columns_only_in_db,
                self.columns_only_in_dbml,
                self.type_mismatches,
            ]
        )

    def summary(self) -> dict:
        return {
            "has_drift": self.has_drift,
            "tables_only_in_db": len(self.tables_only_in_db),
            "tables_only_in_dbml": len(self.tables_only_in_dbml),
            "tables_with_missing_columns_in_dbml": len(self.columns_only_in_db),
            "tables_with_extra_columns_in_dbml": len(self.columns_only_in_dbml),
            "tables_with_type_mismatches": len(self.type_mismatches),
        }


def check_drift() -> DriftReport:
    live_tables = {t.name: t for t in introspect_schema()}
    dbml = parse_dbml_file()
    dbml_tables = dbml.tables

    report = DriftReport()

    live_names = set(live_tables)
    dbml_names = set(dbml_tables)
    report.tables_only_in_db = sorted(live_names - dbml_names)
    report.tables_only_in_dbml = sorted(dbml_names - live_names)

    for name in sorted(live_names & dbml_names):
        live_cols = {c.name: c for c in live_tables[name].columns}
        dbml_cols = {c.name: c for c in dbml_tables[name].columns}

        missing = sorted(set(live_cols) - set(dbml_cols))
        extra = sorted(set(dbml_cols) - set(live_cols))
        if missing:
            report.columns_only_in_db[name] = missing
        if extra:
            report.columns_only_in_dbml[name] = extra

        mismatches: list[str] = []
        for col_name in sorted(set(live_cols) & set(dbml_cols)):
            live_type = live_cols[col_name].dbml_type().lower()
            dbml_type = dbml_cols[col_name].data_type.lower()
            if live_type != dbml_type:
                mismatches.append(
                    f"{col_name}: dbml={dbml_type} live={live_type}"
                )
        if mismatches:
            report.type_mismatches[name] = mismatches

    return report


if __name__ == "__main__":
    import json

    result = check_drift()
    print(json.dumps(result.summary(), indent=2))
    if result.has_drift:
        print("\nDrift detected (DBML is authoritative; reconcile manually):")
        for t in result.tables_only_in_db:
            print(f"  [DB only] {t}")
        for t in result.tables_only_in_dbml:
            print(f"  [DBML only] {t}")
        for t, cols in result.type_mismatches.items():
            print(f"  [type] {t}: {cols}")
    else:
        print("\nNo drift: DBML matches the live schema.")
