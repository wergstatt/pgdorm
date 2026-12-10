from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import ClassVar, NoReturn

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    HazardLevel,
    IrreversibleMigrationError,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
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
    require_table,
    resolve_table_key,
    sequence_ddls_for_columns,
    split_table,
    with_table,
)
from pgdorm.migrate._plan._ops_index import CreateIndex
from pgdorm.migrate._plan._ops_misc import SetComment
from pgdorm.migrate._plan._serde import (
    lookup_before_table,
    opt_bool,
    opt_int,
    opt_mapping,
    opt_str,
    req_bool,
    req_int,
    req_mapping,
    req_str,
    require_before_column,
)
from pgdorm.model import JsonValue, auto_nn_ident


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumn(_TableOp):
    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddColumn:
        return cls(
            table=req_str(data, "table"),
            column=ColumnSnapshot.from_dict(req_mapping(data, "column")),
        )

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
                "Schedule a maintenance window, keep the existing key via "
                "`pk_strategy=PkStrategy.RENAME`, or pass allow_breaking=True.",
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
        seq_before, seq_after = sequence_ddls_for_columns(
            (self.column,), table_schema=eff, table_name=bare
        )
        ddl = RustCompiledDdl.add_column(eff, bare, col_spec(self.column))
        desc = f"Add column {bare}.{self.column.name}"
        return tuple(
            self._step(d, desc, hazard=level, retry=not ctx.is_new_table)
            for d in (*seq_before, ddl, *seq_after)
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropColumn]:
        del before
        return (DropColumn(table=self.table, column=self.column.name),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn(_ColumnOp):
    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropColumn:
        return cls(table=req_str(data, "table"), column=req_str(data, "column"))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        if self.column not in tbl.column_map():
            raise MigrationError(
                f"Cannot apply drop_column: {self.table}.{self.column} does not exist"
            )
        return with_table(
            snapshot,
            replace(
                tbl,
                columns=tuple(c for c in tbl.columns if c.name != self.column),
                indexes=tuple(i for i in tbl.indexes if self.column not in i.columns),
            ),
        )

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

    def reverse(self, before: SchemaSnapshot) -> tuple[AddColumn | CreateIndex | SetComment, ...]:
        tbl, col = require_before_column(before, self.table, self.column, self.op_kind)
        ops: list[AddColumn | CreateIndex | SetComment] = [AddColumn(table=self.table, column=col)]
        for idx in tbl.indexes:
            if self.column in idx.columns:
                ops.append(
                    CreateIndex(
                        table=self.table, index=idx, partitioned=tbl.partition_by is not None
                    )
                )
        if col.comment is not None:
            ops.append(
                SetComment(kind="column", table=self.table, column=col.name, comment=col.comment)
            )
        return tuple(ops)


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnType(_ColumnOp):
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AlterColumnType:
        return cls(
            table=req_str(data, "table"),
            column=req_str(data, "column"),
            old_type=opt_str(data, "old_type"),
            new_type=req_str(data, "new_type"),
            using_sql=opt_str(data, "using_sql"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        norm_ty = normalize_pg_type(self.new_type)
        return self._update_col(snapshot, lambda c: replace(c, pg_type=norm_ty))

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

    def reverse(self, before: SchemaSnapshot) -> tuple[AlterColumnType]:
        if self.using_sql is not None:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'alter_column_type' on {self.table}.{self.column}: "
                "custom USING expression cannot be inverted safely."
            )
        prev_type = self.old_type
        if prev_type is None:
            _, col = require_before_column(before, self.table, self.column, self.op_kind)
            prev_type = col.pg_type
        return (
            AlterColumnType(
                table=self.table,
                column=self.column,
                old_type=self.new_type,
                new_type=prev_type,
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

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AlterColumnExpression:
        return cls(
            table=req_str(data, "table"),
            column=req_str(data, "column"),
            old_expr=opt_str(data, "old_expr"),
            new_expr=req_str(data, "new_expr"),
            stored=req_bool(data, "stored", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        norm = normalize_sql_expr(self.new_expr) or self.new_expr
        return self._update_col(
            snapshot, lambda c: replace(c, generated_expr=norm, generated_stored=self.stored)
        )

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

    def reverse(self, before: SchemaSnapshot) -> tuple[AlterColumnExpression]:
        tbl = lookup_before_table(before, self.table)
        before_col = tbl.column_map().get(self.column) if tbl is not None else None
        prev_expr = (
            self.old_expr
            if self.old_expr is not None
            else (before_col.generated_expr if before_col is not None else None)
        )
        if prev_expr is None:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'alter_column_expression' on {self.table}.{self.column}: "
                "prior generated expression is missing."
            )
        prev_stored = before_col.generated_stored if before_col is not None else self.stored
        return (
            AlterColumnExpression(
                table=self.table,
                column=self.column,
                old_expr=self.new_expr,
                new_expr=prev_expr,
                stored=prev_stored,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IdentitySeqOptions:
    start_with: int | None = None
    increment_by: int | None = None
    min_value: int | None = None
    max_value: int | None = None
    cache: int | None = None
    cycle: bool | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> IdentitySeqOptions:
        return cls(
            start_with=opt_int(data, "start_with"),
            increment_by=opt_int(data, "increment_by"),
            min_value=opt_int(data, "min_value"),
            max_value=opt_int(data, "max_value"),
            cache=opt_int(data, "cache"),
            cycle=opt_bool(data, "cycle"),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumnIdentity(_ColumnOp):
    op_kind: ClassVar[str] = "add_column_identity"
    table: str
    column: str
    seq_options: IdentitySeqOptions | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> AddColumnIdentity:
        raw_opts = opt_mapping(data, "seq_options")
        return cls(
            table=req_str(data, "table"),
            column=req_str(data, "column"),
            seq_options=IdentitySeqOptions.from_dict(raw_opts) if raw_opts is not None else None,
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        def _set_identity(col: ColumnSnapshot) -> ColumnSnapshot:
            if col.default_sql is not None:
                raise MigrationError(
                    f"Cannot apply add_column_identity on {self.table}.{self.column}: "
                    "column still has a DEFAULT"
                )
            return replace(col, identity=True)

        return self._update_col(snapshot, _set_identity)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("identity", eff, bare, self.column)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep_absent("default", eff, bare, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.add_column_identity(eff, bare, self.column, self.seq_options)
        return (self._step(ddl, f"Add identity on {bare}.{self.column}", retry=True),)

    def reverse(self, before: SchemaSnapshot) -> tuple[DropColumnIdentity]:
        del before
        return (DropColumnIdentity(table=self.table, column=self.column),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnIdentity(_ColumnOp):
    op_kind: ClassVar[str] = "drop_column_identity"
    table: str
    column: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropColumnIdentity:
        return cls(table=req_str(data, "table"), column=req_str(data, "column"))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return self._update_col(snapshot, lambda c: replace(c, identity=False))

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.drop_column_identity(eff, bare, self.column)
        return (self._step(ddl, f"Drop identity on {bare}.{self.column}", retry=True),)

    def reverse(self, before: SchemaSnapshot) -> tuple[AddColumnIdentity, ...]:
        _, col = require_before_column(before, self.table, self.column, self.op_kind)
        if not col.identity:
            return ()
        return (AddColumnIdentity(table=self.table, column=self.column),)


@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault(_ColumnOp):
    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SetColumnDefault:
        return cls(
            table=req_str(data, "table"),
            column=req_str(data, "column"),
            default_sql=req_str(data, "default_sql"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        norm = normalize_sql_expr(self.default_sql)
        return self._update_col(snapshot, lambda c: replace(c, default_sql=norm))

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.default_sql, label=f"default on {self.column!r}")
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.set_column_default(eff, bare, self.column, self.default_sql)
        return (
            self._step(ddl, f"Set default on {bare}.{self.column}", retry=not ctx.is_new_table),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[DropColumnDefault | SetColumnDefault, ...]:
        _, col = require_before_column(before, self.table, self.column, self.op_kind)
        if col.default_sql is None:
            return (DropColumnDefault(table=self.table, column=self.column),)
        if col.default_sql == normalize_sql_expr(self.default_sql):
            return ()
        return (
            SetColumnDefault(table=self.table, column=self.column, default_sql=col.default_sql),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault(_ColumnOp):
    op_kind: ClassVar[str] = "drop_column_default"
    table: str
    column: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropColumnDefault:
        return cls(table=req_str(data, "table"), column=req_str(data, "column"))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return self._update_col(snapshot, lambda c: replace(c, default_sql=None))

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

    def reverse(self, before: SchemaSnapshot) -> tuple[SetColumnDefault, ...]:
        _, col = require_before_column(before, self.table, self.column, self.op_kind)
        if col.default_sql is None:
            return ()
        return (
            SetColumnDefault(table=self.table, column=self.column, default_sql=col.default_sql),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull(_ColumnOp):
    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SetNotNull:
        return cls(
            table=req_str(data, "table"),
            column=req_str(data, "column"),
            constraint_name=opt_str(data, "constraint_name"),
        )

    def _effective_name(self) -> str:
        return self.constraint_name or auto_nn_ident(self._bare_table(), self.column)

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        eff = self._effective_name()
        return self._update_col(
            snapshot,
            lambda c: replace(c, nullable=False, not_null_constraint=eff, not_null_validated=True),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self._effective_name(), self.table)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep("col", eff, bare, self.column),
                dep("backfill", eff, bare, self.column),
            }
        )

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

    def reverse(self, before: SchemaSnapshot) -> tuple[DropNotNull, ...]:
        tbl = lookup_before_table(before, self.table)
        before_col = tbl.column_map().get(self.column) if tbl is not None else None
        if before_col is not None and not before_col.nullable:
            return ()
        return (DropNotNull(table=self.table, column=self.column),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull(_ColumnOp):
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropNotNull:
        return cls(table=req_str(data, "table"), column=req_str(data, "column"))

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        return self._update_col(
            snapshot,
            lambda c: replace(c, nullable=True, not_null_constraint=None, not_null_validated=True),
        )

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

    def reverse(self, before: SchemaSnapshot) -> tuple[SetNotNull, ...]:
        _, col = require_before_column(before, self.table, self.column, self.op_kind)
        if col.nullable:
            return ()
        return (
            SetNotNull(
                table=self.table,
                column=self.column,
                constraint_name=col.not_null_constraint,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RestartIdentity(_ColumnOp):
    op_kind: ClassVar[str] = "restart_identity"
    table: str
    column: str
    start_with: int

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RestartIdentity:
        return cls(
            table=req_str(data, "table"),
            column=req_str(data, "column"),
            start_with=req_int(data, "start_with"),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("identity", eff, bare, self.column)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.restart_identity(eff, bare, self.column, self.start_with)
        return (
            self._step(
                ddl,
                f"Restart identity {bare}.{self.column} at {self.start_with}",
                retry=not ctx.is_new_table,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> NoReturn:
        del before
        raise IrreversibleMigrationError(
            f"Operation 'restart_identity' on {self.table}.{self.column} is irreversible "
            "because runtime sequence state is not captured in SchemaSnapshot."
        )
