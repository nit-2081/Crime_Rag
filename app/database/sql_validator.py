"""Deterministic SQL validation (Phase 5).

Runs before execution and is the safety gate, since the application currently
uses the same database login for reads. It parses the statement with sqlglot's
T-SQL dialect rather than trusting a string prefix, then enforces:

* exactly one statement, and it must be ``SELECT`` (including ``WITH ... SELECT``);
* no data-changing or schema-changing construct, and no ``SELECT ... INTO``;
* no system catalogs, cross-database references or ``xp_``/``sp_`` calls;
* every table is one the plan (or its lookup joins) introduced;
* every column exists on an allowed table or is a generated alias;
* a ``TOP`` row cap no larger than the configured hard maximum.

A violation raises ``SQLValidationError``. Nothing is rewritten or dropped.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

from app.config.settings import get_settings
from app.knowledge.place_resolver import resolve_place
from app.knowledge.schema_catalog import SchemaCatalog, get_catalog
from app.schemas.query_models import QueryPlan
from app.schemas.sql_models import SQLStatement, SQLValidationError

_ALLOWED_SCHEMAS = {"dbo"}
_SYSTEM_SCHEMAS = {"sys", "information_schema"}
_FORBIDDEN_PREFIXES = ("xp_", "sp_")


def _fail(message: str) -> None:
    raise SQLValidationError(message)


def _allowed_tables(plan: QueryPlan) -> set[str]:
    allowed = {name.lower() for name in plan.tables}
    for item in plan.filters:
        if item.lookup_table:
            allowed.add(item.lookup_table.lower())
    return allowed


def _check_root(tree: exp.Expression) -> None:
    if not isinstance(tree, (exp.Select, exp.Union)):
        _fail(
            "only SELECT statements are allowed; parsed "
            f"{type(tree).__name__}"
        )
    if any(isinstance(node, exp.Into) for node in tree.walk()):
        _fail("SELECT ... INTO is not allowed")
    if any(isinstance(node, exp.Command) for node in tree.walk()):
        _fail("command statements are not allowed")


def _check_tables(
    tree: exp.Expression,
    allowed: set[str],
    cte_names: set[str],
) -> set[str]:
    seen: set[str] = set()
    for node in tree.walk():
        if not isinstance(node, exp.Table):
            continue
        if (
            isinstance(node.this, exp.Anonymous)
            and str(node.this.this).upper() == "STRING_SPLIT"
            and not node.db
            and not node.catalog
        ):
            continue
        name = (node.name or "").lower()
        schema = (node.db or "").lower()
        catalog = (node.catalog or "").lower()

        if name in cte_names:
            continue
        if catalog:
            _fail(f"cross-database reference {catalog}.{schema}.{name} is not allowed")
        if schema in _SYSTEM_SCHEMAS or name in _SYSTEM_SCHEMAS:
            _fail(f"system catalog {schema}.{name} is not allowed")
        if schema and schema not in _ALLOWED_SCHEMAS:
            _fail(f"schema {schema!r} is not allowed")
        if name.startswith(_FORBIDDEN_PREFIXES):
            _fail(f"procedure-like name {name!r} is not allowed")
        if name not in allowed:
            _fail(f"table {name!r} is not part of the plan")
        seen.add(name)
    return seen


def _check_columns(
    tree: exp.Expression,
    catalog: SchemaCatalog,
    allowed: set[str],
    cte_names: set[str],
) -> None:
    table_aliases: dict[str, str] = {}
    for node in tree.find_all(exp.Table):
        actual = (node.name or "").lower()
        if actual:
            table_aliases[actual] = actual
            if node.alias:
                table_aliases[node.alias.lower()] = actual

    split_aliases = {
        (node.alias or "").lower()
        for node in tree.find_all(exp.Table)
        if isinstance(node.this, exp.Anonymous)
        and str(node.this.this).upper() == "STRING_SPLIT"
        and node.alias
    }
    aliases = {
        alias.alias.lower()
        for alias in tree.find_all(exp.Alias)
        if alias.alias
    }
    for node in tree.walk():
        if not isinstance(node, exp.Column):
            continue
        name = (node.name or "").lower()
        qualifier = (node.table or "").lower()

        if qualifier:
            if qualifier in split_aliases and name == "value":
                continue
            if qualifier in cte_names:
                continue
            resolved_table = table_aliases.get(qualifier, qualifier)
            if resolved_table not in allowed:
                _fail(
                    f"column {node.sql(dialect='tsql')} references unknown "
                    f"table {qualifier!r}"
                )
            table = catalog.get_table(resolved_table)
            if table is None:
                _fail(f"table {qualifier!r} is not in the catalog")
            if table.get_column(name) is None:
                _fail(f"column {name!r} does not exist on {table.name}")
            continue

        if name in aliases or name == "_rn":
            continue
        if any(
            (catalog.get_table(table_name) is not None)
            and (catalog.get_table(table_name).get_column(name) is not None)
            for table_name in allowed
        ):
            continue
        _fail(f"unknown unqualified column {name!r}")


def _check_multivalue_code_joins(tree: exp.Expression, catalog: SchemaCatalog) -> None:
    """Reject direct equality joins from delimiter-packed code columns."""
    for equality in tree.find_all(exp.EQ):
        for column in equality.find_all(exp.Column):
            table = catalog.get_table(column.table)
            found = table.get_column(column.name) if table else None
            if found and "multi-valued" in found.description.lower():
                _fail(
                    f"multi-valued column {table.name}.{found.name} cannot be "
                    "equality-joined directly; split its values first"
                )


def _catalog_join_matches(join, catalog: SchemaCatalog) -> bool:
    """The plan's complete join pair(s) must be declared in the catalog."""
    source, target = join.from_table.lower(), join.to_table.lower()
    pairs = {
        (pair.from_column.lower(), pair.to_column.lower())
        for pair in join.pairs
    }
    if len(pairs) == 1:
        left, right = next(iter(pairs))
        return any(
            (
                rel.from_table.lower() == source
                and rel.to_table.lower() == target
                and rel.from_column.lower() == left
                and rel.to_column.lower() == right
            )
            or (
                rel.from_table.lower() == target
                and rel.to_table.lower() == source
                and rel.from_column.lower() == right
                and rel.to_column.lower() == left
            )
            for rel in catalog.relationships
        )

    return any(
        (
            rel.from_table.lower() == source
            and rel.to_table.lower() == target
            and {
                (left.lower(), right.lower()) for left, right in rel.pairs
            } == pairs
        )
        or (
            rel.from_table.lower() == target
            and rel.to_table.lower() == source
            and {
                (right.lower(), left.lower()) for left, right in rel.pairs
            } == pairs
        )
        for rel in catalog.composite_relationships
    )


def _check_sql_matches_plan_joins(
    tree: exp.Expression,
    plan: QueryPlan,
    catalog: SchemaCatalog,
) -> None:
    """Require generated cross-table equalities to match the verified plan."""
    aliases: dict[str, str] = {}
    for node in tree.find_all(exp.Table):
        actual = catalog.get_table(node.name)
        if actual is not None:
            aliases[actual.name.lower()] = actual.name.lower()
            if node.alias:
                aliases[node.alias.lower()] = actual.name.lower()

    def canonical(column: exp.Column) -> tuple[str, str] | None:
        table_name = aliases.get((column.table or "").lower())
        if table_name is None:
            return None
        table = catalog.get_table(table_name)
        if table is None or table.get_column(column.name) is None:
            return None
        return table.name.lower(), column.name.lower()

    expected: set[frozenset[tuple[str, str]]] = set()
    for join in plan.joins:
        if not _catalog_join_matches(join, catalog):
            raise SQLValidationError(
                f"plan join {join.from_table} -> {join.to_table} is not a "
                "catalog relationship with these exact key pairs"
            )
        for pair in join.pairs:
            expected.add(
                frozenset(
                    {
                        (join.from_table.lower(), pair.from_column.lower()),
                        (join.to_table.lower(), pair.to_column.lower()),
                    }
                )
            )

    # Include the verified relationship for any filter using lookup_* fields.
    for item in plan.filters:
        if not item.lookup_table:
            continue
        source, target = item.table.lower(), item.lookup_table.lower()
        matching_composite = next(
            (
                rel
                for rel in catalog.composite_relationships
                if {rel.from_table.lower(), rel.to_table.lower()} == {source, target}
                and any(
                    (a.lower(), b.lower())
                    in {
                        (item.column.lower(), (item.lookup_code_column or "").lower()),
                        ((item.lookup_code_column or "").lower(), item.column.lower()),
                    }
                    for a, b in rel.pairs
                )
            ),
            None,
        )
        if matching_composite:
            for left, right in matching_composite.pairs:
                if matching_composite.from_table.lower() == source:
                    expected.add(frozenset({(source, left.lower()), (target, right.lower())}))
                else:
                    expected.add(frozenset({(source, right.lower()), (target, left.lower())}))
        else:
            expected.add(
                frozenset(
                    {
                        (source, item.column.lower()),
                        (target, (item.lookup_code_column or "").lower()),
                    }
                )
            )

    observed: set[frozenset[tuple[str, str]]] = set()
    observed_join_sides: dict[frozenset[tuple[str, str]], str] = {}
    for join_node in tree.find_all(exp.Join):
        on = join_node.args.get("on")
        if on is None:
            continue
        side = str(join_node.args.get("side") or "inner").lower()
        for equality in on.find_all(exp.EQ):
            columns = list(equality.find_all(exp.Column))
            if len(columns) != 2:
                continue
            left, right = canonical(columns[0]), canonical(columns[1])
            if left is None or right is None or left[0] == right[0]:
                continue
            observed_join_sides[frozenset({left, right})] = side

    for equality in tree.find_all(exp.EQ):
        columns = list(equality.find_all(exp.Column))
        if len(columns) != 2:
            continue
        left, right = canonical(columns[0]), canonical(columns[1])
        if left is None or right is None or left[0] == right[0]:
            continue
        pair = frozenset({left, right})
        if pair not in expected:
            raise SQLValidationError(
                f"SQL contains an unplanned join predicate between "
                f"{columns[0].sql(dialect='tsql')} and {columns[1].sql(dialect='tsql')}"
            )
        observed.add(pair)

    # A multi-valued relationship is represented by STRING_SPLIT, so its source
    # field is outside the equality expression itself. Verify the split source
    # and the lookup key equality correspond to one planned pair.
    for split in tree.find_all(exp.Table):
        if not isinstance(split.this, exp.Anonymous) or str(split.this.this).upper() != "STRING_SPLIT":
            continue
        args = split.this.expressions
        if not args or not isinstance(args[0], exp.Column):
            continue
        source = canonical(args[0])
        if source is None:
            continue
        split_alias = (split.alias or "").lower()
        for equality in tree.find_all(exp.EQ):
            columns = list(equality.find_all(exp.Column))
            if len(columns) != 2:
                continue
            split_columns = [c for c in columns if (c.table or "").lower() == split_alias and c.name.lower() == "value"]
            other_columns = [c for c in columns if c not in split_columns]
            if not split_columns or len(other_columns) != 1:
                continue
            target = canonical(other_columns[0])
            if target is None:
                continue
            pair = frozenset({source, target})
            if pair not in expected:
                raise SQLValidationError("STRING_SPLIT join does not match a planned relationship")
            observed.add(pair)

    missing = expected - observed
    if missing:
        _fail("generated SQL is missing one or more planned join predicates")

    for join in plan.joins:
        if join.join_type != "left":
            continue
        for pair in join.pairs:
            edge = frozenset(
                {
                    (join.from_table.lower(), pair.from_column.lower()),
                    (join.to_table.lower(), pair.to_column.lower()),
                }
            )
            if observed_join_sides.get(edge) != "left":
                _fail(
                    f"generated SQL must preserve optional rows with LEFT JOIN "
                    f"for {join.from_table} -> {join.to_table}"
                )


def _check_row_cap(tree: exp.Expression, max_rows: int) -> None:
    limit = tree.args.get("limit")
    if limit is None:
        _fail("statement has no TOP row cap")
    try:
        value = int(limit.expression.this)
    except (AttributeError, TypeError, ValueError):
        _fail("statement row cap is not an integer literal")
    if value > max_rows:
        _fail(f"row cap {value} exceeds the maximum of {max_rows}")


def _check_unique_output_names(tree: exp.Expression) -> None:
    """Result rows become dictionaries, so duplicate projection names lose data."""
    selects = [tree] if isinstance(tree, exp.Select) else list(tree.find_all(exp.Select))
    for select in selects:
        names = []
        for projection in select.expressions:
            name = projection.alias or projection.output_name
            if name:
                names.append(name.strip().casefold())
        duplicates = sorted(
            name for name in set(names) if names.count(name) > 1
        )
        if duplicates:
            _fail(
                "SELECT output aliases must be unique; duplicate "
                + ", ".join(repr(name) for name in duplicates)
            )


def _plan_has_join(
    plan: QueryPlan,
    left_table: str,
    right_table: str,
    required_pairs: set[tuple[str, str]],
) -> bool:
    for join in plan.joins:
        if {join.from_table.lower(), join.to_table.lower()} != {
            left_table.lower(),
            right_table.lower(),
        }:
            continue
        actual = {
            (pair.from_column.lower(), pair.to_column.lower())
            if join.from_table.lower() == left_table.lower()
            else (pair.to_column.lower(), pair.from_column.lower())
            for pair in join.pairs
        }
        if required_pairs <= actual:
            return True
    return False


def _check_semantic_plan(plan: QueryPlan, catalog: SchemaCatalog) -> None:
    """Enforce schema-grounded role, location, grain, and optional joins."""
    tables = {name.lower() for name in plan.tables}
    pci, personal, physical = (
        "tblcadb_pci",
        "tblcadb_personal",
        "tblcadb_physical",
    )

    if plan.location_type == "fir_registration_location":
        for item in plan.filters:
            if item.column.lower() not in {
                "state_name",
                "district_name",
                "fir_state",
                "fir_district",
            }:
                continue
            for value in (item.value, *item.values):
                binding = resolve_place(value)
                if binding is None:
                    continue
                expected_table, expected_column = (
                    ("state", "state_name")
                    if binding.level == "state"
                    else ("district", "district_name")
                )
                if (
                    item.table.lower() != expected_table
                    or item.column.lower() != expected_column
                ):
                    _fail(
                        f"FIR place {value!r} resolves to "
                        f"{expected_table}.{expected_column}, not "
                        f"{item.table}.{item.column}"
                    )

        if "state" in tables and (
            pci not in tables
            or not _plan_has_join(
                plan, pci, "State", {("fir_state", "state_code")}
            )
        ):
            _fail("FIR state mapping must join PCI.FIR_State to State.State_Code")
        if "district" in tables and (
            pci not in tables
            or not _plan_has_join(
                plan,
                pci,
                "District",
                {
                    ("fir_state", "state_code"),
                    ("fir_district", "district_code"),
                },
            )
        ):
            _fail(
                "FIR district mapping must use the state-scoped "
                "(FIR_State, FIR_District) key"
            )

    if plan.person_role == "accused" and pci in tables:
        if personal not in tables or not _plan_has_join(
            plan, pci, personal, {("pid", "pid")}
        ):
            _fail(
                "accused records must be anchored to tblCADB_Personal through PID"
            )
        if (
            plan.result_granularity == "unique_person"
            and plan.aggregation is not None
            and plan.aggregation.function == "count"
            and not any(
                column.table.lower() == personal and column.column.lower() == "pid"
                for column in plan.distinct_on
            )
        ):
            _fail("unique-accused counts must use distinct tblCADB_Personal.PID")

    gender_grouped = any(
        column.table.lower() == "gender"
        and column.column.lower() == "gendername"
        for column in plan.group_by
    )
    if gender_grouped and personal in tables and "gender" in tables:
        for source, target in ((personal, physical), (physical, "gender")):
            if not _plan_has_join(plan, source, target, {("pid", "pid")} if target == physical else {("gendercode", "gendercode")}):
                _fail(
                    f"gender breakdown requires the verified {source} -> {target} join"
                )
            if not any(
                {join.from_table.lower(), join.to_table.lower()} == {source, target}
                and join.join_type == "left"
                for join in plan.joins
            ):
                _fail(
                    "gender breakdown must preserve people with missing physical "
                    "or gender lookup records using LEFT JOIN"
                )

    has_case_crime_filter = any(
        item.table.lower() == "crimemajor"
        and item.column.lower() == "majordetail"
        for item in plan.filters
    )
    if has_case_crime_filter and pci in tables:
        classification = "tblcadb_pci_majorminorhead"
        if (
            classification not in tables
            or not _plan_has_join(
                plan,
                classification,
                pci,
                {("pid", "pid"), ("pci_sno", "sno")},
            )
            or not _plan_has_join(
                plan,
                classification,
                "CrimeMajor",
                {("majorcode", "majorcode")},
            )
        ):
            _fail(
                "case crime filters must use the PCI classification row and its "
                "verified composite case key"
            )


def _check_semantic_aggregation(tree: exp.Expression, plan: QueryPlan) -> None:
    if plan.aggregation is None:
        return

    aliases: dict[str, str] = {}
    for table_node in tree.find_all(exp.Table):
        actual = table_node.name.lower()
        aliases[actual] = actual
        if table_node.alias:
            aliases[table_node.alias.lower()] = actual

    projected: set[tuple[str, str]] = set()
    for projection in tree.expressions if isinstance(tree, exp.Select) else []:
        for column in projection.find_all(exp.Column):
            table_name = aliases.get((column.table or "").lower())
            if table_name is not None:
                projected.add((table_name, column.name.lower()))
    required_groups = {
        (column.table.lower(), column.column.lower())
        for column in plan.group_by
    }
    if not required_groups <= projected:
        missing = sorted(required_groups - projected)
        _fail(f"generated SQL omitted planned group-by output column(s): {missing}")

    if (
        plan.aggregation.function != "count"
        or plan.result_granularity != "unique_person"
    ):
        return

    expected_table = (
        "tblcadb_personal"
        if plan.person_role == "accused"
        else next(
            (
                column.table.lower()
                for column in plan.distinct_on
                if column.column.lower() == "pid"
            ),
            "",
        )
    )
    valid = any(
        isinstance(count.this, exp.Distinct)
        and any(
            column.name.lower() == "pid"
            and aliases.get((column.table or "").lower()) == expected_table
            for column in count.this.find_all(exp.Column)
        )
        for count in tree.find_all(exp.Count)
    )
    if not valid:
        _fail(
            f"unique-person SQL must count DISTINCT {expected_table or 'PID'}.PID"
        )


def _check_gender_join_order(tree: exp.Expression, plan: QueryPlan) -> None:
    """Keep optional gender lookups downstream of the accused/case anchor."""
    gender_grouped = any(
        column.table.lower() == "gender"
        and column.column.lower() == "gendername"
        for column in plan.group_by
    )
    if (
        not gender_grouped
        or plan.person_role != "accused"
        or "tblcadb_pci" not in {name.lower() for name in plan.tables}
    ):
        return

    from_clause = tree.args.get("from_")
    root = from_clause.this if from_clause is not None else None
    case_roots = {"tblcadb_pci"}
    if "tblcadb_pci_majorminorhead" in {
        name.lower() for name in plan.tables
    }:
        # A case-classification child can anchor a crime-type-filtered set;
        # its composite join to PCI is independently validated.
        case_roots.add("tblcadb_pci_majorminorhead")
    if not isinstance(root, exp.Table) or root.name.lower() not in case_roots:
        _fail(
            "gender breakdown SQL must start from PCI or its case-level "
            "classification child so optional gender joins preserve accused"
        )

    joined = [
        node.this.name.lower()
        for node in tree.args.get("joins") or []
        if isinstance(node.this, exp.Table)
    ]
    positions = {}
    for required in ("tblcadb_personal", "tblcadb_physical", "gender"):
        try:
            positions[required] = joined.index(required)
        except ValueError:
            _fail(f"gender breakdown SQL is missing the {required} join")
    if not (
        positions["tblcadb_personal"]
        < positions["tblcadb_physical"]
        < positions["gender"]
    ):
        _fail(
            "gender breakdown SQL must join PCI -> Personal -> Physical -> Gender "
            "in that order"
        )


def validate_sql(
    statement: SQLStatement,
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
    max_rows: int | None = None,
) -> None:
    catalog = catalog or get_catalog()
    max_rows = max_rows or get_settings().sql_hard_max_rows
    allowed = _allowed_tables(plan)

    try:
        parsed = sqlglot.parse(statement.sql, dialect="tsql")
    except sqlglot.errors.ParseError as exc:
        _fail(f"SQL does not parse as T-SQL: {exc}")

    parsed = [tree for tree in parsed if tree is not None]
    if len(parsed) != 1:
        _fail(f"expected exactly one statement, parsed {len(parsed)}")

    tree = parsed[0]
    _check_root(tree)
    _check_unique_output_names(tree)
    _check_semantic_plan(plan, catalog)
    cte_names = {
        cte.alias.lower() for cte in tree.find_all(exp.CTE) if cte.alias
    }
    _check_tables(tree, allowed, cte_names)
    _check_columns(tree, catalog, allowed, cte_names)
    _check_multivalue_code_joins(tree, catalog)
    _check_sql_matches_plan_joins(tree, plan, catalog)
    _check_semantic_aggregation(tree, plan)
    _check_gender_join_order(tree, plan)
    _check_row_cap(tree, max_rows)
    placeholders = sum(1 for node in tree.walk() if isinstance(node, exp.Placeholder))
    if placeholders != len(statement.params):
        _fail(
            f"SQL has {placeholders} placeholders but "
            f"{len(statement.params)} bound parameters"
        )


def validate_statements(
    statements: list[SQLStatement],
    plan: QueryPlan,
    catalog: SchemaCatalog | None = None,
    max_rows: int | None = None,
) -> None:
    if not statements:
        _fail("the builder produced no statements")
    for statement in statements:
        validate_sql(statement, plan, catalog=catalog, max_rows=max_rows)
