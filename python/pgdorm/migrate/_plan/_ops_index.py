from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import IndexMethod, IndexOrder, _require_enum
from pgdorm.migrate._catalog import (
    HazardLevel,
    IndexSnapshot,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    CreateIndexDdlSpec,
    OperationDependency,
    _TableOp,
    dep,
    ident_len_hazards,
    require_table,
    with_table,
)
from pgdorm.migrate.enums import ConstraintKind, DependencyState


@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint(_TableOp):
    op_kind: ClassVar[str] = "drop_constraint"
    table: str
    name: str
    constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN
    schema: str | None = None

    def __post_init__(self) -> None:
        _require_enum(self.constraint_kind, ConstraintKind, param="constraint_kind")

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        fks = tuple(f for f in tbl.foreign_keys if f.name != self.name)
        uqs = tuple(u for u in tbl.unique_constraints if u.name != self.name)
        chks = tuple(c for c in tbl.checks if c.name != self.name)
        tcs = tuple(t for t in tbl.temporal_constraints if t.name != self.name)
        matched = (
            len(fks) < len(tbl.foreign_keys)
            or len(uqs) < len(tbl.unique_constraints)
            or len(chks) < len(tbl.checks)
            or len(tcs) < len(tbl.temporal_constraints)
        )
        cols = tbl.columns
        is_pk_drop = (
            self.constraint_kind is ConstraintKind.PK
            or tbl.primary_key_name == self.name
            or self.name.endswith("_pkey")
        )
        pk_cols = tbl.primary_key_columns
        pk_name = tbl.primary_key_name
        if not matched and is_pk_drop and any(c.primary_key for c in cols):
            cols = tuple(replace(c, primary_key=False) for c in cols)
            pk_cols = ()
            pk_name = None
            matched = True
        if not matched:
            raise MigrationError(
                f"Cannot apply drop_constraint: constraint {self.name!r} not found on "
                f"{self.table!r}"
            )
        return with_table(
            snapshot,
            replace(
                tbl,
                columns=cols,
                primary_key_columns=pk_cols,
                primary_key_name=pk_name,
                foreign_keys=fks,
                unique_constraints=uqs,
                checks=chks,
                temporal_constraints=tcs,
            ),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if self.constraint_kind not in (
            ConstraintKind.FK,
            ConstraintKind.PK,
            ConstraintKind.UNIQUE,
            ConstraintKind.TEMPORAL,
        ):
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="drop_constraint",
                table=self.table,
                message=(
                    f"Dropping {self.constraint_kind.upper()} constraint {self.name!r} on "
                    f"{self.table!r} removes database-enforced integrity."
                ),
                suggestion=(
                    "Verify no consumers rely on this constraint or pass allow_breaking=True."
                ),
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        out = {dep("constraint", schema, self.table, self.name, state=DependencyState.ABSENT)}
        if current is None or self.table not in current.tables:
            return frozenset(out)
        tbl = current.tables[self.table]
        for fk in tbl.foreign_keys:
            if fk.name == self.name:
                out.add(
                    dep(
                        "incoming_fk",
                        fk.ref_schema or schema,
                        fk.ref_table,
                        state=DependencyState.ABSENT,
                    )
                )
                out.update(
                    dep("col_dep", schema, self.table, c, state=DependencyState.ABSENT)
                    for c in fk.columns
                )
        for uq in tbl.unique_constraints:
            if uq.name == self.name:
                out.update(
                    dep("col_dep", schema, self.table, c, state=DependencyState.ABSENT)
                    for c in uq.columns
                )
        if (
            self.constraint_kind is ConstraintKind.PK
            or tbl.primary_key_name == self.name
            or self.name.endswith("_pkey")
        ):
            out.add(dep("pk", schema, self.table, state=DependencyState.ABSENT))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        if self.constraint_kind is ConstraintKind.PK or self.name.endswith("_pkey"):
            return frozenset({dep("incoming_fk", schema, self.table, state=DependencyState.ABSENT)})
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_constraint(self.schema or ctx.schema, self.table, self.name)
        desc = f"Drop constraint {self.name} on {self.table}"
        return (self._step(ddl, desc, hazard=HazardLevel.LOCK_SENSITIVE, retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint(_TableOp):
    op_kind: ClassVar[str] = "validate_constraint"
    table: str
    name: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        new_cols = tuple(
            replace(c, not_null_validated=True) if c.not_null_constraint == self.name else c
            for c in tbl.columns
        )
        new_fks = tuple(
            replace(f, validated=True) if f.name == self.name else f for f in tbl.foreign_keys
        )
        new_chks = tuple(
            replace(c, validated=True) if c.name == self.name else c for c in tbl.checks
        )
        return with_table(
            snapshot, replace(tbl, columns=new_cols, foreign_keys=new_fks, checks=new_chks)
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.validate_constraint(ctx.schema, self.table, self.name)
        return (
            self._step(
                ddl,
                f"Validate constraint {self.name} on {self.table}",
                separate_tx=True,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterConstraintEnforced(_TableOp):
    op_kind: ClassVar[str] = "alter_constraint_enforced"
    table: str
    name: str
    enforced: bool

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        found = any(f.name == self.name for f in tbl.foreign_keys) or any(
            c.name == self.name for c in tbl.checks
        )
        if not found:
            raise MigrationError(
                f"Cannot apply alter_constraint_enforced: constraint {self.name!r} "
                f"not found on {self.table!r}"
            )
        fks = tuple(
            replace(f, enforced=self.enforced, validated=self.enforced)
            if f.name == self.name
            else f
            for f in tbl.foreign_keys
        )
        chks = tuple(
            replace(c, enforced=self.enforced, validated=self.enforced)
            if c.name == self.name
            else c
            for c in tbl.checks
        )
        return with_table(snapshot, replace(tbl, foreign_keys=fks, checks=chks))

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("table", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.alter_constraint_enforced(
            ctx.schema, self.table, self.name, self.enforced
        )
        mode = "ENFORCED" if self.enforced else "NOT ENFORCED"
        return (
            self._step(
                ddl,
                f"Alter constraint {self.name} on {self.table} to {mode}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex(_TableOp):
    op_kind: ClassVar[str] = "create_index"
    table: str
    index: IndexSnapshot
    partitioned: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        idxs = tuple(sorted((*tbl.indexes, replace(self.index, valid=True)), key=lambda i: i.name))
        return with_table(snapshot, replace(tbl, indexes=idxs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.index.name, self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        req = {
            dep("table", schema, self.table),
            dep("index", schema, self.table, self.index.name, state=DependencyState.ABSENT),
        }
        req.update(
            dep("col", schema, self.table, c)
            for i, c in enumerate(self.index.columns)
            if i >= len(self.index.exprs) or self.index.exprs[i] is None
        )
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        use_concurrent = ctx.online and not ctx.is_new_table and not self.partitioned
        ddl = RustCompiledDdl.create_index(
            CreateIndexDdlSpec(
                schema=ctx.schema,
                table=self.table,
                name=self.index.name,
                columns=list(self.index.columns),
                unique=self.index.unique,
                nulls_not_distinct=self.index.nulls_not_distinct,
                concurrently=use_concurrent,
                where_sql=self.index.where_sql,
                column_orders=[IndexOrder(o) for o in self.index.column_orders] or None,
                using=IndexMethod(self.index.using.lower()),
                opclass=self.index.opclass,
                exprs=list(self.index.exprs),
            )
        )
        return (
            self._step(
                ddl,
                f"Create index {self.index.name} on {self.table}",
                transactional=not use_concurrent,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.SHARE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex(_TableOp):
    op_kind: ClassVar[str] = "drop_index"
    table: str
    name: str
    partitioned: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        new_idxs = tuple(i for i in tbl.indexes if i.name != self.name)
        if len(new_idxs) == len(tbl.indexes):
            raise MigrationError(
                f"Cannot apply drop_index: index {self.name!r} not found on {self.table!r}"
            )
        return with_table(snapshot, replace(tbl, indexes=new_idxs))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        out = {dep("index", schema, self.table, self.name, state=DependencyState.ABSENT)}
        if current is not None and self.table in current.tables:
            for idx in current.tables[self.table].indexes:
                if idx.name == self.name:
                    out.update(
                        dep("col_dep", schema, self.table, c, state=DependencyState.ABSENT)
                        for c in idx.columns
                    )
        return frozenset(out)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        use_concurrent = ctx.online and not self.partitioned
        ddl = RustCompiledDdl.drop_index(ctx.schema, self.name, concurrently=use_concurrent)
        return (
            self._step(
                ddl,
                f"Drop index {self.name}",
                transactional=not use_concurrent,
                lock=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=not use_concurrent,
            ),
        )
