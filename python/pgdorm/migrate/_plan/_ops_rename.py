from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._expr_rewrite import rewrite_table_column_refs
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _TableOp,
    dep,
    dep_absent,
    ident_len_hazards,
    rename_in_tuple,
    require_table,
    with_table,
)
from pgdorm.migrate.enums import DependencyState


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameConstraint(_TableOp):
    op_kind: ClassVar[str] = "rename_constraint"
    table: str
    old_name: str
    new_name: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        matched = False
        pk_name = tbl.primary_key_name
        if pk_name == self.old_name:
            pk_name = self.new_name
            matched = True
        fks = tuple(
            replace(f, name=self.new_name) if f.name == self.old_name else f
            for f in tbl.foreign_keys
        )
        uqs = tuple(
            replace(u, name=self.new_name) if u.name == self.old_name else u
            for u in tbl.unique_constraints
        )
        chks = tuple(
            replace(c, name=self.new_name) if c.name == self.old_name else c for c in tbl.checks
        )
        tcs = tuple(
            replace(t, name=self.new_name) if t.name == self.old_name else t
            for t in tbl.temporal_constraints
        )
        cols = tuple(
            replace(c, not_null_constraint=self.new_name)
            if c.not_null_constraint == self.old_name
            else c
            for c in tbl.columns
        )
        matched = (
            matched
            or fks != tbl.foreign_keys
            or uqs != tbl.unique_constraints
            or chks != tbl.checks
            or tcs != tbl.temporal_constraints
            or cols != tbl.columns
        )
        if not matched:
            raise MigrationError(
                f"Cannot apply rename_constraint: constraint {self.old_name!r} not found on "
                f"{self.table!r}"
            )
        return with_table(
            snapshot,
            replace(
                tbl,
                columns=cols,
                primary_key_name=pk_name,
                foreign_keys=fks,
                unique_constraints=uqs,
                checks=chks,
                temporal_constraints=tcs,
            ),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("constraint", schema, self.table, self.old_name, state=DependencyState.ABSENT),
                dep("constraint", schema, self.table, self.new_name),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("table", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_constraint(
            ctx.schema, self.table, self.old_name, self.new_name
        )
        return (
            self._step(
                ddl,
                f"Rename constraint {self.old_name} to {self.new_name} on {self.table}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameIndex(_TableOp):
    op_kind: ClassVar[str] = "rename_index"
    table: str
    old_name: str
    new_name: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        new_idxs = tuple(
            replace(i, name=self.new_name) if i.name == self.old_name else i for i in tbl.indexes
        )
        if new_idxs == tbl.indexes:
            raise MigrationError(
                f"Cannot apply rename_index: index {self.old_name!r} not found on {self.table!r}"
            )
        return with_table(snapshot, replace(tbl, indexes=new_idxs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("index", schema, self.table, self.old_name, state=DependencyState.ABSENT),
                dep("index", schema, self.table, self.new_name),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("table", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_index(ctx.schema, self.old_name, self.new_name)
        return (
            self._step(
                ddl,
                f"Rename index {self.old_name} to {self.new_name} on {self.table}",
                lock=LockMode.ACCESS_EXCLUSIVE,
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


def _rename_table_column_refs(tbl: TableSnapshot, old: str, new: str) -> TableSnapshot:
    col_map = {old: new}
    t_names = (tbl.name,)
    new_cols = tuple(
        replace(
            c,
            name=new if c.name == old else c.name,
            generated_expr=(
                rewrite_table_column_refs(c.generated_expr, col_map, table_names=t_names)
                if c.generated_expr is not None
                else None
            ),
        )
        for c in tbl.columns
    )
    new_uqs = tuple(
        replace(u, columns=rename_in_tuple(u.columns, old, new)) for u in tbl.unique_constraints
    )
    new_chks = tuple(
        replace(ck, expr_sql=rewrite_table_column_refs(ck.expr_sql, col_map, table_names=t_names))
        for ck in tbl.checks
    )
    new_tcs = tuple(
        replace(
            tc,
            columns=rename_in_tuple(tc.columns, old, new),
            range_column=new if tc.range_column == old else tc.range_column,
        )
        for tc in tbl.temporal_constraints
    )
    new_idxs = tuple(
        replace(
            i,
            columns=rename_in_tuple(i.columns, old, new),
            where_sql=(
                rewrite_table_column_refs(i.where_sql, col_map, table_names=t_names)
                if i.where_sql is not None
                else None
            ),
        )
        for i in tbl.indexes
    )
    new_part = (
        replace(tbl.partition_by, columns=rename_in_tuple(tbl.partition_by.columns, old, new))
        if tbl.partition_by is not None
        else None
    )
    return replace(
        tbl,
        columns=new_cols,
        primary_key_columns=rename_in_tuple(tbl.primary_key_columns, old, new),
        unique_constraints=new_uqs,
        checks=new_chks,
        temporal_constraints=new_tcs,
        indexes=new_idxs,
        partition_by=new_part,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn(_TableOp):
    op_kind: ClassVar[str] = "rename_column"
    table: str
    old_name: str
    new_name: str
    schema: str | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        col_map = tbl.column_map()
        if self.old_name not in col_map:
            raise MigrationError(
                f"Cannot apply rename_column: {self.table}.{self.old_name} does not exist"
            )
        if self.new_name in col_map:
            raise MigrationError(
                f"Cannot apply rename_column: {self.table}.{self.new_name} already exists"
            )
        renamed = _rename_table_column_refs(tbl, self.old_name, self.new_name)
        tables: dict[str, TableSnapshot] = {}
        for tname, cur in snapshot.tables.items():
            base = renamed if tname == self.table else cur
            updated_fks = tuple(
                replace(
                    fk,
                    columns=(
                        rename_in_tuple(fk.columns, self.old_name, self.new_name)
                        if tname == self.table
                        else fk.columns
                    ),
                    ref_columns=(
                        rename_in_tuple(fk.ref_columns, self.old_name, self.new_name)
                        if (fk.ref_schema or snapshot.schema) == snapshot.schema
                        and fk.ref_table == self.table
                        else fk.ref_columns
                    ),
                )
                for fk in base.foreign_keys
            )
            tables[tname] = replace(base, foreign_keys=updated_fks)
        return replace(snapshot, tables=tables)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            *ident_len_hazards(self.new_name, self.table),
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="rename_column",
                table=self.table,
                message=(
                    f"Renaming {self.table}.{self.old_name} -> {self.new_name} breaks older "
                    "replicas still selecting the old column name."
                ),
                suggestion="Coordinate deploy or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        return frozenset(
            {
                dep_absent("col", eff, self.table, self.old_name),
                dep("col", eff, self.table, self.new_name),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_column(
            self.schema or ctx.schema, self.table, self.old_name, self.new_name
        )
        return (
            self._step(
                ddl,
                f"Rename column {self.table}.{self.old_name} -> {self.new_name}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )
