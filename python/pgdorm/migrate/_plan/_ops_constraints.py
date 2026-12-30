"""Constraint addition migration operations (PK, FK, UNIQUE)."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import ClassVar

from pgdorm.migrate._catalog import (
    ConstraintPrecheckSpec,
    DdlAction,
    FkSnapshot,
    IndexSnapshot,
    MigrationHazard,
    MigrationStep,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    index_ddl_spec,
    resolve_col_ref,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate._plan._ops_con_coerce import _coerce_unique
from pgdorm.migrate._plan._table_sql import split_on_delete
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import Unique
from pgdorm.query._internal import CompiledDdl, FkAddTarget, FkDdlOptions


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddPrimaryKey(_TableOp):
    """Add a PRIMARY KEY constraint to an existing table (optionally USING INDEX)."""

    op_kind: ClassVar[str] = "add_primary_key"
    name: str
    columns: tuple[str, ...]
    using_index: str | None = field(
        default=None, metadata={"omit_default": True, "omit_in_dict_if_default": True}
    )

    def __init__(
        self,
        *,
        table: TableRef,
        name: str,
        columns: Sequence[ColRef],
        using_index: str | None = None,
    ) -> None:
        tbl = resolve_table_ref(table)
        cols = tuple(resolve_col_ref(c, table_ref=tbl) for c in columns)
        if not cols:
            raise ValueError("AddPrimaryKey requires at least one column")
        clean_idx: str | None = None
        if using_index is not None:
            clean_idx = using_index.strip()
            if not clean_idx:
                raise ValueError("using_index must be a non-empty index name")
        set_fields(self, table=tbl, name=name, columns=cols, using_index=clean_idx)

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("pk", ctx.schema, ctx.table),
                dep("unique", ctx.schema, ctx.table, ",".join(self.columns)),
            }
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        reqs = {
            dep("table", ctx.schema, ctx.table),
            dep("pk", ctx.schema, ctx.table, state=DependencyState.ABSENT),
            dep("constraint", ctx.schema, ctx.table, self.name, DependencyState.ABSENT),
            *(dep("col", ctx.schema, ctx.table, c) for c in self.columns),
            *(dep("col_type", ctx.schema, ctx.table, c) for c in self.columns),
        }
        if self.using_index is not None:
            reqs.add(dep("index", ctx.schema, ctx.table, self.using_index))
        return frozenset(reqs)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.add_primary_key(
                ctx.schema, ctx.table, self.name, self.columns, using_index=self.using_index
            ),
            f"Add primary key {self.name} on {ctx.table}",
            hazard_level=HazardLevel.LOCK_SENSITIVE,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddForeignKey(_TableOp):
    """Add a FOREIGN KEY constraint (online two-phase NOT VALID + VALIDATE when enforced)."""

    op_kind: ClassVar[str] = "add_foreign_key"
    fk: FkSnapshot
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(self, *, table: TableRef, fk: FkSnapshot, schema: str | None = None) -> None:
        set_fields(self, table=resolve_table_ref(table), fk=fk, schema=schema)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return check_ident_length(self.fk.name, table=self.table)

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("constraint", ctx.schema, ctx.table, self.fk.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        ref_sch = self.fk.ref_schema or ctx.default_schema
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", ctx.schema, ctx.table),
                dep("table", ref_sch, self.fk.ref_table),
                dep("constraint", ctx.schema, ctx.table, self.fk.name, DependencyState.ABSENT),
                dep("pk", ref_sch, self.fk.ref_table, state=DependencyState.ABSENT),
                *(dep("col", ctx.schema, ctx.table, c) for c in self.fk.columns),
                *(dep("col_type", ctx.schema, ctx.table, c) for c in self.fk.columns),
                *(dep("col", ref_sch, self.fk.ref_table, rc) for rc in self.fk.ref_columns),
                *(dep("col_type", ref_sch, self.fk.ref_table, rc) for rc in self.fk.ref_columns),
                dep("unique", ref_sch, self.fk.ref_table, ",".join(self.fk.ref_columns)),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        two_phase = ctx.online and not ctx.is_new_table and self.fk.enforced
        od_act, od_cols = split_on_delete(self.fk.on_delete)
        fk_target = FkAddTarget(
            name=self.fk.name,
            columns=self.fk.columns,
            ref_schema=self.fk.ref_schema or ctx.default_schema,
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
        add_step = ctx.step(
            CompiledDdl.add_foreign_key(ctx.schema, ctx.table, fk_target),
            f"Add foreign key {self.fk.name} on {ctx.table}",
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
            hazard_level=HazardLevel.LOCK_SENSITIVE if two_phase else HazardLevel.SAFE,
            retry_on_lock_timeout=two_phase,
        )
        if two_phase:
            spec = (
                None
                if self.fk.period
                else ConstraintPrecheckSpec(
                    kind="foreign_key",
                    schema=ctx.schema,
                    table=ctx.table,
                    constraint_name=self.fk.name,
                    columns=self.fk.columns,
                    ref_schema=fk_target.ref_schema,
                    ref_table=self.fk.ref_table,
                    ref_columns=self.fk.ref_columns,
                )
            )
            yield replace(
                add_step,
                precheck=spec,
                adds_constraint=(ctx.schema, ctx.table, self.fk.name),
            )
            yield replace(
                ctx.separate_step(
                    CompiledDdl.validate_constraint(ctx.schema, ctx.table, self.fk.name),
                    f"Validate foreign key {self.fk.name} on {ctx.table}",
                    op_kind="validate_constraint",
                ),
                cleanup_constraint=(ctx.schema, ctx.table, self.fk.name),
            )
            return
        yield add_step


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddUnique(_TableOp):
    """Add a UNIQUE constraint (concurrent index + USING INDEX when online)."""

    op_kind: ClassVar[str] = "add_unique"
    unique: UniqueSnapshot
    name: str | None = field(default=None, metadata={"omit_default": True})
    using_index: str | None = field(default=None, metadata={"omit_default": True})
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

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("unique", ctx.schema, ctx.table, ",".join(self.unique.columns))})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep("constraint", ctx.schema, ctx.table, self.unique.name, DependencyState.ABSENT),
                *(dep("col", ctx.schema, ctx.table, c) for c in self.unique.columns),
                *(dep("col_type", ctx.schema, ctx.table, c) for c in self.unique.columns),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if self.using_index is not None:
            attach_ddl = CompiledDdl.add_unique(
                ctx.schema,
                ctx.table,
                self.unique.name,
                self.unique.columns,
                using_index=self.using_index,
            )
            yield ctx.separate_step(
                attach_ddl,
                f"Attach unique constraint {self.unique.name} via {self.using_index}",
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            )
            return
        if ctx.online and not ctx.is_new_table and not self.transactional_only:
            idx_snap = IndexSnapshot(
                name=self.unique.name,
                columns=self.unique.columns,
                unique=True,
                nulls_not_distinct=self.unique.nulls_not_distinct,
            )
            spec = index_ddl_spec(
                ctx.schema, ctx.table, idx_snap, concurrently=True, if_not_exists=True
            )
            idx_ddl = CompiledDdl.create_index(spec, if_not_exists=True)
            attach_ddl = CompiledDdl.add_unique(
                ctx.schema,
                ctx.table,
                self.unique.name,
                self.unique.columns,
                using_index=self.unique.name,
            )
            yield ctx.step(
                DdlAction(ddl=idx_ddl, concurrent_index=(ctx.schema, self.unique.name)),
                f"Create unique index concurrently {self.unique.name} on {ctx.table}",
                op_kind="create_index",
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                transactional=False,
                retry_on_lock_timeout=False,
                idempotent_if_exists=True,
            )
            yield ctx.separate_step(
                attach_ddl,
                f"Promote unique index {self.unique.name} to constraint on {ctx.table}",
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.LOCK_SENSITIVE,
                retry_on_lock_timeout=True,
            )
            return
        uniq_ddl = CompiledDdl.add_unique(
            ctx.schema,
            ctx.table,
            self.unique.name,
            self.unique.columns,
            nulls_not_distinct=self.unique.nulls_not_distinct,
        )
        hz = (
            HazardLevel.LOCK_SENSITIVE
            if self.transactional_only and not ctx.is_new_table
            else HazardLevel.SAFE
        )
        yield ctx.step(
            uniq_ddl,
            f"Add unique constraint {self.unique.name} on {ctx.table}",
            hazard_level=hz,
            retry_on_lock_timeout=False,
        )
