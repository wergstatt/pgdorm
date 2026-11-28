import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar, Literal, assert_never

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    HazardLevel,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    clamp_pg_ident,
    dataclass_to_json_dict,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.model import ColBase, JsonObject, Table
from pgdorm.runtime import Transaction


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable:
    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable:
    op_kind: ClassVar[str] = "drop_table"
    table: str
    cascade: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable:
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumn:
    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn:
    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn:
    op_kind: ClassVar[str] = "rename_column"
    table: str
    old_name: str
    new_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnType:
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnExpression:
    op_kind: ClassVar[str] = "alter_column_expression"
    table: str
    column: str
    old_expr: str | None = None
    new_expr: str
    stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumnIdentity:
    op_kind: ClassVar[str] = "add_column_identity"
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnIdentity:
    op_kind: ClassVar[str] = "drop_column_identity"
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AddTemporalConstraint:
    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: str
    temporal: TemporalSnapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault:
    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault:
    op_kind: ClassVar[str] = "drop_column_default"
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull:
    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull:
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey:
    op_kind: ClassVar[str] = "add_foreign_key"
    table: str
    fk: FkSnapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck:
    op_kind: ClassVar[str] = "add_check"
    table: str
    check: CheckSnapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique:
    op_kind: ClassVar[str] = "add_unique"
    table: str
    unique: UniqueSnapshot
    transactional_only: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class AddPrimaryKey:
    op_kind: ClassVar[str] = "add_primary_key"
    table: str
    name: str
    columns: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class RestartIdentity:
    op_kind: ClassVar[str] = "restart_identity"
    table: str
    column: str
    start_with: int


@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint:
    op_kind: ClassVar[str] = "drop_constraint"
    table: str
    name: str
    constraint_kind: Literal["fk", "pk", "unique", "check", "temporal", "unknown"] = "unknown"


@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint:
    op_kind: ClassVar[str] = "validate_constraint"
    table: str
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex:
    op_kind: ClassVar[str] = "create_index"
    table: str
    index: IndexSnapshot
    partitioned: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex:
    op_kind: ClassVar[str] = "drop_index"
    table: str
    name: str
    partitioned: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable:
    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]


type GrantScopeName = Literal["schema_usage", "all_tables", "all_sequences"]


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema:
    op_kind: ClassVar[str] = "create_schema"
    schema: str
    if_not_exists: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema:
    op_kind: ClassVar[str] = "drop_schema"
    schema: str
    if_exists: bool = True
    cascade: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls:
    op_kind: ClassVar[str] = "enable_rls"
    table: str
    force: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy:
    op_kind: ClassVar[str] = "create_policy"
    table: str
    name: str
    using_sql: str
    with_check_sql: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchema:
    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: str
    scope: GrantScopeName = "schema_usage"


@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable:
    op_kind: ClassVar[str] = "analyze_table"
    table: str


@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython:
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[[Transaction], Awaitable[None]]
    target_table: str | None = None


type MigrationOp = (
    CreateSchema
    | DropSchema
    | CreateTable
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
    | AddColumnIdentity
    | DropColumnIdentity
    | AddTemporalConstraint
    | SetColumnDefault
    | DropColumnDefault
    | SetNotNull
    | DropNotNull
    | AddForeignKey
    | AddCheck
    | AddUnique
    | AddPrimaryKey
    | RestartIdentity
    | DropConstraint
    | ValidateConstraint
    | CreateIndex
    | DropIndex
    | SyncTypeTable
    | AnalyzeTable
    | EnableRls
    | CreatePolicy
    | GrantSchema
    | RunPython
)


def op_target_table(op: MigrationOp) -> str | None:
    """Pure exhaustive extractor for the primary table affected by a `MigrationOp`."""
    match op:
        case CreateSchema() | DropSchema() | GrantSchema():
            return None
        case CreateTable(table=tbl):
            return tbl.name
        case RenameTable(old_name=old):
            return old
        case RunPython(target_table=t):
            return t
        case (
            DropTable(table=t)
            | AddColumn(table=t)
            | DropColumn(table=t)
            | RenameColumn(table=t)
            | AlterColumnType(table=t)
            | AlterColumnExpression(table=t)
            | AddColumnIdentity(table=t)
            | DropColumnIdentity(table=t)
            | AddTemporalConstraint(table=t)
            | SetColumnDefault(table=t)
            | DropColumnDefault(table=t)
            | SetNotNull(table=t)
            | DropNotNull(table=t)
            | AddForeignKey(table=t)
            | AddCheck(table=t)
            | AddUnique(table=t)
            | AddPrimaryKey(table=t)
            | RestartIdentity(table=t)
            | DropConstraint(table=t)
            | ValidateConstraint(table=t)
            | CreateIndex(table=t)
            | DropIndex(table=t)
            | SyncTypeTable(table=t)
            | AnalyzeTable(table=t)
            | EnableRls(table=t)
            | CreatePolicy(table=t)
        ):
            return t
        case _:
            assert_never(op)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    name: str
    ops: tuple[MigrationOp, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: str
    target_snapshot: SchemaSnapshot | None = None

    @property
    def is_empty(self) -> bool:
        return not self.steps

    @property
    def has_destructive(self) -> bool:
        return any(h.level is HazardLevel.DESTRUCTIVE for h in self.hazards)

    @property
    def has_breaking(self) -> bool:
        return any(h.level is HazardLevel.BREAKING for h in self.hazards)


@dataclass(frozen=True, kw_only=True, slots=True)
class Migration:
    """Pure immutable migration value (no subclassing ceremony required)."""

    version: str
    name: str
    ops: tuple[MigrationOp, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    tables: tuple[type[Table], ...]
    migrations: tuple[Migration, ...] = ()
    schema: str = "public"
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2


def _table_name(table: type[Table] | str) -> str:
    return table if isinstance(table, str) else table.__pg_table__


def _col_info(col: ColBase) -> tuple[str, ColumnSnapshot]:
    owner = col.owner
    spec = ColumnSnapshot(
        name=col.name,
        pg_type=normalize_pg_type(col.pg_type),
        nullable=col.nullable,
        not_null_constraint=(
            None if col.nullable else clamp_pg_ident(f"{owner.__pg_table__}_{col.name}_not_null")
        ),
        not_null_validated=True,
        primary_key=col.primary_key,
        identity=col.identity,
        default_sql=normalize_sql_expr(col.default_sql),
        generated_expr=normalize_sql_expr(col.generated.expr_sql) if col.generated else None,
        generated_stored=bool(col.generated.stored) if col.generated else False,
    )
    return owner.__pg_table__, spec


def add_column(col: ColBase) -> AddColumn:
    """Build an `AddColumn` op directly from a typed `Table.col` descriptor."""
    tname, spec = _col_info(col)
    return AddColumn(table=tname, column=spec)


def drop_column(table: type[Table] | str, column: ColBase | str) -> DropColumn:
    cname = column if isinstance(column, str) else column.name
    return DropColumn(table=_table_name(table), column=cname)


def rename_column(
    table: type[Table] | str,
    *,
    old: ColBase | str,
    new: ColBase | str,
) -> RenameColumn:
    old_name = old if isinstance(old, str) else old.name
    new_name = new if isinstance(new, str) else new.name
    return RenameColumn(table=_table_name(table), old_name=old_name, new_name=new_name)


def rename_table(*, old: type[Table] | str, new: type[Table] | str) -> RenameTable:
    return RenameTable(old_name=_table_name(old), new_name=_table_name(new))


def set_not_null(col: ColBase, *, constraint_name: str | None = None) -> SetNotNull:
    tname, _ = _col_info(col)
    return SetNotNull(table=tname, column=col.name, constraint_name=constraint_name)


def drop_not_null(col: ColBase) -> DropNotNull:
    tname, _ = _col_info(col)
    return DropNotNull(table=tname, column=col.name)


def create_index(
    table: type[Table] | str,
    *columns: ColBase | str,
    name: str | None = None,
    unique: bool = False,
    where_sql: str | None = None,
) -> CreateIndex:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    idx_name = name or clamp_pg_ident(f"idx_{tname}_{'_'.join(col_names)}")
    partitioned = not isinstance(table, str) and table.__pg_partition_by__ is not None
    return CreateIndex(
        table=tname,
        index=IndexSnapshot(
            name=idx_name,
            columns=col_names,
            unique=unique,
            where_sql=normalize_sql_expr(where_sql),
            valid=True,
        ),
        partitioned=partitioned,
    )


def add_unique(
    table: type[Table] | str,
    *columns: ColBase | str,
    name: str | None = None,
) -> AddUnique:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    uq_name = name or clamp_pg_ident(f"{tname}_{'_'.join(col_names)}_key")
    return AddUnique(table=tname, unique=UniqueSnapshot(name=uq_name, columns=col_names))


def add_primary_key(
    table: type[Table] | str,
    *columns: ColBase | str,
    name: str | None = None,
) -> AddPrimaryKey:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    pk_name = name or clamp_pg_ident(f"{tname}_pkey")
    return AddPrimaryKey(table=tname, name=pk_name, columns=col_names)


def restart_identity(
    table: type[Table] | str, column: ColBase | str, *, start_with: int
) -> RestartIdentity:
    cname = column if isinstance(column, str) else column.name
    return RestartIdentity(table=_table_name(table), column=cname, start_with=start_with)


def add_check(table: type[Table] | str, *, name: str, expr_sql: str) -> AddCheck:
    return AddCheck(
        table=_table_name(table),
        check=CheckSnapshot(name=name, expr_sql=expr_sql, validated=True),
    )


def create_schema(schema: str, *, if_not_exists: bool = True) -> CreateSchema:
    return CreateSchema(schema=schema, if_not_exists=if_not_exists)


def drop_schema(schema: str, *, if_exists: bool = True, cascade: bool = False) -> DropSchema:
    return DropSchema(schema=schema, if_exists=if_exists, cascade=cascade)


def enable_rls(table: type[Table] | str, *, force: bool = True) -> EnableRls:
    return EnableRls(table=_table_name(table), force=force)


def create_policy(
    table: type[Table] | str,
    *,
    name: str,
    using_sql: str,
    with_check_sql: str | None = None,
) -> CreatePolicy:
    return CreatePolicy(
        table=_table_name(table),
        name=name,
        using_sql=using_sql,
        with_check_sql=with_check_sql,
    )


def grant_schema(
    schema: str,
    *,
    role: str,
    scope: GrantScopeName = "schema_usage",
) -> GrantSchema:
    return GrantSchema(schema=schema, role=role, scope=scope)


def analyze_table(table: type[Table] | str) -> AnalyzeTable:
    return AnalyzeTable(table=_table_name(table))


def sync_type_table(table: type[Table]) -> SyncTypeTable:
    if not table.__pg_is_type_table__:
        raise ValueError(f"{table.__name__} is not a pg.TypeTable subclass")
    pk_col = f"{table.__pg_table__}_id"
    pk_desc = table.__pg_columns__[pk_col]
    seeds = tuple(sorted((str(m.value), code) for m, code in table.__pg_type_seeds__))
    return SyncTypeTable(
        table=table.__pg_table__,
        pk_column=pk_col,
        pk_pg_type=normalize_pg_type(pk_desc.pg_type),
        seeds=seeds,
    )


def op_to_dict(op: MigrationOp) -> JsonObject:
    if isinstance(op, RunPython):
        fn_mod = getattr(op.fn, "__module__", "")
        fn_qual = getattr(op.fn, "__qualname__", repr(op.fn))
        return {
            "op": op.op_kind,
            "name": op.name,
            "fn": f"{fn_mod}.{fn_qual}",
            "target_table": op.target_table,
        }
    return {"op": op.op_kind, **dataclass_to_json_dict(op)}


def compute_checksum(version: str, name: str, ops: Sequence[MigrationOp]) -> str:
    payload = {
        "version": version,
        "name": name,
        "ops": [op_to_dict(op) for op in ops],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
