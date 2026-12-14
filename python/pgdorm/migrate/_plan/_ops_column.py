from dataclasses import dataclass
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    normalize_pg_type,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _ColumnOp,
    _TableOp,
    col_spec,
    dep,
    dep_absent,
    expr_referenced_columns,
    hazard,
    ident_len_hazards,
    is_safe_type_widening,
    is_volatile_default,
    max_hazard_level,
    resolve_table_key,
    split_table,
)
from pgdorm.model import auto_nn_ident


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumn(_TableOp):
    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot

    def _existing_table_hazard(self) -> MigrationHazard | None:
        col, t = self.column, self.table
        if (
            not col.nullable
            and col.default_sql is None
            and not col.identity
            and col.generated_expr is None
        ):
            return hazard(
                HazardLevel.BREAKING,
                "add_not_null_without_default",
                t,
                f"Adding NOT NULL column {t}.{col.name} without a DEFAULT fails if the table "
                "already contains rows.",
                "Add as nullable, backfill via RunPython, then use pgm.SetNotNull(...) for "
                "online NOT VALID validation.",
            )
        if is_volatile_default(col.default_sql):
            return hazard(
                HazardLevel.BREAKING,
                "volatile_column_default_rewrite",
                t,
                f"Adding column {t}.{col.name} with volatile DEFAULT ({col.default_sql}) "
                "rewrites the entire table under ACCESS EXCLUSIVE lock.",
                "Add nullable without default, SET DEFAULT, backfill in batches, then "
                "validate NOT NULL online.",
            )
        if col.identity:
            return hazard(
                HazardLevel.BREAKING,
                "add_identity_column_rewrite",
                t,
                f"Adding IDENTITY column {t}.{col.name} to an existing table rewrites the "
                "entire table under ACCESS EXCLUSIVE lock.",
                "Schedule a maintenance window or pass allow_breaking=True.",
            )
        if col.generated_expr is not None and col.generated_stored:
            return hazard(
                HazardLevel.BREAKING,
                "stored_generated_column_rewrite",
                t,
                f"Adding STORED generated column {t}.{col.name} rewrites the table under "
                "ACCESS EXCLUSIVE lock.",
                "Use default VIRTUAL generated column instead.",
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
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("col", eff, bare, self.column.name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        col = self.column
        req = {dep("table", eff, bare), dep_absent("col", eff, bare, col.name)}
        if col.generated_expr is not None:
            known = (
                known_cols_by_table.get(self.table) or known_cols_by_table.get(bare, set())
            ) - {col.name}
            for ref_c in expr_referenced_columns(col.generated_expr, known):
                req.update((dep("col", eff, bare, ref_c), dep("col_type", eff, bare, ref_c)))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        level = (
            HazardLevel.SAFE
            if ctx.is_new_table
            else max_hazard_level(
                tuple(h for h in ctx.op_hazards if h.code != "identifier_too_long")
            )
        )
        ddl = RustCompiledDdl.add_column(eff, bare, col_spec(self.column))
        return (
            self._step(
                ddl,
                f"Add column {bare}.{self.column.name}",
                hazard=level,
                retry=not ctx.is_new_table,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn(_ColumnOp):
    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "drop_column",
                self.table,
                f"Dropping column {self.table}.{self.column} permanently removes data "
                "and breaks queries referencing it.",
                "Pass allow_destructive=True once all readers stop selecting it.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        out = {dep_absent("col", eff, bare, self.column)}
        if current is not None and (
            tbl := current.tables.get(resolve_table_key(current, self.table))
        ):
            cur_col = tbl.column_map().get(self.column)
            if cur_col is not None and cur_col.generated_expr is not None:
                known = set(tbl.column_map()) - {self.column}
                out.update(
                    dep_absent("gen_dep", eff, bare, rc)
                    for rc in expr_referenced_columns(cur_col.generated_expr, known)
                )
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("col_dep", eff, bare, self.column),
                dep_absent("gen_dep", eff, bare, self.column),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.drop_column(eff, bare, self.column)
        return (
            self._step(
                ddl, f"Drop column {bare}.{self.column}", hazard=HazardLevel.DESTRUCTIVE, retry=True
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnType(_ColumnOp):
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        new_ty = normalize_pg_type(self.new_type)
        if is_safe_type_widening(self.old_type, new_ty):
            return ()
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "alter_column_type_rewrite",
                self.table,
                f"Changing {self.table}.{self.column} from {self.old_type or '?'} to {new_ty} "
                "requires a full table rewrite under ACCESS EXCLUSIVE.",
                "Use expand/contract (add new column + backfill + swap) or "
                "pass allow_destructive=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("col_type", eff, bare, self.column)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("table", eff, bare), dep_absent("gen_dep", eff, bare, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.using_sql, label=f"USING on {self.column!r}")
        eff, bare = split_table(self.table, ctx.schema)
        new_ty = normalize_pg_type(self.new_type)
        level = (
            HazardLevel.LOCK_SENSITIVE
            if is_safe_type_widening(self.old_type, new_ty)
            else HazardLevel.DESTRUCTIVE
        )
        ddl = RustCompiledDdl.alter_column_type(
            eff, bare, self.column, new_ty, using_sql=self.using_sql
        )
        return (
            self._step(
                ddl, f"Alter column type {bare}.{self.column} -> {new_ty}", hazard=level, retry=True
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnExpression(_ColumnOp):
    op_kind: ClassVar[str] = "alter_column_expression"
    table: str
    column: str
    old_expr: str | None = None
    new_expr: str
    stored: bool = False

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if not self.stored:
            return ()
        return (
            hazard(
                HazardLevel.BREAKING,
                "stored_generated_column_rewrite",
                self.table,
                f"Changing STORED generated expression on {self.table}.{self.column} "
                "rewrites the table under ACCESS EXCLUSIVE lock.",
                "Use VIRTUAL generated columns or pass allow_breaking=True.",
            ),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        known = (known_cols_by_table.get(self.table) or known_cols_by_table.get(bare, set())) - {
            self.column
        }
        req = {dep("table", eff, bare)}
        for ref_c in expr_referenced_columns(self.new_expr, known):
            req.update((dep("col", eff, bare, ref_c), dep("col_type", eff, bare, ref_c)))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.new_expr, label=f"generated expression on {self.column!r}")
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.alter_column_expression(eff, bare, self.column, self.new_expr)
        level = HazardLevel.BREAKING if self.stored else HazardLevel.SAFE
        return (
            self._step(
                ddl, f"Alter generated expression on {bare}.{self.column}", hazard=level, retry=True
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault(_ColumnOp):
    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.default_sql, label=f"default on {self.column!r}")
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.set_column_default(eff, bare, self.column, self.default_sql)
        return (
            self._step(ddl, f"Set default on {bare}.{self.column}", retry=not ctx.is_new_table),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault(_ColumnOp):
    op_kind: ClassVar[str] = "drop_column_default"
    table: str
    column: str

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep_absent("default", eff, bare, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.drop_column_default(eff, bare, self.column)
        return (
            self._step(ddl, f"Drop default on {bare}.{self.column}", retry=not ctx.is_new_table),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull(_ColumnOp):
    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None

    def _effective_name(self) -> str:
        return self.constraint_name or auto_nn_ident(self._bare_table(), self.column)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self._effective_name(), self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("table", eff, bare), dep("col", eff, bare, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        cname = self._effective_name()
        if ctx.online and not ctx.is_new_table:
            return self._two_phase(
                eff,
                cname,
                RustCompiledDdl.add_not_null_not_valid(eff, bare, self.column, cname),
                f"Add NOT NULL NOT VALID on {bare}.{self.column}",
                f"Validate NOT NULL constraint {cname} on {bare}",
                lock=LockMode.ACCESS_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.set_not_null(eff, bare, self.column)
        return (self._step(ddl, f"Set NOT NULL on {bare}.{self.column}"),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull(_ColumnOp):
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.drop_not_null(eff, bare, self.column)
        return (
            self._step(
                ddl,
                f"Drop NOT NULL on {bare}.{self.column}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )
