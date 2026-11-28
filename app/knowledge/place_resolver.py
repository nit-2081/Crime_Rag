"""Resolve a place name the user typed to the master that stores it.

FIR-registration geography is stored as numeric codes on ``tblCADB_PCI``
(``FIR_State``, ``FIR_District``), and the readable names live in the ``State``
and ``District`` masters. A user writes "Delhi", which is a *state* in this
database, while the only matching district is "New Delhi". Binding that name to
``District`` would silently return no rows, so the name is resolved against the
real master data before the planner binds it.

The index is read once per process and cached. Any database problem degrades to
``None`` so planning keeps its previous behaviour instead of failing.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import text

from app.database.connection import get_engine


@dataclass(frozen=True)
class PlaceBinding:
    """The master table a place name belongs to."""

    level: str  # "state" | "district"
    name: str  # canonical name as stored in the master
    state_code: int | None = None


@lru_cache(maxsize=1)
def _place_index() -> tuple[dict[str, str], dict[str, tuple[str, int]]] | None:
    try:
        with get_engine().connect() as connection:
            states = {
                str(name).strip().casefold(): str(name).strip()
                for (name,) in connection.execute(
                    text("SELECT State_Name FROM State")
                )
            }
            districts = {
                str(name).strip().casefold(): (str(name).strip(), int(state_code))
                for name, state_code in connection.execute(
                    text("SELECT District_Name, State_Code FROM District")
                )
            }
    except Exception:
        return None
    return states, districts


def resolve_place(value: str | None) -> PlaceBinding | None:
    """Return the dimension a place name belongs to, or ``None`` when unknown.

    A name that is both a state and a district is reported as unresolved so the
    caller keeps whatever the interpretation decided instead of guessing.
    """
    if not value or not value.strip():
        return None

    index = _place_index()
    if index is None:
        return None

    states, districts = index
    key = value.strip().casefold()
    state = states.get(key)
    district = districts.get(key)

    if state is not None and district is not None:
        return None
    if state is not None:
        return PlaceBinding(level="state", name=state)
    if district is not None:
        name, state_code = district
        return PlaceBinding(level="district", name=name, state_code=state_code)
    return None


def clear_cache() -> None:
    """Drop the cached master data (used after a schema/data reload)."""
    _place_index.cache_clear()
