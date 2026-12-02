from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    HazardLevel,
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
    col_spec,
    dep,
    expr_referenced_columns,
    ident_len_hazards,
    is_volatile_default,
    max_hazard_level,
    rename_in_tuple,
    require_table,
    with_table,
)
from pgdorm.migrate._plan._seq_helpers import sequence_ddls_for_columns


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
class AddColumn(_TableOp):
    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        if self.column.name in tbl.column_map():
            raise MigrationError(
                f"Cannot apply add_column: {self.table}.{self.column.name} already exists"
            )
        return with_table(snapshot, replace(tbl, columns=(*tbl.columns, self.column)))

    def _existing_table_hazard(self) -> MigrationHazard | None:
        col, t = self.column, self.table
        if (
            not col.nullable
            and col.default_sql is None
            and not col.identity
            and col.generated_expr is None
        ):
            return MigrationHazard(
                level=HazardLevel.BREAKING,
                code="add_not_null_without_default",
                table=t,
                message=(
                    f"Adding NOT NULL column {t}.{col.name} without a DEFAULT fails if the table "
                    "already contains rows."
                ),
                suggestion=(
                    "Add as nullable, backfill via RunPython, then use pg.set_not_null(...) for "
                    "PG 18 online NOT VALID validation."
                ),
            )
        if is_volatile_default(col.default_sql):
            return MigrationHazard(
                level=HazardLevel.BREAKING,
                code="volatile_column_default_rewrite",
                table=t,
                message=(
                    f"Adding column {t}.{col.name} with volatile DEFAULT ({col.default_sql}) "
                    "rewrites the entire table under ACCESS EXCLUSIVE lock."
                ),
                suggestion=(
                    "Add nullable without default, SET DEFAULT, backfill in batches, then "
                    "validate NOT NULL online."
                ),
            )
        if col.identity:
            return MigrationHazard(
                level=HazardLevel.BREAKING,
                code="add_identity_column_rewrite",
                table=t,
                message=(
                    f"Adding IDENTITY column {t}.{col.name} to an existing table rewrites the "
                    "entire table under ACCESS EXCLUSIVE lock."
                ),
                suggestion=(
                    "Schedule a maintenance window, use --mode bind to keep existing keys "
                    "untouched, or pass allow_breaking=True."
                ),
            )
        if col.generated_expr is not None and col.generated_stored:
            return MigrationHazard(
                level=HazardLevel.BREAKING,
                code="stored_generated_column_rewrite",
                table=t,
                message=(
                    f"Adding STORED generated column {t}.{col.name} rewrites the table under "
                    "ACCESS EXCLUSIVE lock."
                ),
                suggestion="Use PG 18 default VIRTUAL generated column instead.",
            )
        return None

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        found = list(ident_len_hazards(self.column.name, self.table))
        if not is_new_table and (h := self._existing_table_hazard()) is not None:
            found.append(h)
        return tuple(found)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("col", schema, self.table, self.column.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        col = self.column
        req = {
            dep("table", schema, self.table),
            dep("col", schema, self.table, col.name, state="absent"),
        }
        if col.generated_expr is not None:
            known = known_cols_by_table.get(self.table, set()) - {col.name}
            for ref_c in expr_referenced_columns(col.generated_expr, known):
                req.add(dep("col", schema, self.table, ref_c))
                req.add(dep("col_type", schema, self.table, ref_c))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        level = (
            HazardLevel.SAFE
            if ctx.is_new_table
            else max_hazard_level(
                tuple(h for h in ctx.op_hazards if h.code != "identifier_too_long")
            )
        )
        seq_before, seq_after = sequence_ddls_for_columns(
            (self.column,), table_schema=ctx.schema, table_name=self.table
        )
        ddl = RustCompiledDdl.add_column(ctx.schema, self.table, col_spec(self.column))
        desc = f"Add column {self.table}.{self.column.name}"
        return tuple(
            self._step(d, desc, hazard=level, retry=not ctx.is_new_table)
            for d in (*seq_before, ddl, *seq_after)
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn(_TableOp):
    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        if self.column not in tbl.column_map():
            raise MigrationError(
                f"Cannot apply drop_column: {self.table}.{self.column} does not exist"
            )
        new_cols = tuple(c for c in tbl.columns if c.name != self.column)
        new_idxs = tuple(i for i in tbl.indexes if self.column not in i.columns)
        return with_table(snapshot, replace(tbl, columns=new_cols, indexes=new_idxs))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_column",
                table=self.table,
                message=(
                    f"Dropping column {self.table}.{self.column} permanently removes data "
                    "and breaks queries referencing it."
                ),
                suggestion="Pass allow_destructive=True once all readers stop selecting it.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        out = {dep("col", schema, self.table, self.column, state="absent")}
        if current is not None and self.table in current.tables:
            cur_col = current.tables[self.table].column_map().get(self.column)
            if cur_col is not None and cur_col.generated_expr is not None:
                known = set(current.tables[self.table].column_map()) - {self.column}
                out.update(
                    dep("gen_dep", schema, self.table, rc, state="absent")
                    for rc in expr_referenced_columns(cur_col.generated_expr, known)
                )
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", schema, self.table),
                dep("col_dep", schema, self.table, self.column, state="absent"),
                dep("gen_dep", schema, self.table, self.column, state="absent"),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_column(ctx.schema, self.table, self.column)
        return (
            self._step(
                ddl,
                f"Drop column {self.table}.{self.column}",
                hazard=HazardLevel.DESTRUCTIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn(_TableOp):
    op_kind: ClassVar[str] = "rename_column"
    table: str
    old_name: str
    new_name: str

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
        return SchemaSnapshot(schema=snapshot.schema, tables=tables)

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
        return frozenset(
            {
                dep("col", schema, self.table, self.old_name, state="absent"),
                dep("col", schema, self.table, self.new_name),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_column(ctx.schema, self.table, self.old_name, self.new_name)
        desc = f"Rename column {self.table}.{self.old_name} -> {self.new_name}"
        return (self._step(ddl, desc, hazard=HazardLevel.BREAKING, retry=True),)
