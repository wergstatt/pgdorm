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
    dep,
    dep_absent,
    expr_referenced_columns,
    ident_len_hazards,
    is_safe_type_widening,
    update_column,
)
from pgdorm.model import auto_nn_ident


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
            {dep("table", schema, self.table), dep("col", schema, self.table, self.column)}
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
