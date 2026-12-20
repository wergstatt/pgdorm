from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import IndexMethod, _require_enum
from pgdorm.migrate._catalog import (
    ExcludeSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TemporalSnapshot,
    normalize_sql_expr,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    TableRef,
    _TableOp,
    dep,
    dep_absent,
    expr_referenced_columns,
    hazard,
    ident_len_hazards,
    resolve_column_ref,
    resolve_table_key,
    resolve_table_ref,
    split_table,
    uq_cols_key,
)
from pgdorm.migrate.enums import ConstraintKind
from pgdorm.model import Exclude, IndexAccessMethod, auto_ex_ident


def _coerce_exclude_snapshot(
    raw: ExcludeSnapshot | Exclude, *, table: str, bare_table: str, name: str | None
) -> ExcludeSnapshot:
    if isinstance(raw, ExcludeSnapshot):
        return replace(raw, name=name) if name is not None else raw
    if isinstance(raw, Exclude):
        elems = tuple((resolve_column_ref(c, table), op) for c, op in raw.elements)
        using_val: IndexMethod | str = (
            raw.using.name if isinstance(raw.using, IndexAccessMethod) else raw.using
        )
        where_sql = normalize_sql_expr(raw.where_sql)
        return ExcludeSnapshot(
            name=name or auto_ex_ident(bare_table, str(using_val), elems, where_sql=where_sql),
            using=using_val,
            elements=elems,
            where_sql=where_sql,
        )
    raise TypeError(
        f"AddExclude(exclude=...) expected ExcludeSnapshot or pg.Exclude, got {type(raw).__name__}."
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


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddExclude(_TableOp):
    op_kind: ClassVar[str] = "add_exclude"
    table: TableRef
    exclude: ExcludeSnapshot

    def __init__(
        self, *, table: TableRef, exclude: ExcludeSnapshot | Exclude, name: str | None = None
    ) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(
            self,
            "exclude",
            _coerce_exclude_snapshot(
                exclude, table=self._table_str(), bare_table=self._bare_table(), name=name
            ),
        )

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
