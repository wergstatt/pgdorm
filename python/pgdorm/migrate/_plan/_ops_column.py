from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    HazardLevel,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _TableOp,
    col_spec,
    dep,
    dep_absent,
    expr_referenced_columns,
    ident_len_hazards,
    is_safe_type_widening,
    is_volatile_default,
    max_hazard_level,
    require_table,
    sequence_ddls_for_columns,
    update_column,
    with_table,
)
from pgdorm.model import auto_nn_ident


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
                    "Add as nullable, backfill via RunPython, then use pgm.SetNotNull(...) for "
                    "online NOT VALID validation."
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
                    "Schedule a maintenance window, keep the existing key via "
                    "`pk_strategy=PkStrategy.RENAME`, or pass allow_breaking=True."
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
                suggestion="Use default VIRTUAL generated column instead.",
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
            dep_absent("col", schema, self.table, col.name),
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
        out = {dep_absent("col", schema, self.table, self.column)}
        if current is not None and self.table in current.tables:
            cur_col = current.tables[self.table].column_map().get(self.column)
            if cur_col is not None and cur_col.generated_expr is not None:
                known = set(current.tables[self.table].column_map()) - {self.column}
                out.update(
                    dep_absent("gen_dep", schema, self.table, rc)
                    for rc in expr_referenced_columns(cur_col.generated_expr, known)
                )
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", schema, self.table),
                dep_absent("col_dep", schema, self.table, self.column),
                dep_absent("gen_dep", schema, self.table, self.column),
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
class AlterColumnType(_TableOp):
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        norm_ty = normalize_pg_type(self.new_type)
        return update_column(
            snapshot, self.table, self.column, self.op_kind, lambda c: replace(c, pg_type=norm_ty)
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        new_ty = normalize_pg_type(self.new_type)
        if is_safe_type_widening(self.old_type, new_ty):
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="alter_column_type_rewrite",
                table=self.table,
                message=(
                    f"Changing {self.table}.{self.column} from {self.old_type or '?'} to {new_ty} "
                    "requires a full table rewrite under ACCESS EXCLUSIVE."
                ),
                suggestion=(
                    "Use expand/contract (add new column + backfill + swap) or "
                    "pass allow_destructive=True."
                ),
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("col_type", schema, self.table, self.column)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", schema, self.table),
                dep_absent("gen_dep", schema, self.table, self.column),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        new_ty = normalize_pg_type(self.new_type)
        level = (
            HazardLevel.LOCK_SENSITIVE
            if is_safe_type_widening(self.old_type, new_ty)
            else HazardLevel.DESTRUCTIVE
        )
        ddl = RustCompiledDdl.alter_column_type(
            ctx.schema, self.table, self.column, new_ty, using_sql=self.using_sql
        )
        desc = f"Alter column type {self.table}.{self.column} -> {new_ty}"
        return (self._step(ddl, desc, hazard=level, retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnExpression(_TableOp):
    op_kind: ClassVar[str] = "alter_column_expression"
    table: str
    column: str
    old_expr: str | None = None
    new_expr: str
    stored: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        norm = normalize_sql_expr(self.new_expr) or self.new_expr
        return update_column(
            snapshot,
            self.table,
            self.column,
            self.op_kind,
            lambda c: replace(c, generated_expr=norm, generated_stored=self.stored),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if not self.stored:
            return ()
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="stored_generated_column_rewrite",
                table=self.table,
                message=(
                    f"Changing STORED generated expression on {self.table}.{self.column} "
                    "rewrites the table under ACCESS EXCLUSIVE lock."
                ),
                suggestion="Use VIRTUAL generated columns or pass allow_breaking=True.",
            ),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        req = {dep("table", schema, self.table)}
        known = known_cols_by_table.get(self.table, set()) - {self.column}
        for ref_c in expr_referenced_columns(self.new_expr, known):
            req.add(dep("col", schema, self.table, ref_c))
            req.add(dep("col_type", schema, self.table, ref_c))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.alter_column_expression(
            ctx.schema, self.table, self.column, self.new_expr
        )
        level = HazardLevel.BREAKING if self.stored else HazardLevel.SAFE
        desc = f"Alter generated expression on {self.table}.{self.column}"
        return (self._step(ddl, desc, hazard=level, retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class IdentitySeqOptions:
    start_with: int | None = None
    increment_by: int | None = None
    min_value: int | None = None
    max_value: int | None = None
    cache: int | None = None
    cycle: bool | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumnIdentity(_TableOp):
    op_kind: ClassVar[str] = "add_column_identity"
    table: str
    column: str
    seq_options: IdentitySeqOptions | None = None

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        def _set_identity(col: ColumnSnapshot) -> ColumnSnapshot:
            if col.default_sql is not None:
                raise MigrationError(
                    f"Cannot apply add_column_identity on {self.table}.{self.column}: "
                    "column still has a DEFAULT"
                )
            return replace(col, identity=True)

        return update_column(snapshot, self.table, self.column, self.op_kind, _set_identity)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("identity", schema, self.table, self.column)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep_absent("default", schema, self.table, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.add_column_identity(
            ctx.schema, self.table, self.column, self.seq_options
        )
        return (self._step(ddl, f"Add identity on {self.table}.{self.column}", retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnIdentity(_TableOp):
    op_kind: ClassVar[str] = "drop_column_identity"
    table: str
    column: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return update_column(
            snapshot, self.table, self.column, self.op_kind, lambda c: replace(c, identity=False)
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_column_identity(ctx.schema, self.table, self.column)
        return (self._step(ddl, f"Drop identity on {self.table}.{self.column}", retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault(_TableOp):
    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        norm = normalize_sql_expr(self.default_sql)
        return update_column(
            snapshot, self.table, self.column, self.op_kind, lambda c: replace(c, default_sql=norm)
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.set_column_default(
            ctx.schema, self.table, self.column, self.default_sql
        )
        desc = f"Set default on {self.table}.{self.column}"
        return (self._step(ddl, desc, retry=not ctx.is_new_table),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault(_TableOp):
    op_kind: ClassVar[str] = "drop_column_default"
    table: str
    column: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return update_column(
            snapshot, self.table, self.column, self.op_kind, lambda c: replace(c, default_sql=None)
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep_absent("default", schema, self.table, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_column_default(ctx.schema, self.table, self.column)
        desc = f"Drop default on {self.table}.{self.column}"
        return (self._step(ddl, desc, retry=not ctx.is_new_table),)


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull(_TableOp):
    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None

    def _effective_name(self) -> str:
        return self.constraint_name or auto_nn_ident(self.table, self.column)

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        eff = self._effective_name()
        return update_column(
            snapshot,
            self.table,
            self.column,
            self.op_kind,
            lambda c: replace(c, nullable=False, not_null_constraint=eff, not_null_validated=True),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self._effective_name(), self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", schema, self.table),
                dep("col", schema, self.table, self.column),
                dep("backfill", schema, self.table, self.column),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        cname = self._effective_name()
        if ctx.online and not ctx.is_new_table:
            return self._two_phase(
                ctx,
                cname,
                RustCompiledDdl.add_not_null_not_valid(ctx.schema, self.table, self.column, cname),
                f"Add NOT NULL NOT VALID on {self.table}.{self.column}",
                f"Validate NOT NULL constraint {cname} on {self.table}",
                lock=LockMode.ACCESS_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.set_not_null(ctx.schema, self.table, self.column)
        return (self._step(ddl, f"Set NOT NULL on {self.table}.{self.column}"),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull(_TableOp):
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return update_column(
            snapshot,
            self.table,
            self.column,
            self.op_kind,
            lambda c: replace(c, nullable=True, not_null_constraint=None, not_null_validated=True),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_not_null(ctx.schema, self.table, self.column)
        desc = f"Drop NOT NULL on {self.table}.{self.column}"
        return (self._step(ddl, desc, hazard=HazardLevel.LOCK_SENSITIVE, retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RestartIdentity(_TableOp):
    op_kind: ClassVar[str] = "restart_identity"
    table: str
    column: str
    start_with: int

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("identity", schema, self.table, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.restart_identity(ctx.schema, self.table, self.column, self.start_with)
        desc = f"Restart identity {self.table}.{self.column} at {self.start_with}"
        return (self._step(ddl, desc, retry=not ctx.is_new_table),)
