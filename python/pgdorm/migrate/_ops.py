import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from string.templatelib import Template
from typing import Any, ClassVar

from pgdorm.migrate._models import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    LockMode,
    TableSnapshot,
    UniqueSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.runtime import Transaction
from pgdorm.schema import Col, Table


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable:
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()

    @property
    def op_kind(self) -> str:
        return "create_table"

    @property
    def target_table(self) -> str:
        return self.table.name


@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable:
    table: str
    cascade: bool = False

    @property
    def op_kind(self) -> str:
        return "drop_table"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable:
    old_name: str
    new_name: str

    @property
    def op_kind(self) -> str:
        return "rename_table"

    @property
    def target_table(self) -> str:
        return self.old_name


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumn:
    table: str
    column: ColumnSnapshot

    @property
    def op_kind(self) -> str:
        return "add_column"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn:
    table: str
    column: str

    @property
    def op_kind(self) -> str:
        return "drop_column"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn:
    table: str
    old_name: str
    new_name: str

    @property
    def op_kind(self) -> str:
        return "rename_column"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnType:
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None

    @property
    def op_kind(self) -> str:
        return "alter_column_type"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault:
    table: str
    column: str
    default_sql: str

    @property
    def op_kind(self) -> str:
        return "set_column_default"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault:
    table: str
    column: str

    @property
    def op_kind(self) -> str:
        return "drop_column_default"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull:
    table: str
    column: str
    constraint_name: str | None = None

    @property
    def op_kind(self) -> str:
        return "set_not_null"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull:
    table: str
    column: str

    @property
    def op_kind(self) -> str:
        return "drop_not_null"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey:
    table: str
    fk: FkSnapshot

    @property
    def op_kind(self) -> str:
        return "add_foreign_key"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck:
    table: str
    check: CheckSnapshot

    @property
    def op_kind(self) -> str:
        return "add_check"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique:
    table: str
    unique: UniqueSnapshot

    @property
    def op_kind(self) -> str:
        return "add_unique"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint:
    table: str
    name: str

    @property
    def op_kind(self) -> str:
        return "drop_constraint"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint:
    table: str
    name: str

    @property
    def op_kind(self) -> str:
        return "validate_constraint"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex:
    table: str
    index: IndexSnapshot
    partitioned: bool = False

    @property
    def op_kind(self) -> str:
        return "create_index"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex:
    table: str
    name: str
    partitioned: bool = False

    @property
    def op_kind(self) -> str:
        return "drop_index"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable:
    table: str
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]

    @property
    def op_kind(self) -> str:
        return "sync_type_table"

    @property
    def target_table(self) -> str:
        return self.table


@dataclass(frozen=True, kw_only=True, slots=True)
class RunSql:
    sql: str | Template
    description: str = "custom SQL"
    transactional: bool = True
    lock_mode: LockMode = LockMode.ACCESS_EXCLUSIVE
    target_table: str | None = None

    @property
    def op_kind(self) -> str:
        return "run_sql"


@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython:
    name: str
    fn: Callable[[Transaction], Awaitable[None]]
    target_table: str | None = None

    @property
    def op_kind(self) -> str:
        return "run_python"


type MigrationOp = (
    CreateTable
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | SetColumnDefault
    | DropColumnDefault
    | SetNotNull
    | DropNotNull
    | AddForeignKey
    | AddCheck
    | AddUnique
    | DropConstraint
    | ValidateConstraint
    | CreateIndex
    | DropIndex
    | SyncTypeTable
    | RunSql
    | RunPython
)


class Migration:
    """Base class for code-defined, checksum-verified Python migrations."""

    version: ClassVar[str] = ""
    name: ClassVar[str] = ""
    ops: ClassVar[Sequence[MigrationOp]] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    tables: tuple[type[Table], ...]
    migrations: tuple[type[Migration] | Migration, ...] = ()
    schema: str = "public"
    ledger_schema: str | None = "pgdorm_meta"
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3


def _table_name(table: type[Table] | str) -> str:
    return table if isinstance(table, str) else table.__pg_table__


def _col_info(col: Col[Any]) -> tuple[str, ColumnSnapshot]:
    owner = col.owner
    assert owner is not None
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


def add_column(col: Col[Any]) -> AddColumn:
    """Build an `AddColumn` op directly from a typed `Table.col` descriptor."""
    tname, spec = _col_info(col)
    return AddColumn(table=tname, column=spec)


def drop_column(table: type[Table] | str, column: Col[Any] | str) -> DropColumn:
    cname = column if isinstance(column, str) else column.name
    return DropColumn(table=_table_name(table), column=cname)


def rename_column(
    table: type[Table] | str,
    *,
    old: Col[Any] | str,
    new: Col[Any] | str,
) -> RenameColumn:
    old_name = old if isinstance(old, str) else old.name
    new_name = new if isinstance(new, str) else new.name
    return RenameColumn(table=_table_name(table), old_name=old_name, new_name=new_name)


def rename_table(*, old: type[Table] | str, new: type[Table] | str) -> RenameTable:
    return RenameTable(old_name=_table_name(old), new_name=_table_name(new))


def set_not_null(col: Col[Any], *, constraint_name: str | None = None) -> SetNotNull:
    tname, _ = _col_info(col)
    return SetNotNull(table=tname, column=col.name, constraint_name=constraint_name)


def drop_not_null(col: Col[Any]) -> DropNotNull:
    tname, _ = _col_info(col)
    return DropNotNull(table=tname, column=col.name)


def create_index(
    table: type[Table] | str,
    *columns: Col[Any] | str,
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
    *columns: Col[Any] | str,
    name: str | None = None,
) -> AddUnique:
    tname = _table_name(table)
    col_names = tuple(c if isinstance(c, str) else c.name for c in columns)
    uq_name = name or clamp_pg_ident(f"{tname}_{'_'.join(col_names)}_key")
    return AddUnique(table=tname, unique=UniqueSnapshot(name=uq_name, columns=col_names))


def add_check(table: type[Table] | str, *, name: str, expr_sql: str) -> AddCheck:
    return AddCheck(
        table=_table_name(table),
        check=CheckSnapshot(name=name, expr_sql=expr_sql, validated=True),
    )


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


def op_to_dict(op: MigrationOp) -> dict[str, Any]:
    match op:
        case CreateTable():
            return {
                "op": op.op_kind,
                "table": op.table.to_dict(),
                "defer_fks": list(op.defer_fks),
            }
        case DropTable():
            return {"op": op.op_kind, "table": op.table, "cascade": op.cascade}
        case RenameTable():
            return {"op": op.op_kind, "old_name": op.old_name, "new_name": op.new_name}
        case AddColumn():
            return {"op": op.op_kind, "table": op.table, "column": op.column.to_dict()}
        case DropColumn():
            return {"op": op.op_kind, "table": op.table, "column": op.column}
        case RenameColumn():
            return {
                "op": op.op_kind,
                "table": op.table,
                "old_name": op.old_name,
                "new_name": op.new_name,
            }
        case AlterColumnType():
            return {
                "op": op.op_kind,
                "table": op.table,
                "column": op.column,
                "old_type": op.old_type,
                "new_type": op.new_type,
                "using_sql": op.using_sql,
            }
        case SetColumnDefault():
            return {
                "op": op.op_kind,
                "table": op.table,
                "column": op.column,
                "default_sql": op.default_sql,
            }
        case DropColumnDefault():
            return {"op": op.op_kind, "table": op.table, "column": op.column}
        case SetNotNull():
            return {
                "op": op.op_kind,
                "table": op.table,
                "column": op.column,
                "constraint_name": op.constraint_name,
            }
        case DropNotNull():
            return {"op": op.op_kind, "table": op.table, "column": op.column}
        case AddForeignKey():
            return {"op": op.op_kind, "table": op.table, "fk": op.fk.to_dict()}
        case AddCheck():
            return {"op": op.op_kind, "table": op.table, "check": op.check.to_dict()}
        case AddUnique():
            return {"op": op.op_kind, "table": op.table, "unique": op.unique.to_dict()}
        case DropConstraint():
            return {"op": op.op_kind, "table": op.table, "name": op.name}
        case ValidateConstraint():
            return {"op": op.op_kind, "table": op.table, "name": op.name}
        case CreateIndex():
            return {
                "op": op.op_kind,
                "table": op.table,
                "index": op.index.to_dict(),
                "partitioned": op.partitioned,
            }
        case DropIndex():
            return {
                "op": op.op_kind,
                "table": op.table,
                "name": op.name,
                "partitioned": op.partitioned,
            }
        case SyncTypeTable():
            return {
                "op": op.op_kind,
                "table": op.table,
                "pk_column": op.pk_column,
                "pk_pg_type": op.pk_pg_type,
                "seeds": [[k, v] for k, v in op.seeds],
            }
        case RunSql():
            sql_repr = str(op.sql) if isinstance(op.sql, str) else "".join(op.sql.strings)
            return {
                "op": op.op_kind,
                "sql": sql_repr,
                "description": op.description,
                "transactional": op.transactional,
                "lock_mode": op.lock_mode.value,
                "target_table": op.target_table,
            }
        case RunPython():
            fn_mod = getattr(op.fn, "__module__", "")
            fn_qual = getattr(op.fn, "__qualname__", repr(op.fn))
            return {
                "op": op.op_kind,
                "name": op.name,
                "fn": f"{fn_mod}.{fn_qual}",
                "target_table": op.target_table,
            }


def compute_checksum(version: str, name: str, ops: Sequence[MigrationOp]) -> str:
    payload = {
        "version": version,
        "name": name,
        "ops": [op_to_dict(op) for op in ops],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
