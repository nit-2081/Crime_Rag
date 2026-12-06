"""Verify SQL Server connectivity and retrieve the Gender master table.

Run from the project root with the project virtual environment:

    pyvenv\\Scripts\\python.exe scripts\\verify_database.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database.connection import (  # noqa: E402
    DatabaseError,
    check_connection,
    fetch_all,
)

GENDER_QUERY = "SELECT GenderCode, GenderName FROM dbo.Gender ORDER BY GenderCode"


def main() -> int:
    try:
        check_connection()
        print("SQL Server connection OK")
        rows = fetch_all(GENDER_QUERY)
    except DatabaseError as exc:
        print(f"Database verification failed: {exc}")
        return 1

    print(f"Retrieved {len(rows)} dbo.Gender record(s):")
    for row in rows:
        print(f"  GenderCode={row['GenderCode']} | GenderName={row['GenderName']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
