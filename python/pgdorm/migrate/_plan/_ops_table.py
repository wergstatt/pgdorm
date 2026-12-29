"""Schema and table lifecycle migration operations."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import (
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    TableRef,
    _OpBase,
    _TableOp,
    check_ident_length,
    ddl_obj,
    dep,
    index_ddl_spec,
    lookup_table_snapshot,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_triggers import append_only_enable_steps
from pgdorm.migrate._plan._table_sql import build_create_table_sql
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import (
    format_storage_param_value,
    validate_storage_param_key,
    validate_storage_param_value,
)
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema(_OpBase):
    """Create a PostgreSQL schema (`CREATE SCHEMA [IF NOT EXISTS]`)."""

    op_kind: ClassVar[str] = "create_schema"
    schema: str
    if_not_exists: bool = True

    def __post_init__(self) -> None:
        clean = self.schema.strip()
        if not clean:
            raise ValueError("CreateSchema requires a non-empty schema name")
        object.__setattr__(self, "schema", clean)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.schema)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("schema", self.schema, "")})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("cluster_roles", "", "")})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.create_schema(self.schema, if_not_exists=self.if_not_exists),
            f"Create schema {self.schema}",
            lock_mode=LockMode.NONE,
            retry_on_lock_timeout=False,
            idempotent_if_exists=self.if_not_exists,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema(_OpBase):
    """Drop a PostgreSQL schema (`DROP SCHEMA [IF EXISTS] ... [CASCADE]`)."""

    op_kind: ClassVar[str] = "drop_schema"
    schema: str
    if_exists: bool = True
    cascade: bool = False

    def __post_init__(self) -> None:
        clean = self.schema.strip()
        if not clean:
            raise ValueError("DropSchema requires a non-empty schema name")
        object.__setattr__(self, "schema", clean)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_schema",
                message=f"Dropping schema '{self.schema}' permanently deletes its objects",
            ),
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_schema(self.schema, if_exists=self.if_exists, cascade=self.cascade),
            f"Drop schema {self.schema}",
            hazard_level=HazardLevel.DESTRUCTIVE,
            idempotent_if_exists=self.if_exists,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable(_OpBase):
    """Create a table from a `TableSnapshot` (optionally deferring cyclic foreign keys)."""

    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "defer_fks", tuple(self.defer_fks))

    @property
    def target_table(self) -> str:
        return f"{self.table.schema}.{self.table.name}" if self.table.schema else self.table.name

    def _resolve_target(
        self,
        default_schema: str,
        current: SchemaSnapshot | None,
        target: SchemaSnapshot | None,
    ) -> tuple[str, str, str | None, str | None]:
        sch = self.table.schema or default_schema
        return sch, self.table.name, self.target_table, sch

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.table.name, table=self.table.name)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        sch, tname = ctx.schema, ctx.table
        deps = {
            dep("table", sch, tname),
            dep("schema_tables", sch, ""),
            dep("all_tables", "", ""),
            *(dep("col", sch, tname, c.name) for c in self.table.columns),
        }
        if self.table.primary_key_columns:
            deps.add(dep("unique", sch, tname, ",".join(self.table.primary_key_columns)))
        for uq in self.table.unique_constraints:
            deps.add(dep("unique", sch, tname, ",".join(uq.columns)))
        for tc in self.table.temporal_constraints:
            deps.add(dep("unique", sch, tname, ",".join((*tc.columns, tc.range_column))))
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        sch, tname = ctx.schema, ctx.table
        deps = {
            dep("schema", sch, ""),
            dep("extensions", "", ""),
            dep("table", sch, tname, state=DependencyState.ABSENT),
        }
        deferred = set(self.defer_fks)
        for fk in self.table.foreign_keys:
            if fk.name in deferred:
                continue
            ref_sch = fk.ref_schema or ctx.default_schema
            if (ref_sch, fk.ref_table) == (sch, tname):
                continue
            deps.add(dep("table", ref_sch, fk.ref_table))
            for rc in fk.ref_columns:
                deps.add(dep("col", ref_sch, fk.ref_table, rc))
            deps.add(dep("unique", ref_sch, fk.ref_table, ",".join(fk.ref_columns)))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        sql = build_create_table_sql(self.table, ctx.schema, defer_fks=frozenset(self.defer_fks))
        yield ctx.step(
            ddl_obj(sql),
            f"Create table {ctx.schema}.{ctx.table}",
            retry_on_lock_timeout=False,
            idempotent_if_exists=True,
        )
        if self.table.indexes:
            from pgdorm.migrate._plan._ops_con_coerce import (  # noqa: PLC0415
                format_create_index_sql,
            )

            for ix in self.table.indexes:
                spec = index_ddl_spec(
                    ctx.schema, ctx.table, ix, concurrently=False, if_not_exists=True
                )
                yield ctx.step(
                    ddl_obj(format_create_index_sql(spec)),
                    f"Create index {ix.name} on {ctx.table}",
                    op_kind="create_index",
                    retry_on_lock_timeout=False,
                    idempotent_if_exists=True,
                )
        if self.table.append_only:
            yield from append_only_enable_steps(ctx, is_new_table=True, op_kind="set_append_only")


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropTable(_TableOp):
    """Drop an existing PostgreSQL table."""

    op_kind: ClassVar[str] = "drop_table"
    schema: str | None = field(default=None, metadata={"omit_default": True})
    cascade: bool = False

    def __init__(
        self, *, table: TableRef, schema: str | None = None, cascade: bool = False
    ) -> None:
        set_fields(self, table=resolve_table_ref(table), schema=schema, cascade=cascade)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_table",
                message=f"Dropping table '{self.table}' permanently deletes all rows",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("table", ctx.schema, ctx.table, state=DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(ctx.current, ctx.schema, ctx.table)
        if tbl is not None:
            for fk in tbl.foreign_keys:
                ref_sch = fk.ref_schema or ctx.default_schema
                deps.add(dep("incoming_fk", ref_sch, fk.ref_table, state=DependencyState.ABSENT))
        return frozenset(deps)

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("incoming_fk", ctx.schema, ctx.table, state=DependencyState.ABSENT)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_table(ctx.schema, ctx.table, if_exists=True, cascade=self.cascade),
            f"Drop table {ctx.schema}.{ctx.table}",
            hazard_level=HazardLevel.DESTRUCTIVE,
            idempotent_if_exists=True,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameTable(_OpBase):
    """Rename a PostgreSQL table within its schema."""

    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(self, *, old_name: TableRef, new_name: str, schema: str | None = None) -> None:
        clean = new_name.strip()
        if not clean:
            raise ValueError("RenameTable requires a non-empty `new_name`")
        set_fields(self, old_name=resolve_table_ref(old_name), new_name=clean, schema=schema)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.old_name:
            return f"{self.schema}.{self.old_name}"
        return self.old_name

    def _resolve_target(
        self,
        default_schema: str,
        current: SchemaSnapshot | None,
        target: SchemaSnapshot | None,
    ) -> tuple[str, str, str | None, str | None]:
        sch, bare = resolve_op_target(
            self.old_name,
            default_schema,
            explicit_schema=self.schema,
            current=current,
            target=target,
        )
        return sch, bare, self.old_name, sch

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            *check_ident_length(self.new_name, table=self.old_name),
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="rename_table",
                message=(
                    f"Renaming table '{self.old_name}' to '{self.new_name}' breaks existing queries"
                ),
                table=self.old_name,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("table", ctx.schema, self.new_name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("schema", ctx.schema, ""), dep("table", ctx.schema, ctx.table)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.rename_table(ctx.schema, ctx.table, self.new_name),
            f"Rename table {ctx.table} to {self.new_name}",
            hazard_level=HazardLevel.BREAKING,
        )


def _normalize_set_params(
    set_params: Mapping[str, bool | int | float | str] | Sequence[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    if isinstance(set_params, Mapping):
        items = [
            (validate_storage_param_key(k).lower(), format_storage_param_value(v))
            for k, v in set_params.items()
        ]
    else:
        items = [
            (validate_storage_param_key(k).lower(), validate_storage_param_value(v))
            for k, v in set_params
        ]
    return tuple(sorted(items))


def _normalize_reset_params(reset_params: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({validate_storage_param_key(k).lower() for k in reset_params}))


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterTableStorageParams(_TableOp):
    """Modify table-level storage parameters (`ALTER TABLE ... SET (...) / RESET (...)`)."""

    op_kind: ClassVar[str] = "alter_table_storage_params"
    set_params: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})
    reset_params: tuple[str, ...] = field(default=(), metadata={"omit_default": True})
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        set_params: Mapping[str, bool | int | float | str] | Sequence[tuple[str, str]] = (),
        reset_params: Sequence[str] = (),
        schema: str | None = None,
    ) -> None:
        norm_set = _normalize_set_params(set_params)
        norm_reset = _normalize_reset_params(reset_params)
        if not norm_set and not norm_reset:
            raise ValueError("AlterTableStorageParams requires set_params or reset_params")
        set_fields(
            self,
            table=resolve_table_ref(table),
            set_params=norm_set,
            reset_params=norm_reset,
            schema=schema,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.alter_table_storage_params(
            ctx.schema, ctx.table, set_params=self.set_params, reset_params=self.reset_params
        )
        yield ctx.step(
            ddl,
            f"Alter storage parameters on {ctx.table}",
            lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
        )
