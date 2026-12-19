from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import _require_enum
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    CreateIndexDdlSpec,
    DdlAction,
    ExcludeSnapshot,
    FkSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    ColumnRef,
    CompileContext,
    OperationDependency,
    TableRef,
    _TableOp,
    as_str,
    dep,
    dep_absent,
    expr_referenced_columns,
    fk_spec,
    hazard,
    ident_len_hazards,
    resolve_column_ref,
    resolve_table_key,
    split_table,
    uq_cols_key,
)
from pgdorm.migrate.enums import ConstraintKind


@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey(_TableOp):
    op_kind: ClassVar[str] = "add_foreign_key"
    table: TableRef
    fk: FkSnapshot
    schema: str | None = None

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.fk.name, self._table_str())

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema, self.schema)
        fk, rs = self.fk, self.fk.ref_schema or eff
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", eff, bare),
                dep("table", rs, fk.ref_table),
                dep_absent("constraint", eff, bare, fk.name),
                dep("unique", rs, fk.ref_table, uq_cols_key(fk.ref_columns)),
                dep_absent("pk", rs, fk.ref_table),
                *(dep("col", eff, bare, c) for c in fk.columns),
                *(dep("col", rs, fk.ref_table, rc) for rc in fk.ref_columns),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        if ctx.online and not ctx.is_new_table and self.fk.enforced:
            return self._two_phase(
                eff,
                self.fk.name,
                RustCompiledDdl.add_foreign_key(
                    eff, bare, fk_spec(self.fk), not_valid=True, enforced=True
                ),
                f"Add NOT VALID FK {self.fk.name} on {bare}",
                f"Validate FK {self.fk.name} on {bare}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_foreign_key(
            eff, bare, fk_spec(self.fk), not_valid=False, enforced=self.fk.enforced
        )
        return (
            self._step(ddl, f"Add FK {self.fk.name} on {bare}", lock=LockMode.SHARE_ROW_EXCLUSIVE),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck(_TableOp):
    op_kind: ClassVar[str] = "add_check"
    table: TableRef
    check: CheckSnapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.check.name, self._table_str())

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        eff, bare = split_table(tname, schema)
        known = known_cols_by_table.get(tname) or known_cols_by_table.get(bare, set())
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, self.check.name),
                *(
                    dep("col", eff, bare, c)
                    for c in expr_referenced_columns(self.check.expr_sql, known)
                ),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        validate_sql_fragment(self.check.expr_sql, label=f"CHECK {self.check.name!r}")
        eff, bare = split_table(self._table_str(), ctx.schema)
        if ctx.online and not ctx.is_new_table and self.check.enforced:
            return self._two_phase(
                eff,
                self.check.name,
                RustCompiledDdl.add_check(
                    eff, bare, self.check.name, self.check.expr_sql, not_valid=True, enforced=True
                ),
                f"Add NOT VALID CHECK {self.check.name} on {bare}",
                f"Validate CHECK {self.check.name} on {bare}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_check(
            eff,
            bare,
            self.check.name,
            self.check.expr_sql,
            not_valid=False,
            enforced=self.check.enforced,
        )
        return (
            self._step(
                ddl, f"Add CHECK {self.check.name} on {bare}", lock=LockMode.SHARE_ROW_EXCLUSIVE
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique(_TableOp):
    op_kind: ClassVar[str] = "add_unique"
    table: TableRef
    unique: UniqueSnapshot
    transactional_only: bool = False
    using_index: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.using_index is not None and not self.using_index.strip():
            raise ValueError("AddUnique(using_index=...) must be a non-empty index name.")

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.unique.name, self._table_str())

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("unique", eff, bare, uq_cols_key(self.unique.columns))})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, self.unique.name),
                *(dep("col", eff, bare, c) for c in self.unique.columns),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        uq = self.unique
        if self.using_index is not None:
            return (
                self._step(
                    RustCompiledDdl.add_unique_using_index(eff, bare, uq.name, self.using_index),
                    f"Attach UNIQUE constraint {uq.name} via index {self.using_index}",
                    separate_tx=True,
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                ),
            )
        if ctx.online and not ctx.is_new_table and not self.transactional_only:
            idx_ddl = RustCompiledDdl.create_index(
                CreateIndexDdlSpec(
                    schema=eff,
                    table=bare,
                    name=uq.name,
                    columns=list(uq.columns),
                    unique=True,
                    nulls_not_distinct=uq.nulls_not_distinct,
                    concurrently=True,
                )
            )
            return (
                replace(
                    self._step(
                        idx_ddl,
                        f"Build unique index CONCURRENTLY {uq.name}",
                        op_kind="create_index",
                        transactional=False,
                        lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    ),
                    action=DdlAction(ddl=idx_ddl, concurrent_index=(eff, uq.name)),
                ),
                self._step(
                    RustCompiledDdl.add_unique_using_index(eff, bare, uq.name, uq.name),
                    f"Attach UNIQUE constraint {uq.name} via index",
                    separate_tx=True,
                    hazard=HazardLevel.LOCK_SENSITIVE,
                    retry=True,
                ),
            )
        ddl = RustCompiledDdl.add_unique(
            eff, bare, uq.name, list(uq.columns), nulls_not_distinct=uq.nulls_not_distinct
        )
        return (self._step(ddl, f"Add UNIQUE constraint {uq.name}"),)


@dataclass(frozen=True, kw_only=True, slots=True)
class AddPrimaryKey(_TableOp):
    op_kind: ClassVar[str] = "add_primary_key"
    table: TableRef
    name: str
    columns: tuple[ColumnRef, ...]

    def __post_init__(self) -> None:
        super().__post_init__()
        tname = self._table_str()
        object.__setattr__(
            self, "columns", tuple(resolve_column_ref(c, tname) for c in self.columns)
        )

    def _col_strs(self) -> tuple[str, ...]:
        return tuple(as_str(c) for c in self.columns)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.name, self._table_str())

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {dep("unique", eff, bare, uq_cols_key(self._col_strs())), dep("pk", eff, bare)}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("pk", eff, bare),
                dep_absent("constraint", eff, bare, self.name),
                *(dep("col", eff, bare, c) for c in self._col_strs()),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.add_primary_key(eff, bare, self.name, list(self._col_strs()))
        return (
            self._step(
                ddl,
                f"Add PRIMARY KEY {self.name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=not ctx.is_new_table,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AddTemporalConstraint(_TableOp):
    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: TableRef
    temporal: TemporalSnapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.temporal.name, self._table_str())

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        tc = self.temporal
        return frozenset({dep("unique", eff, bare, uq_cols_key((*tc.columns, tc.range_column)))})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        tc = self.temporal
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, tc.name),
                *(dep("col", eff, bare, c) for c in (*tc.columns, tc.range_column)),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        tc = self.temporal
        ddl = RustCompiledDdl.add_temporal_constraint(
            eff, bare, tc.name, list(tc.columns), tc.range_column, tc.is_primary_key
        )
        return (self._step(ddl, f"Add temporal constraint {tc.name} on {bare}", retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class AddExclude(_TableOp):
    op_kind: ClassVar[str] = "add_exclude"
    table: TableRef
    exclude: ExcludeSnapshot

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.exclude.name, self._table_str())

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        eff, bare = split_table(tname, schema)
        ex = self.exclude
        req: set[OperationDependency] = {
            dep("extensions", "", ""),
            dep("table", eff, bare),
            dep_absent("constraint", eff, bare, ex.name),
            *(dep("col", eff, bare, col) for col, _ in ex.elements),
        }
        if ex.where_sql is not None:
            known = known_cols_by_table.get(tname) or known_cols_by_table.get(bare, set())
            req.update(
                dep("col", eff, bare, c) for c in expr_referenced_columns(ex.where_sql, known)
            )
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ex = self.exclude
        validate_sql_fragment(ex.where_sql, label=f"EXCLUDE {ex.name!r}")
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.add_exclude(
            eff, bare, ex.name, ex.using, list(ex.elements), where_sql=ex.where_sql
        )
        return (self._step(ddl, f"Add EXCLUDE constraint {ex.name} on {bare}", retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint(_TableOp):
    op_kind: ClassVar[str] = "drop_constraint"
    table: TableRef
    name: str
    constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN
    schema: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        _require_enum(self.constraint_kind, ConstraintKind, param="constraint_kind")

    def _is_pk_name(self, pk_name: str | None) -> bool:
        if self.constraint_kind is not ConstraintKind.UNKNOWN:
            return self.constraint_kind is ConstraintKind.PK
        return pk_name == self.name or self.name.endswith("_pkey")

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "drop_constraint",
                tname,
                f"Dropping {self.constraint_kind.upper()} constraint {self.name!r} on "
                f"{tname!r} removes database-enforced integrity.",
                "Verify no consumers rely on this constraint or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        eff, bare = split_table(tname, schema, self.schema)
        out = {dep_absent("constraint", eff, bare, self.name)}
        if current is None:
            return frozenset(out)
        tbl = current.tables.get(resolve_table_key(current, tname, self.schema))
        if tbl is None:
            return frozenset(out)
        for fk in tbl.foreign_keys:
            if fk.name == self.name:
                out.add(dep_absent("incoming_fk", fk.ref_schema or eff, fk.ref_table))
                out.update(dep_absent("col_dep", eff, bare, c) for c in fk.columns)
        for uq in tbl.unique_constraints:
            if uq.name == self.name:
                out.update(dep_absent("col_dep", eff, bare, c) for c in uq.columns)
        for ex in tbl.excludes:
            if ex.name == self.name:
                out.update(dep_absent("col_dep", eff, bare, col) for col, _ in ex.elements)
        if self._is_pk_name(tbl.primary_key_name):
            out.add(dep_absent("pk", eff, bare))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        if self._is_pk_name(None):
            eff, bare = split_table(self._table_str(), schema, self.schema)
            return frozenset({dep_absent("incoming_fk", eff, bare)})
        return frozenset()

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        ddl = RustCompiledDdl.drop_constraint(eff, bare, self.name)
        return (
            self._step(
                ddl,
                f"Drop constraint {self.name} on {bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint(_TableOp):
    op_kind: ClassVar[str] = "validate_constraint"
    table: TableRef
    name: str

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.validate_constraint(eff, bare, self.name)
        return (
            self._step(
                ddl,
                f"Validate constraint {self.name} on {bare}",
                separate_tx=True,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AlterConstraintEnforced(_TableOp):
    op_kind: ClassVar[str] = "alter_constraint_enforced"
    table: TableRef
    name: str
    enforced: bool

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        if self.enforced:
            return ()
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.BREAKING,
                "disable_constraint_enforcement",
                tname,
                f"Altering constraint {self.name!r} on {tname!r} to NOT ENFORCED "
                "disables database-enforced integrity.",
                "Pass allow_breaking=True if unenforced metadata-only constraints are intended.",
            ),
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.alter_constraint_enforced(eff, bare, self.name, self.enforced)
        mode = "ENFORCED" if self.enforced else "NOT ENFORCED"
        return (
            self._step(
                ddl,
                f"Alter constraint {self.name} on {bare} to {mode}",
                hazard=HazardLevel.LOCK_SENSITIVE if self.enforced else HazardLevel.BREAKING,
                retry=True,
            ),
        )
