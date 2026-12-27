"""Constraint addition migration operations (PK, FK, UNIQUE)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import (
    DdlAction,
    FkSnapshot,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    index_ddl_spec,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_con_coerce import (
    _coerce_check,
    _coerce_exclude,
    _coerce_unique,
    _format_create_index_sql,
)
from pgdorm.migrate._plan._table_sql import split_on_delete
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import Unique
from pgdorm.query._internal import CompiledDdl, FkAddTarget, FkDdlOptions


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddPrimaryKey:
    """Add a PRIMARY KEY constraint to an existing table."""

    op_kind: ClassVar[str] = "add_primary_key"
    table: str
    name: str
    columns: tuple[str, ...]

    def __init__(self, *, table: TableRef, name: str, columns: Sequence[ColRef]) -> None:
        tbl = resolve_table_ref(table)
        cols = tuple(resolve_col_ref(c, table_ref=tbl) for c in columns)
        if not cols:
            raise ValueError("AddPrimaryKey requires at least one column")
        set_fields(self, table=tbl, name=name, columns=cols)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset(
            {
                dep("pk", sch, bare),
                dep("unique", sch, bare, ",".join(self.columns)),
            }
        )

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("pk", sch, bare, state=DependencyState.ABSENT),
                dep("constraint", sch, bare, self.name, DependencyState.ABSENT),
                *(dep("col", sch, bare, c) for c in self.columns),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = CompiledDdl.add_primary_key(sch, bare, self.name, self.columns)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Add primary key {self.name} on {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddForeignKey:
    """Add a FOREIGN KEY constraint (online two-phase NOT VALID + VALIDATE when enforced)."""

    op_kind: ClassVar[str] = "add_foreign_key"
    table: str
    fk: FkSnapshot
    schema: str | None = None

    def __init__(self, *, table: TableRef, fk: FkSnapshot, schema: str | None = None) -> None:
        set_fields(self, table=resolve_table_ref(table), fk=fk, schema=schema)

    @property
    def target_table(self) -> str:
        if self.schema and "." not in self.table:
            return f"{self.schema}.{self.table}"
        return self.table

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return check_ident_length(self.fk.name, table=self.table)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("constraint", sch, bare, self.fk.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        ref_sch = self.fk.ref_schema or default_schema
        deps = {
            dep("extensions", "", ""),
            dep("table", sch, bare),
            dep("table", ref_sch, self.fk.ref_table),
            dep("constraint", sch, bare, self.fk.name, DependencyState.ABSENT),
            dep("pk", ref_sch, self.fk.ref_table, state=DependencyState.ABSENT),
            *(dep("col", sch, bare, c) for c in self.fk.columns),
            *(dep("col", ref_sch, self.fk.ref_table, rc) for rc in self.fk.ref_columns),
        }
        deps.add(dep("unique", ref_sch, self.fk.ref_table, ",".join(self.fk.ref_columns)))
        return frozenset(deps)

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        two_phase = online and not is_new_table and self.fk.enforced
        od_act, od_cols = split_on_delete(self.fk.on_delete)
        fk_target = FkAddTarget(
            name=self.fk.name,
            columns=self.fk.columns,
            ref_schema=self.fk.ref_schema or default_schema,
            ref_table=self.fk.ref_table,
            ref_columns=self.fk.ref_columns,
            options=FkDdlOptions(
                on_delete=od_act,
                on_delete_columns=od_cols,
                deferrable=self.fk.deferrable,
                initially_deferred=self.fk.initially_deferred,
                enforced=self.fk.enforced,
                period=self.fk.period,
            ),
            not_valid=two_phase,
        )
        add_ddl = CompiledDdl.add_foreign_key(sch, bare, fk_target)
        add_step = MigrationStep(
            op_kind=self.op_kind,
            description=f"Add foreign key {self.fk.name} on {bare}",
            action=DdlAction(ddl=add_ddl),
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
            hazard_level=HazardLevel.LOCK_SENSITIVE if two_phase else HazardLevel.SAFE,
            transactional=True,
            retry_on_lock_timeout=two_phase,
            target_table=self.table,
            target_schema=sch,
        )
        if not two_phase:
            return (add_step,)
        val_ddl = CompiledDdl.validate_constraint(sch, bare, self.fk.name)
        return (
            add_step,
            MigrationStep(
                op_kind="validate_constraint",
                description=f"Validate foreign key {self.fk.name} on {bare}",
                action=DdlAction(ddl=val_ddl),
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                separate_tx=True,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddUnique:
    """Add a UNIQUE constraint (concurrent index + USING INDEX when online)."""

    op_kind: ClassVar[str] = "add_unique"
    table: str
    unique: UniqueSnapshot
    name: str | None = None
    using_index: str | None = None
    transactional_only: bool = False

    def __init__(
        self,
        *,
        table: TableRef,
        unique: UniqueSnapshot | Unique,
        name: str | None = None,
        using_index: str | None = None,
        transactional_only: bool = False,
    ) -> None:
        tbl = resolve_table_ref(table)
        clean_idx: str | None = None
        if using_index is not None:
            clean_idx = using_index.strip()
            if not clean_idx:
                raise ValueError("using_index must be a non-empty index name")
        set_fields(
            self,
            table=tbl,
            unique=_coerce_unique(tbl, unique, name),
            name=None,
            using_index=clean_idx,
            transactional_only=transactional_only,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        out: list[MigrationHazard] = list(check_ident_length(self.unique.name, table=self.table))
        if self.transactional_only and not is_new_table:
            out.append(
                MigrationHazard(
                    level=HazardLevel.LOCK_SENSITIVE,
                    code="partitioned_unique_lock",
                    message=(
                        f"Adding UNIQUE constraint '{self.unique.name}' on partitioned table "
                        f"'{self.table}' requires ACCESS EXCLUSIVE lock"
                    ),
                    table=self.table,
                )
            )
        return tuple(out)

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current)
        return frozenset({dep("unique", sch, bare, ",".join(self.unique.columns))})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("constraint", sch, bare, self.unique.name, DependencyState.ABSENT),
                *(dep("col", sch, bare, c) for c in self.unique.columns),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        if self.using_index is not None:
            attach_ddl = CompiledDdl.add_unique(
                sch, bare, self.unique.name, self.unique.columns, using_index=self.using_index
            )
            return (
                MigrationStep(
                    op_kind=self.op_kind,
                    description=(
                        f"Attach unique constraint {self.unique.name} via {self.using_index}"
                    ),
                    action=DdlAction(ddl=attach_ddl),
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    transactional=True,
                    separate_tx=True,
                    retry_on_lock_timeout=True,
                    target_table=self.table,
                    target_schema=sch,
                ),
            )
        if online and not is_new_table and not self.transactional_only:
            idx_snap = IndexSnapshot(
                name=self.unique.name,
                columns=self.unique.columns,
                unique=True,
                nulls_not_distinct=self.unique.nulls_not_distinct,
            )
            spec = index_ddl_spec(sch, bare, idx_snap, concurrently=True, if_not_exists=True)
            idx_ddl = CompiledDdl.create_index(spec, if_not_exists=True)
            attach_ddl = CompiledDdl.add_unique(
                sch, bare, self.unique.name, self.unique.columns, using_index=self.unique.name
            )
            return (
                MigrationStep(
                    op_kind="create_index",
                    description=f"Create unique index concurrently {self.unique.name} on {bare}",
                    action=DdlAction(ddl=idx_ddl, concurrent_index=(sch, self.unique.name)),
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                    transactional=False,
                    retry_on_lock_timeout=False,
                    idempotent_if_exists=True,
                    target_table=self.table,
                    target_schema=sch,
                ),
                MigrationStep(
                    op_kind=self.op_kind,
                    description=f"Promote unique index {self.unique.name} to constraint on {bare}",
                    action=DdlAction(ddl=attach_ddl),
                    lock_mode=LockMode.ACCESS_EXCLUSIVE,
                    hazard_level=HazardLevel.LOCK_SENSITIVE,
                    transactional=True,
                    separate_tx=True,
                    retry_on_lock_timeout=True,
                    target_table=self.table,
                    target_schema=sch,
                ),
            )
        uniq_ddl = CompiledDdl.add_unique(
            sch,
            bare,
            self.unique.name,
            self.unique.columns,
            nulls_not_distinct=self.unique.nulls_not_distinct,
        )
        hz = (
            HazardLevel.LOCK_SENSITIVE
            if self.transactional_only and not is_new_table
            else HazardLevel.SAFE
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Add unique constraint {self.unique.name} on {bare}",
                action=DdlAction(ddl=uniq_ddl),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=hz,
                transactional=True,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            ),
        )


__all__ = [
    "AddForeignKey",
    "AddPrimaryKey",
    "AddUnique",
    "_coerce_check",
    "_coerce_exclude",
    "_coerce_unique",
    "_format_create_index_sql",
]
