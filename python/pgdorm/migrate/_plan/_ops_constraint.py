from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import UniqueNulls
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    CreateIndexDdlSpec,
    DdlAction,
    FkSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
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
    ident_len_hazards,
    resolve_column_ref,
    resolve_table_ref,
    split_table,
    uq_cols_key,
)
from pgdorm.model import Check, Unique, auto_ck_ident, auto_uq_ident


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


def _coerce_check_snapshot(
    raw: CheckSnapshot | Check, *, bare_table: str, name: str | None
) -> CheckSnapshot:
    if isinstance(raw, CheckSnapshot):
        return replace(raw, name=name) if name is not None else raw
    if isinstance(raw, Check):
        expr = normalize_sql_expr(raw.expr_sql) or raw.expr_sql
        return CheckSnapshot(
            name=name or auto_ck_ident(bare_table, raw.expr_sql),
            expr_sql=expr,
            validated=raw.enforced,
            enforced=raw.enforced,
        )
    raise TypeError(
        f"AddCheck(check=...) expected CheckSnapshot or pg.Check, got {type(raw).__name__}."
    )


def _coerce_unique_snapshot(
    raw: UniqueSnapshot | Unique, *, table: str, bare_table: str, name: str | None
) -> UniqueSnapshot:
    if isinstance(raw, UniqueSnapshot):
        return replace(raw, name=name) if name is not None else raw
    if isinstance(raw, Unique):
        cols = tuple(resolve_column_ref(c, table) for c in raw.col_refs)
        return UniqueSnapshot(
            name=name or auto_uq_ident(bare_table, cols),
            columns=cols,
            nulls_not_distinct=raw.nulls is UniqueNulls.NOT_DISTINCT,
        )
    raise TypeError(
        f"AddUnique(unique=...) expected UniqueSnapshot or pg.Unique, got {type(raw).__name__}."
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddCheck(_TableOp):
    op_kind: ClassVar[str] = "add_check"
    table: TableRef
    check: CheckSnapshot

    def __init__(
        self, *, table: TableRef, check: CheckSnapshot | Check, name: str | None = None
    ) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(
            self,
            "check",
            _coerce_check_snapshot(check, bare_table=self._bare_table(), name=name),
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.check.name, self._table_str())

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        chk = self.check
        eff, bare = split_table(tname, schema)
        known = known_cols_by_table.get(tname) or known_cols_by_table.get(bare, set())
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, chk.name),
                *(dep("col", eff, bare, c) for c in expr_referenced_columns(chk.expr_sql, known)),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        chk = self.check
        validate_sql_fragment(chk.expr_sql, label=f"CHECK {chk.name!r}")
        eff, bare = split_table(self._table_str(), ctx.schema)
        if ctx.online and not ctx.is_new_table and chk.enforced:
            return self._two_phase(
                eff,
                chk.name,
                RustCompiledDdl.add_check(
                    eff, bare, chk.name, chk.expr_sql, not_valid=True, enforced=True
                ),
                f"Add NOT VALID CHECK {chk.name} on {bare}",
                f"Validate CHECK {chk.name} on {bare}",
                lock=LockMode.SHARE_ROW_EXCLUSIVE,
            )
        ddl = RustCompiledDdl.add_check(
            eff,
            bare,
            chk.name,
            chk.expr_sql,
            not_valid=False,
            enforced=chk.enforced,
        )
        return (
            self._step(ddl, f"Add CHECK {chk.name} on {bare}", lock=LockMode.SHARE_ROW_EXCLUSIVE),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddUnique(_TableOp):
    op_kind: ClassVar[str] = "add_unique"
    table: TableRef
    unique: UniqueSnapshot
    transactional_only: bool = False
    using_index: str | None = None

    def __init__(
        self,
        *,
        table: TableRef,
        unique: UniqueSnapshot | Unique,
        transactional_only: bool = False,
        using_index: str | None = None,
        name: str | None = None,
    ) -> None:
        if using_index is not None and not using_index.strip():
            raise ValueError("AddUnique(using_index=...) must be a non-empty index name.")
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(
            self,
            "unique",
            _coerce_unique_snapshot(
                unique, table=self._table_str(), bare_table=self._bare_table(), name=name
            ),
        )
        object.__setattr__(self, "transactional_only", transactional_only)
        object.__setattr__(self, "using_index", using_index)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        out = list(ident_len_hazards(self.unique.name, self._table_str()))
        if self.transactional_only and not is_new_table:
            out.append(
                MigrationHazard(
                    level=HazardLevel.LOCK_SENSITIVE,
                    code="partitioned_unique_lock",
                    table=self._table_str(),
                    message=(
                        f"Adding UNIQUE constraint {self.unique.name!r} to an existing "
                        "partitioned table cannot use ADD CONSTRAINT ... USING INDEX and "
                        "locks partitions during index build."
                    ),
                    suggestion=(
                        "Pre-build per-partition unique indexes or schedule during low traffic."
                    ),
                )
            )
        return tuple(out)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("unique", eff, bare, uq_cols_key(self.unique.columns))})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        uq = self.unique
        return frozenset(
            {
                dep("table", eff, bare),
                dep_absent("constraint", eff, bare, uq.name),
                *(dep("col", eff, bare, c) for c in uq.columns),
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
        step_hazard = (
            HazardLevel.LOCK_SENSITIVE
            if (self.transactional_only and not ctx.is_new_table)
            else HazardLevel.SAFE
        )
        return (self._step(ddl, f"Add UNIQUE constraint {uq.name}", hazard=step_hazard),)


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
