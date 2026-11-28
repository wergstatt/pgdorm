import re
from typing import assert_never

from pgdorm.migrate._catalog import (
    PG_MAX_IDENT_BYTES,
    HazardLevel,
    MigrationHazard,
    clamp_pg_ident,
    normalize_pg_type,
)
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddColumnIdentity,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    AnalyzeTable,
    CreateIndex,
    CreatePolicy,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropSchema,
    DropTable,
    EnableRls,
    GrantSchema,
    MigrationOp,
    RenameColumn,
    RenameTable,
    RestartIdentity,
    RunPython,
    SetColumnDefault,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)

_VOLATILE_FN_RE = re.compile(
    r"\b(uuidv7|gen_random_uuid|uuid_generate_v\d|random|clock_timestamp|timeofday|nextval)\s*\(",
    re.IGNORECASE,
)
_VARCHAR_LEN_RE = re.compile(r"^character varying\((\d+)\)$")
_NUMERIC_PREC_RE = re.compile(r"^numeric\((\d+)(?:,(\d+))?\)$")


def is_volatile_default(default_sql: str | None) -> bool:
    if not default_sql:
        return False
    return _VOLATILE_FN_RE.search(default_sql) is not None


def is_safe_type_widening(old_type: str | None, new_type: str) -> bool:
    """Return True for PostgreSQL zero-rewrite binary-compatible type widenings."""
    if not old_type:
        return False
    old_n = normalize_pg_type(old_type)
    new_n = normalize_pg_type(new_type)
    if old_n == new_n:
        return True
    old_vc = _VARCHAR_LEN_RE.match(old_n)
    if old_vc:
        if new_n == "text":
            return True
        new_vc = _VARCHAR_LEN_RE.match(new_n)
        if new_vc and int(new_vc.group(1)) >= int(old_vc.group(1)):
            return True
    old_num = _NUMERIC_PREC_RE.match(old_n)
    if old_num:
        if new_n == "numeric":
            return True
        new_num = _NUMERIC_PREC_RE.match(new_n)
        if new_num:
            old_p, old_s = int(old_num.group(1)), int(old_num.group(2) or 0)
            new_p, new_s = int(new_num.group(1)), int(new_num.group(2) or 0)
            if new_s == old_s and new_p >= old_p:
                return True
    return False


def _ident_len_hazards(name: str, table: str) -> tuple[MigrationHazard, ...]:
    if len(name.encode("utf-8")) <= PG_MAX_IDENT_BYTES:
        return ()
    return (
        MigrationHazard(
            level=HazardLevel.BREAKING,
            code="identifier_too_long",
            table=table,
            message=(
                f"Identifier {name!r} exceeds PostgreSQL's 63-byte NAMEDATALEN limit "
                "and would be silently truncated."
            ),
            suggestion=f"Shorten identifier to <= 63 bytes (e.g. {clamp_pg_ident(name)!r}).",
        ),
    )


def analyze_op_hazards(op: MigrationOp, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
    """Pure exhaustive analyzer classifying breaking, destructive, and rewrite hazards."""
    match op:
        case CreateTable():
            return _ident_len_hazards(op.table.name, op.table.name)

        case DropTable():
            return (
                MigrationHazard(
                    level=HazardLevel.DESTRUCTIVE,
                    code="drop_table",
                    table=op.table,
                    message=f"Dropping table {op.table!r} permanently deletes all rows.",
                    suggestion="Pass allow_destructive=True after verifying no active readers.",
                ),
            )

        case RenameTable():
            return (
                *_ident_len_hazards(op.new_name, op.old_name),
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="rename_table",
                    table=op.old_name,
                    message=(
                        f"Renaming table {op.old_name!r} -> {op.new_name!r} breaks older "
                        "application replicas still querying the old table name."
                    ),
                    suggestion="Coordinate deploy or pass allow_breaking=True.",
                ),
            )

        case AddColumn():
            col = op.column
            found = list(_ident_len_hazards(col.name, op.table))
            if not is_new_table:
                if (
                    not col.nullable
                    and col.default_sql is None
                    and not col.identity
                    and col.generated_expr is None
                ):
                    found.append(
                        MigrationHazard(
                            level=HazardLevel.BREAKING,
                            code="add_not_null_without_default",
                            table=op.table,
                            message=(
                                f"Adding NOT NULL column {op.table}.{col.name} without a "
                                "DEFAULT fails if the table already contains rows."
                            ),
                            suggestion=(
                                "Add as nullable, backfill via RunPython, then use "
                                "pg.set_not_null(...) for PG 18 online NOT VALID validation."
                            ),
                        )
                    )
                elif is_volatile_default(col.default_sql):
                    found.append(
                        MigrationHazard(
                            level=HazardLevel.BREAKING,
                            code="volatile_column_default_rewrite",
                            table=op.table,
                            message=(
                                f"Adding column {op.table}.{col.name} with volatile DEFAULT "
                                f"({col.default_sql}) rewrites the entire table under "
                                "ACCESS EXCLUSIVE lock."
                            ),
                            suggestion=(
                                "Add nullable without default, SET DEFAULT, backfill in "
                                "batches, then validate NOT NULL online."
                            ),
                        )
                    )
                elif col.identity:
                    found.append(
                        MigrationHazard(
                            level=HazardLevel.BREAKING,
                            code="add_identity_column_rewrite",
                            table=op.table,
                            message=(
                                f"Adding IDENTITY column {op.table}.{col.name} to an existing "
                                "table rewrites the entire table under ACCESS EXCLUSIVE lock."
                            ),
                            suggestion=(
                                "Schedule a maintenance window, use --mode bind to keep existing "
                                "keys untouched, or pass allow_breaking=True."
                            ),
                        )
                    )
                elif col.generated_expr is not None and col.generated_stored:
                    found.append(
                        MigrationHazard(
                            level=HazardLevel.BREAKING,
                            code="stored_generated_column_rewrite",
                            table=op.table,
                            message=(
                                f"Adding STORED generated column {op.table}.{col.name} "
                                "rewrites the table under ACCESS EXCLUSIVE lock."
                            ),
                            suggestion="Use PG 18 default VIRTUAL generated column instead.",
                        )
                    )
            return tuple(found)

        case DropColumn():
            return (
                MigrationHazard(
                    level=HazardLevel.DESTRUCTIVE,
                    code="drop_column",
                    table=op.table,
                    message=(
                        f"Dropping column {op.table}.{op.column} permanently removes data "
                        "and breaks queries referencing it."
                    ),
                    suggestion="Pass allow_destructive=True once all readers stop selecting it.",
                ),
            )

        case RenameColumn():
            return (
                *_ident_len_hazards(op.new_name, op.table),
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="rename_column",
                    table=op.table,
                    message=(
                        f"Renaming {op.table}.{op.old_name} -> {op.new_name} breaks older "
                        "replicas still selecting the old column name."
                    ),
                    suggestion="Coordinate deploy or pass allow_breaking=True.",
                ),
            )

        case AlterColumnType():
            new_ty = normalize_pg_type(op.new_type)
            if is_safe_type_widening(op.old_type, new_ty):
                return ()
            return (
                MigrationHazard(
                    level=HazardLevel.DESTRUCTIVE,
                    code="alter_column_type_rewrite",
                    table=op.table,
                    message=(
                        f"Changing {op.table}.{op.column} from {op.old_type or '?'} to "
                        f"{new_ty} requires a full table rewrite under ACCESS EXCLUSIVE."
                    ),
                    suggestion=(
                        "Use expand/contract (add new column + backfill + swap) or "
                        "pass allow_destructive=True."
                    ),
                ),
            )

        case SetNotNull():
            cname = op.constraint_name or clamp_pg_ident(f"{op.table}_{op.column}_not_null")
            return _ident_len_hazards(cname, op.table)

        case AddForeignKey():
            return _ident_len_hazards(op.fk.name, op.table)

        case AddCheck():
            return _ident_len_hazards(op.check.name, op.table)

        case AddUnique():
            return _ident_len_hazards(op.unique.name, op.table)

        case AddPrimaryKey():
            return _ident_len_hazards(op.name, op.table)

        case CreateIndex():
            return _ident_len_hazards(op.index.name, op.table)

        case DropSchema():
            return (
                MigrationHazard(
                    level=HazardLevel.DESTRUCTIVE,
                    code="drop_schema",
                    table=None,
                    message=f"Dropping schema {op.schema!r} permanently deletes all objects in it.",
                    suggestion="Pass allow_destructive=True after verifying no active readers.",
                ),
            )

        case CreatePolicy():
            return _ident_len_hazards(op.name, op.table)

        case AlterColumnExpression():
            if not op.stored:
                return ()
            return (
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="stored_generated_column_rewrite",
                    table=op.table,
                    message=(
                        f"Changing STORED generated expression on {op.table}.{op.column} "
                        "rewrites the table under ACCESS EXCLUSIVE lock."
                    ),
                    suggestion="Use PG 18 VIRTUAL generated columns or pass allow_breaking=True.",
                ),
            )

        case AddTemporalConstraint():
            return _ident_len_hazards(op.temporal.name, op.table)

        case DropConstraint():
            if op.constraint_kind in ("fk", "pk", "unique", "temporal"):
                return (
                    MigrationHazard(
                        level=HazardLevel.BREAKING,
                        code="drop_constraint",
                        table=op.table,
                        message=(
                            f"Dropping {op.constraint_kind.upper()} constraint {op.name!r} on "
                            f"{op.table!r} removes database-enforced integrity."
                        ),
                        suggestion=(
                            "Verify no consumers rely on this constraint or pass "
                            "allow_breaking=True."
                        ),
                    ),
                )
            return ()

        case (
            CreateSchema()
            | AddColumnIdentity()
            | DropColumnIdentity()
            | SetColumnDefault()
            | DropColumnDefault()
            | DropNotNull()
            | ValidateConstraint()
            | DropIndex()
            | SyncTypeTable()
            | AnalyzeTable()
            | EnableRls()
            | GrantSchema()
            | RestartIdentity()
            | RunPython()
        ):
            return ()

        case _:
            assert_never(op)
