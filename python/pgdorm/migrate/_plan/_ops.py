import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    HazardLevel,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    UniqueSnapshot,
    dataclass_to_json_dict,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.migrate._plan._ops_col_attr import (
    AddColumnIdentity,
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropColumnIdentity,
    DropNotNull,
    RestartIdentity,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_column import AddColumn, DropColumn, RenameColumn
from pgdorm.migrate._plan._ops_constraint import (
    AddCheck,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
)
from pgdorm.migrate._plan._ops_extension import CreateExtension
from pgdorm.migrate._plan._ops_index import (
    CreateIndex,
    DropConstraint,
    DropIndex,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_misc import (
    AnalyzeTable,
    CreatePolicy,
    EnableRls,
    GrantSchema,
    RunPython,
    SyncTypeTable,
)
from pgdorm.migrate._plan._ops_table import (
    CreateSchema,
    CreateTable,
    DropSchema,
    DropTable,
    RenameTable,
)
from pgdorm.migrate.enums import GrantScope
from pgdorm.model import (
    ColBase,
    Expr,
    ExprBase,
    JsonObject,
    Table,
    auto_ck_ident,
    auto_ix_ident,
    auto_nn_ident,
    auto_pk_ident,
    auto_uq_ident,
)

# fmt: off
__all__ = [
    "AddCheck", "AddColumn", "AddColumnIdentity", "AddForeignKey", "AddPrimaryKey",
    "AddTemporalConstraint", "AddUnique", "AlterColumnExpression", "AlterColumnType",
    "AnalyzeTable", "CreateExtension", "CreateIndex", "CreatePolicy", "CreateSchema",
    "CreateTable", "DropColumn", "DropColumnDefault", "DropColumnIdentity", "DropConstraint",
    "DropIndex", "DropNotNull", "DropSchema", "DropTable", "EnableRls", "GrantSchema",
    "Migration", "MigrationApp", "MigrationOp", "MigrationPlan", "RenameColumn", "RenameTable",
    "RestartIdentity", "RunPython", "SetColumnDefault", "SetNotNull", "SyncTypeTable",
    "ValidateConstraint", "add_check", "add_column", "add_primary_key", "add_unique",
    "analyze_table", "compute_checksum", "create_index", "create_policy", "create_schema",
    "drop_column", "drop_not_null", "drop_schema", "enable_rls", "grant_schema", "op_target_table",
    "op_to_dict", "rename_column", "rename_table", "restart_identity", "set_not_null",
    "sync_type_table",
]
# fmt: on

type MigrationOp = (
    CreateExtension
    | CreateSchema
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
    """Return the primary table affected by a `MigrationOp`."""
    return op.target_table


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
        not_null_constraint=None if col.nullable else auto_nn_ident(owner.__pg_table__, col.name),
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
    table: type[Table] | str, *, old: ColBase | str, new: ColBase | str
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


def _compile_pred(expr: Expr[bool], label: str) -> str:
    if not isinstance(expr, ExprBase):
        raise TypeError(f"{label} expects a typed pg.Expr[bool], got {type(expr).__name__}")
    return expr._rust.to_ddl_sql()


def create_index(
    table: type[Table] | str,
    *columns: ColBase | str,
    name: str | None = None,
    unique: bool = False,
    where: Expr[bool] | None = None,
) -> CreateIndex:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    where_sql = _compile_pred(where, "create_index(..., where=...)") if where is not None else None
    idx_name = name or auto_ix_ident(tname, col_names, unique=unique, where_sql=where_sql)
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
    table: type[Table] | str, *columns: ColBase | str, name: str | None = None
) -> AddUnique:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    uq_name = name or auto_uq_ident(tname, col_names)
    return AddUnique(table=tname, unique=UniqueSnapshot(name=uq_name, columns=col_names))


def add_primary_key(
    table: type[Table] | str, *columns: ColBase | str, name: str | None = None
) -> AddPrimaryKey:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    pk_name = name or auto_pk_ident(tname, col_names)
    return AddPrimaryKey(table=tname, name=pk_name, columns=col_names)


def restart_identity(
    table: type[Table] | str, column: ColBase | str, *, start_with: int
) -> RestartIdentity:
    cname = column if isinstance(column, str) else column.name
    return RestartIdentity(table=_table_name(table), column=cname, start_with=start_with)


def add_check(
    table: type[Table] | str, predicate: Expr[bool], *, name: str | None = None
) -> AddCheck:
    tname = _table_name(table)
    expr_sql = _compile_pred(predicate, "add_check(...)")
    cname = name or auto_ck_ident(tname, expr_sql)
    return AddCheck(table=tname, check=CheckSnapshot(name=cname, expr_sql=expr_sql, validated=True))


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
    using: Expr[bool],
    with_check: Expr[bool] | None = None,
) -> CreatePolicy:
    using_sql = _compile_pred(using, "create_policy(..., using=...)")
    wc_sql = (
        _compile_pred(with_check, "create_policy(..., with_check=...)")
        if with_check is not None
        else None
    )
    return CreatePolicy(
        table=_table_name(table), name=name, using_sql=using_sql, with_check_sql=wc_sql
    )


def grant_schema(
    schema: str, *, role: str, scope: GrantScope = GrantScope.SCHEMA_USAGE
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
        fn = op.fn
        fn_ref = f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}"
        return {"op": op.op_kind, "name": op.name, "fn": fn_ref, "target_table": op.target_table}
    return {"op": op.op_kind, **dataclass_to_json_dict(op)}


def compute_checksum(version: str, name: str, ops: Sequence[MigrationOp]) -> str:
    payload = {"version": version, "name": name, "ops": [op_to_dict(o) for o in ops]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
