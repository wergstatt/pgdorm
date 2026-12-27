"""Shared base helpers, dependency keys, ref validators, and DDL spec builders for MigrationOps."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar, Protocol

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    CreateIndexDdlSpec,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
    split_type_schema,
)
from pgdorm.migrate._plan._op_validate import (
    check_ident_length,
    extract_referenced_cols,
    is_safe_type_widening,
    is_volatile_default,
    non_ident_hazards,
    validate_sql_fragment,
)
from pgdorm.migrate.enums import DependencyState
from pgdorm.model import PartitionBounds, Role, Table, TypeTable
from pgdorm.query._internal import CompiledDdl


class _ColLike(Protocol):
    @property
    def name(self) -> str: ...


type TableRef = type[Table | TypeTable] | str
type ColRef = str | _ColLike
type RoleRef = str | Role


class PlanOp(Protocol):
    """Structural protocol satisfied by every migration operation in `_plan`."""

    op_kind: ClassVar[str]

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]: ...
    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]: ...
    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]: ...
    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]: ...


_OPCLASS_VALID_RE = re.compile(
    r'^(?:(?:"[^"]+"|[a-z_][a-z0-9_]*)\.)?(?:"[^"]+"|[a-z_][a-z0-9_]*)$', re.IGNORECASE
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CompileContext:
    """Compilation context passed to `MigrationOp.compile_steps`."""

    schema: str = "public"
    online: bool = True
    is_new_table: bool = False
    op_hazards: tuple[MigrationHazard, ...] = ()
    current: SchemaSnapshot | None = None
    target: SchemaSnapshot | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationDependency:
    """Typed dependency edge key produced or required by a `MigrationOp`."""

    kind: str
    schema: str
    table: str
    name: str = ""
    state: DependencyState = DependencyState.PRESENT


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSpec:
    """Declarative child partition specification for `CreatePartitions`."""

    name: str
    for_values: str | None = None
    is_default: bool = False

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("PartitionSpec requires a non-empty partition `name`")
        if self.is_default and self.for_values is not None:
            raise ValueError("Default PartitionSpec cannot also specify `for_values`")
        if not self.is_default and not (self.for_values and self.for_values.strip()):
            raise ValueError(
                "PartitionSpec requires non-empty `for_values` unless `is_default=True`"
            )

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"name": self.name}
        if self.is_default:
            out.update({"is_default": True})
        if self.for_values is not None:
            out.update({"for_values": self.for_values})
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> PartitionSpec:
        raw_name = data.get("name")
        if raw_name is None:
            raise KeyError("name")
        raw_fv = data.get("for_values")
        return cls(
            name=str(raw_name),
            for_values=None if raw_fv is None else str(raw_fv),
            is_default=bool(data.get("is_default", False)),
        )

    @classmethod
    def from_bounds(
        cls, name: str, bounds: PartitionBounds, *, strategy: object = None
    ) -> PartitionSpec:
        to_sql = getattr(bounds, "to_sql", None)
        if not callable(to_sql):
            raise TypeError(
                f"PartitionSpec.from_bounds expected PartitionBounds, got {type(bounds).__name__}"
            )
        if getattr(bounds, "is_default", False) or getattr(bounds, "kind", None) == "default":
            return cls(name=name, is_default=True)
        b_strat = getattr(bounds, "strategy", None) or getattr(bounds, "kind", None)
        if strategy is not None and b_strat is not None:
            p_val = str(getattr(strategy, "value", strategy)).lower()
            b_val = str(getattr(b_strat, "value", b_strat)).lower()
            if p_val != b_val:
                raise ValueError(
                    f"Partition bounds strategy {b_val!r} does not match parent table "
                    f"strategy {p_val!r}"
                )
        raw = to_sql(expected_strategy=strategy)
        sql = str(raw[0]) if isinstance(raw, tuple) else str(raw)
        if sql.strip().upper() == "DEFAULT":
            return cls(name=name, is_default=True)
        return cls(name=name, for_values=sql.strip().removeprefix("FOR VALUES "))


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDdlSpec:
    """Typed column descriptor consumed by `CompiledDdl` builders."""

    name: str
    pg_type: str
    nullable: bool = False
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr_sql: str | None = None
    generated_mode: str = "virtual"
    not_null_name: str | None = None
    collation: str | None = None
    comment: str | None = None


def col_spec(col: ColumnSnapshot) -> ColumnDdlSpec:
    """Convert a `ColumnSnapshot` into a `ColumnDdlSpec` for DDL compilation."""
    return ColumnDdlSpec(
        name=col.name,
        pg_type=col.pg_type,
        nullable=col.nullable,
        primary_key=col.primary_key,
        identity=col.identity,
        default_sql=col.default_sql,
        generated_expr_sql=col.generated_expr,
        generated_mode="stored" if col.generated_stored else "virtual",
        not_null_name=col.not_null_constraint,
        collation=col.collation,
        comment=col.comment,
    )


def index_ddl_spec(
    schema: str,
    table: str,
    index: IndexSnapshot,
    *,
    concurrently: bool = False,
    if_not_exists: bool = True,
    only: bool = False,
) -> CreateIndexDdlSpec:
    """Build a `CreateIndexDdlSpec` from an `IndexSnapshot`."""
    for opc in index.opclasses:
        if opc is not None and not _OPCLASS_VALID_RE.match(opc):
            raise ValueError(f"Invalid index opclass: {opc!r}")
    if index.where_sql is not None:
        validate_sql_fragment(index.where_sql, label="INDEX WHERE")
    return CreateIndexDdlSpec(
        schema=schema,
        table=table,
        name=index.name,
        columns=index.columns,
        unique=index.unique,
        concurrently=concurrently,
        if_not_exists=if_not_exists,
        using=str(index.using.value) if hasattr(index.using, "value") else str(index.using),
        where_sql=index.where_sql,
        nulls_not_distinct=index.nulls_not_distinct,
        column_orders=tuple(o.value for o in index.column_orders),
        opclasses=index.opclasses,
        exprs=index.exprs,
        include=index.include,
        storage_params=index.storage_params,
        only=only,
    )


def _raise_schema_lint(message: str) -> None:
    try:
        from pgdorm.model import SchemaLintError  # noqa: PLC0415
    except ImportError:
        raise ValueError(message) from None
    raise SchemaLintError(message)


def resolve_table_ref(ref: object) -> str:
    """Resolve a `Table` / `TypeTable` subclass or string into a canonical table reference."""
    if isinstance(ref, str):
        clean = ref.strip()
        if not clean:
            raise ValueError("Table name must be non-empty")
        return clean
    if isinstance(ref, type) and hasattr(ref, "__pg_table__"):
        if getattr(ref, "__pg_abstract__", False):
            _raise_schema_lint(
                f"Cannot reference abstract Table '{ref.__name__}' in a migration operation"
            )
        tbl_name = getattr(ref, "__pg_table__", None)
        if not isinstance(tbl_name, str) or not tbl_name:
            raise TypeError(f"Expected a pg.Table or pg.TypeTable subclass or str, got {ref!r}")
        sch = getattr(ref, "__pg_schema__", None)
        return f"{sch}.{tbl_name}" if sch else tbl_name
    raise TypeError(
        f"Expected a pg.Table or pg.TypeTable subclass or str, got {type(ref).__name__}"
    )


def _check_col_owner(table_ref: str, owner: type) -> None:
    owner_tbl = getattr(owner, "__pg_table__", None)
    owner_sch = getattr(owner, "__pg_schema__", None)
    t_sch, t_name = split_table_schema(table_ref)
    if owner_tbl != t_name:
        _raise_schema_lint(
            f"Column from '{owner_tbl}' does not belong to target table '{table_ref}'"
        )
    if t_sch is not None:
        if owner_sch is not None and owner_sch != t_sch:
            _raise_schema_lint(
                f"Column from '{owner_sch}.{owner_tbl}' does not belong to "
                f"target table '{table_ref}'"
            )
        if owner_sch is None and t_sch != "public":
            _raise_schema_lint(
                f"Column from '{owner_tbl}' does not belong to target table '{table_ref}'"
            )


def resolve_col_ref(col: object, *, table_ref: str | None = None) -> str:
    """Resolve a `Col` descriptor or string into a column name, verifying table ownership."""
    if isinstance(col, str):
        clean = col.strip()
        if not clean:
            raise ValueError("Column name must be non-empty")
        return clean
    name = getattr(col, "name", None)
    owner = getattr(col, "table", None) or getattr(col, "owner", None)
    if isinstance(name, str) and name and owner is not None:
        if table_ref is not None and isinstance(owner, type):
            _check_col_owner(table_ref, owner)
        return name
    raise TypeError(f"Expected a pg.Col or str, got {type(col).__name__}")


def resolve_role_ref(role: object, *, allow_public: bool = True) -> str:
    """Resolve a `pg.Role` or string into a normalized role name."""
    if isinstance(role, str):
        clean = role.strip()
    elif hasattr(role, "name") and type(role).__name__ == "Role":
        clean = str(getattr(role, "name", "")).strip()
    else:
        raise TypeError(f"Expected a pg.Role or str, got {type(role).__name__}")
    if not clean or "\x00" in clean:
        raise ValueError("Expected non-empty role name")
    if clean.upper() == "PUBLIC":
        if not allow_public:
            raise ValueError("Cannot use built-in pseudo-role PUBLIC here")
        return "PUBLIC"
    return clean


def split_table_schema(table_ref: str) -> tuple[str | None, str]:
    """Split an optional `schema.table` reference into `(schema_or_none, bare_table)`."""
    if "." in table_ref:
        sch, name = table_ref.split(".", 1)
        return sch.strip(), name.strip()
    return None, table_ref.strip()


def resolve_op_target(
    table_ref: str,
    default_schema: str,
    *,
    explicit_schema: str | None = None,
    current: SchemaSnapshot | None = None,
    target: SchemaSnapshot | None = None,
) -> tuple[str, str]:
    """Resolve `(schema, bare_table)` using explicit schema, qualified ref, or snapshots."""
    ref_schema, bare = split_table_schema(table_ref)
    if explicit_schema:
        return explicit_schema, bare
    if ref_schema:
        return ref_schema, bare
    for snap in (target, current):
        if snap is None:
            continue
        tbl = snap.tables.get(table_ref) or snap.tables.get(bare)
        if tbl is not None and tbl.schema:
            return tbl.schema, tbl.name
    return default_schema, bare


def lookup_table_snapshot(
    snap: SchemaSnapshot | None,
    schema: str,
    table: str,
) -> TableSnapshot | None:
    """Find a `TableSnapshot` in `snap` by qualified or bare table key."""
    if snap is None:
        return None
    qual = f"{schema}.{table}"
    if qual in snap.tables:
        return snap.tables[qual]
    tbl = snap.tables.get(table)
    if tbl is not None and (not tbl.schema or tbl.schema == schema):
        return tbl
    return None


def dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    """Concise constructor for `OperationDependency`."""
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def normalize_migration_ops(ops: Sequence[PlanOp]) -> tuple[PlanOp, ...]:
    """Validate and normalize a flat tuple of `MigrationOp` objects for `apply_ddl`."""
    for item in ops:
        if not hasattr(item, "op_kind") or not hasattr(item, "compile_steps"):
            raise TypeError(f"apply_ddl() expects MigrationOp instances, got {type(item).__name__}")
    return tuple(ops)


def format_ident(name: str) -> str:
    """Quote a PostgreSQL identifier when needed."""
    from pgdorm.migrate._catalog import PG_KEYWORDS  # noqa: PLC0415

    if re.match(r"^[a-z_][a-z0-9_]*$", name) and name not in PG_KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def qual_table(schema: str | None, table: str) -> str:
    """Format a schema-qualified table identifier."""
    return f"{format_ident(schema)}.{format_ident(table)}" if schema else format_ident(table)


def ddl_obj(sql: str, *, requires_pg19: bool = False) -> CompiledDdl:
    """Construct a `CompiledDdl` object using `pgdorm.query._internal`."""
    return CompiledDdl(sql=sql, requires_pg19=requires_pg19)


def known_cols_for(known_cols_by_table: dict[str, set[str]], schema: str, table: str) -> set[str]:
    return known_cols_by_table.get(f"{schema}.{table}") or known_cols_by_table.get(table) or set()


def set_fields(obj: object, /, **fields: object) -> None:
    """Assign normalized fields on a frozen dataclass during `__init__`."""
    for name, val in fields.items():
        object.__setattr__(obj, name, val)


def split_schema_from_type(pg_type: str) -> tuple[str | None, str]:
    return split_type_schema(pg_type)


__all__ = [
    "ColRef",
    "ColumnDdlSpec",
    "OperationDependency",
    "PartitionSpec",
    "PlanOp",
    "RoleRef",
    "TableRef",
    "check_ident_length",
    "col_spec",
    "ddl_obj",
    "dep",
    "extract_referenced_cols",
    "format_ident",
    "index_ddl_spec",
    "is_safe_type_widening",
    "is_volatile_default",
    "known_cols_for",
    "lookup_table_snapshot",
    "non_ident_hazards",
    "normalize_migration_ops",
    "qual_table",
    "resolve_col_ref",
    "resolve_op_target",
    "resolve_role_ref",
    "resolve_table_ref",
    "split_schema_from_type",
    "split_table_schema",
    "validate_sql_fragment",
]
