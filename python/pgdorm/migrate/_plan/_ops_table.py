"""Schema and table lifecycle migration operations."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    TableRef,
    check_ident_length,
    ddl_obj,
    dep,
    index_ddl_spec,
    lookup_table_snapshot,
    resolve_op_target,
    resolve_table_ref,
)
from pgdorm.migrate._plan._table_sql import build_create_table_sql
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import format_storage_param_value, validate_storage_param_key
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema:
    """Create a PostgreSQL schema (`CREATE SCHEMA [IF NOT EXISTS]`)."""

    op_kind: ClassVar[str] = "create_schema"
    schema: str
    if_not_exists: bool = True

    def __post_init__(self) -> None:
        clean = self.schema.strip()
        if not clean:
            raise ValueError("CreateSchema requires a non-empty schema name")
        object.__setattr__(self, "schema", clean)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.schema)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset({dep("schema", self.schema, "")})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset({dep("cluster_roles", "", "")})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.create_schema(self.schema, if_not_exists=self.if_not_exists)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create schema {self.schema}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                idempotent_if_exists=self.if_not_exists,
                target_schema=self.schema,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema:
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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_schema",
                message=f"Dropping schema '{self.schema}' permanently deletes its objects",
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del default_schema, online, is_new_table, current, target
        ddl = CompiledDdl.drop_schema(self.schema, if_exists=self.if_exists, cascade=self.cascade)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop schema {self.schema}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.DESTRUCTIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                idempotent_if_exists=self.if_exists,
                target_schema=self.schema,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable:
    """Create a table from a `TableSnapshot` (optionally deferring cyclic foreign keys)."""

    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "defer_fks", tuple(self.defer_fks))

    @property
    def target_table(self) -> str:
        return f"{self.table.schema}.{self.table.name}" if self.table.schema else self.table.name

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.table.name, table=self.table.name)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del current
        sch = self.table.schema or default_schema
        tname = self.table.name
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

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch = self.table.schema or default_schema
        tname = self.table.name
        deps = {
            dep("schema", sch, ""),
            dep("extensions", "", ""),
            dep("table", sch, tname, state=DependencyState.ABSENT),
        }
        deferred = set(self.defer_fks)
        for fk in self.table.foreign_keys:
            if fk.name in deferred:
                continue
            ref_sch = fk.ref_schema or default_schema
            if (ref_sch, fk.ref_table) == (sch, tname):
                continue
            deps.add(dep("table", ref_sch, fk.ref_table))
            for rc in fk.ref_columns:
                deps.add(dep("col", ref_sch, fk.ref_table, rc))
            deps.add(dep("unique", ref_sch, fk.ref_table, ",".join(fk.ref_columns)))
        return frozenset(deps)

    def compile_steps(
        self,
        default_schema: str | CompileContext,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table, current, target
        eff_schema = (
            default_schema.schema if isinstance(default_schema, CompileContext) else default_schema
        )
        sch = self.table.schema or eff_schema
        sql = build_create_table_sql(self.table, sch, defer_fks=frozenset(self.defer_fks))
        steps: list[MigrationStep] = [
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create table {sch}.{self.table.name}",
                action=DdlAction(ddl=ddl_obj(sql)),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                idempotent_if_exists=True,
                target_table=self.target_table,
                target_schema=sch,
            )
        ]
        if self.table.indexes:
            from pgdorm.migrate._plan._ops_constraints import _format_create_index_sql  # noqa: PLC0415

            for ix in self.table.indexes:
                spec = index_ddl_spec(
                    sch, self.table.name, ix, concurrently=False, if_not_exists=True
                )
                steps.append(
                    MigrationStep(
                        op_kind="create_index",
                        description=f"Create index {ix.name} on {self.table.name}",
                        action=DdlAction(ddl=ddl_obj(_format_create_index_sql(spec))),
                        lock_mode=LockMode.ACCESS_EXCLUSIVE,
                        hazard_level=HazardLevel.SAFE,
                        transactional=True,
                        retry_on_lock_timeout=False,
                        idempotent_if_exists=True,
                        target_table=self.target_table,
                        target_schema=sch,
                    )
                )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropTable:
    """Drop an existing PostgreSQL table."""

    op_kind: ClassVar[str] = "drop_table"
    table: str
    schema: str | None = None
    cascade: bool = False

    def __init__(
        self, *, table: TableRef, schema: str | None = None, cascade: bool = False
    ) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "schema", schema)
        object.__setattr__(self, "cascade", cascade)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_table",
                message=f"Dropping table '{self.table}' permanently deletes all rows",
                table=self.table,
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        deps = {dep("table", sch, bare, state=DependencyState.ABSENT)}
        tbl = lookup_table_snapshot(current, sch, bare)
        if tbl is not None:
            for fk in tbl.foreign_keys:
                ref_sch = fk.ref_schema or default_schema
                deps.add(dep("incoming_fk", ref_sch, fk.ref_table, state=DependencyState.ABSENT))
        return frozenset(deps)

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        return frozenset({dep("incoming_fk", sch, bare, state=DependencyState.ABSENT)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        ddl = CompiledDdl.drop_table(sch, bare, if_exists=True, cascade=self.cascade)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop table {sch}.{bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.DESTRUCTIVE,
                transactional=True,
                retry_on_lock_timeout=True,
                idempotent_if_exists=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameTable:
    """Rename a PostgreSQL table within its schema."""

    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
    schema: str | None = None

    def __init__(self, *, old_name: TableRef, new_name: str, schema: str | None = None) -> None:
        clean = new_name.strip()
        if not clean:
            raise ValueError("RenameTable requires a non-empty `new_name`")
        object.__setattr__(self, "old_name", resolve_table_ref(old_name))
        object.__setattr__(self, "new_name", clean)
        object.__setattr__(self, "schema", schema)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.old_name:
            return f"{self.schema}.{self.old_name}"
        return self.old_name

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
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

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, _ = resolve_op_target(
            self.old_name, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("table", sch, self.new_name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.old_name, default_schema, explicit_schema=self.schema)
        return frozenset({dep("schema", sch, ""), dep("table", sch, bare)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.old_name,
            default_schema,
            explicit_schema=self.schema,
            current=current,
            target=target,
        )
        ddl = CompiledDdl.rename_table(sch, bare, self.new_name)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Rename table {bare} to {self.new_name}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.old_name,
                target_schema=sch,
            ),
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
        items = [(validate_storage_param_key(k).lower(), str(v)) for k, v in set_params]
    return tuple(sorted(items))


def _normalize_reset_params(reset_params: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({validate_storage_param_key(k).lower() for k in reset_params}))


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterTableStorageParams:
    """Modify table-level storage parameters (`ALTER TABLE ... SET (...) / RESET (...)`)."""

    op_kind: ClassVar[str] = "alter_table_storage_params"
    table: str
    set_params: tuple[tuple[str, str], ...] = ()
    reset_params: tuple[str, ...] = ()
    schema: str | None = None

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
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(self, "set_params", norm_set)
        object.__setattr__(self, "reset_params", norm_reset)
        object.__setattr__(self, "schema", schema)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        return frozenset({dep("table", sch, bare)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.table,
            default_schema,
            explicit_schema=self.schema,
            current=current,
            target=target,
        )
        ddl = CompiledDdl.alter_table_storage_params(
            sch, bare, set_params=self.set_params, reset_params=self.reset_params
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Alter storage parameters on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )
