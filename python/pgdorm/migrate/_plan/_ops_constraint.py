from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    FkSnapshot,
    HazardLevel,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    CreateIndexDdlSpec,
    OperationDependency,
    _TableOp,
    cols_key,
    dep,
    dep_absent,
    expr_referenced_columns,
    fk_spec,
    ident_len_hazards,
    require_table,
    with_table,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey(_TableOp):
    op_kind: ClassVar[str] = "add_foreign_key"
    table: str
    fk: FkSnapshot
    schema: str | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        fks = tuple(
            sorted(
                (*tbl.foreign_keys, replace(self.fk, validated=self.fk.enforced)),
                key=lambda f: f.name,
            )
        )
        return with_table(snapshot, replace(tbl, foreign_keys=fks))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.fk.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        fk, rs = self.fk, self.fk.ref_schema or eff
        req = {
            dep("table", eff, self.table),
            dep("table", rs, fk.ref_table),
            dep_absent("constraint", eff, self.table, fk.name),
            dep("unique", rs, fk.ref_table, cols_key(fk.ref_columns)),
            dep_absent("pk", rs, fk.ref_table),
        }
        req.update(dep("col", eff, self.table, c) for c in fk.columns)
        req.update(dep("col", rs, fk.ref_table, rc) for rc in fk.ref_columns)
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff_schema = self.schema or ctx.schema
        if ctx.online and not ctx.is_new_table and self.fk.enforced:
            return self._two_phase(
                replace(ctx, schema=eff_schema),
                self.fk.name,
                RustCompiledDdl.add_foreign_key(
                    eff_schema, self.table, fk_spec(self.fk), not_valid=True, enforced=True
                ),
                f"Add NOT VALID FK {self.fk.name} on {self.table}",
                f"Validate FK {self.fk.name} on {self.table}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_foreign_key(
            eff_schema, self.table, fk_spec(self.fk), not_valid=False, enforced=self.fk.enforced
        )
        return (
            self._step(
                ddl, f"Add FK {self.fk.name} on {self.table}", lock=LockMode.SHARE_ROW_EXCLUSIVE
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck(_TableOp):
    op_kind: ClassVar[str] = "add_check"
    table: str
    check: CheckSnapshot

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        chks = tuple(
            sorted(
                (*tbl.checks, replace(self.check, validated=self.check.enforced)),
                key=lambda c: c.name,
            )
        )
        return with_table(snapshot, replace(tbl, checks=chks))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.check.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        req = {
            dep("table", schema, self.table),
            dep_absent("constraint", schema, self.table, self.check.name),
        }
        known = known_cols_by_table.get(self.table, set())
        req.update(
            dep("col", schema, self.table, c)
            for c in expr_referenced_columns(self.check.expr_sql, known)
        )
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        if ctx.online and not ctx.is_new_table and self.check.enforced:
            return self._two_phase(
                ctx,
                self.check.name,
                RustCompiledDdl.add_check(
                    ctx.schema,
                    self.table,
                    self.check.name,
                    self.check.expr_sql,
                    not_valid=True,
                    enforced=True,
                ),
                f"Add NOT VALID CHECK {self.check.name} on {self.table}",
                f"Validate CHECK {self.check.name} on {self.table}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_check(
            ctx.schema,
            self.table,
            self.check.name,
            self.check.expr_sql,
            not_valid=False,
            enforced=self.check.enforced,
        )
        return (
            self._step(
                ddl,
                f"Add CHECK {self.check.name} on {self.table}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique(_TableOp):
    op_kind: ClassVar[str] = "add_unique"
    table: str
    unique: UniqueSnapshot
    transactional_only: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        uqs = tuple(sorted((*tbl.unique_constraints, self.unique), key=lambda u: u.name))
        return with_table(snapshot, replace(tbl, unique_constraints=uqs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.unique.name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("unique", schema, self.table, cols_key(self.unique.columns))})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        req = {
            dep("table", schema, self.table),
            dep_absent("constraint", schema, self.table, self.unique.name),
        }
        req.update(dep("col", schema, self.table, c) for c in self.unique.columns)
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        uq = self.unique
        if ctx.online and not ctx.is_new_table and not self.transactional_only:
            return (
                self._step(
                    RustCompiledDdl.create_index(
                        CreateIndexDdlSpec(
                            schema=ctx.schema,
                            table=self.table,
                            name=uq.name,
                            columns=list(uq.columns),
                            unique=True,
                            nulls_not_distinct=uq.nulls_not_distinct,
                            concurrently=True,
                        )
                    ),
                    f"Build unique index CONCURRENTLY {uq.name}",
                    op_kind="create_index",
                    transactional=False,
                    lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
                ),
                self._step(
                    RustCompiledDdl.add_unique_using_index(
                        ctx.schema, self.table, uq.name, uq.name
                    ),
                    f"Attach UNIQUE constraint {uq.name} via index",
                    separate_tx=True,
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                ),
            )
        ddl = RustCompiledDdl.add_unique(
            ctx.schema,
            self.table,
            uq.name,
            list(uq.columns),
            nulls_not_distinct=uq.nulls_not_distinct,
        )
        return (self._step(ddl, f"Add UNIQUE constraint {uq.name}"),)


@dataclass(frozen=True, kw_only=True, slots=True)
class AddPrimaryKey(_TableOp):
    op_kind: ClassVar[str] = "add_primary_key"
    table: str
    name: str
    columns: tuple[str, ...]

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        col_set = set(self.columns)
        missing = col_set - set(tbl.column_map())
        if missing:
            raise MigrationError(
                f"Cannot apply add_primary_key on {self.table}: missing columns {sorted(missing)}"
            )
        new_cols = tuple(
            replace(c, primary_key=True, nullable=False) if c.name in col_set else c
            for c in tbl.columns
        )
        return with_table(snapshot, replace(tbl, columns=new_cols))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("unique", schema, self.table, cols_key(self.columns)),
                dep("pk", schema, self.table),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        req = {
            dep("table", schema, self.table),
            dep_absent("pk", schema, self.table),
            dep_absent("constraint", schema, self.table, self.name),
        }
        req.update(dep("col", schema, self.table, c) for c in self.columns)
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.add_primary_key(ctx.schema, self.table, self.name, list(self.columns))
        return (
            self._step(
                ddl,
                f"Add PRIMARY KEY {self.name} on {self.table}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=not ctx.is_new_table,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddTemporalConstraint(_TableOp):
    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: str
    temporal: TemporalSnapshot

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        tcs = tuple(sorted((*tbl.temporal_constraints, self.temporal), key=lambda x: x.name))
        return with_table(snapshot, replace(tbl, temporal_constraints=tcs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.temporal.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tc = self.temporal
        req = {
            dep("table", schema, self.table),
            dep_absent("constraint", schema, self.table, tc.name),
        }
        req.update(dep("col", schema, self.table, c) for c in (*tc.columns, tc.range_column))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        tc = self.temporal
        ddl = RustCompiledDdl.add_temporal_constraint(
            ctx.schema, self.table, tc.name, list(tc.columns), tc.range_column, tc.is_primary_key
        )
        return (self._step(ddl, f"Add temporal constraint {tc.name} on {self.table}", retry=True),)
