from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import PartitionStrategy
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    DdlColSpec,
    ExcludeSnapshot,
    HazardLevel,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._op_base import (
    ColumnRef,
    CompileContext,
    OperationDependency,
    TableRef,
    _BaseOp,
    _TableOp,
    col_spec,
    dep,
    dep_absent,
    fk_spec,
    hazard,
    ident_len_hazards,
    index_ddl_spec,
    resolve_column_ref,
    split_table,
    uq_cols_key,
)
from pgdorm.model import DdlFkSpec, PartitionBy


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTableDdlSpec:
    schema: str
    name: str
    columns: Sequence[DdlColSpec]
    pk_columns: list[str]
    primary_key_name: str | None = None
    uniques: Sequence[UniqueSnapshot]
    temporals: Sequence[TemporalSnapshot]
    excludes: Sequence[ExcludeSnapshot] = ()
    fks: Sequence[DdlFkSpec]
    checks: Sequence[CheckSnapshot]
    partition_by: PartitionBy | None = None
    unlogged: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema(_BaseOp):
    op_kind: ClassVar[str] = "create_schema"
    schema: str
    if_not_exists: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("schema", self.schema, "")})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del schema, known_cols_by_table
        return frozenset({dep("cluster_roles", "", "")})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.create_schema(self.schema, if_not_exists=self.if_not_exists)
        return (self._step(ddl, f"Create schema {self.schema}", lock=LockMode.NONE),)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema(_BaseOp):
    op_kind: ClassVar[str] = "drop_schema"
    schema: str
    if_exists: bool = True
    cascade: bool = False

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "drop_schema",
                None,
                f"Dropping schema {self.schema!r} permanently deletes all objects in it.",
                "Pass allow_destructive=True after verifying no active readers.",
            ),
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_schema(
            self.schema, if_exists=self.if_exists, cascade=self.cascade
        )
        return (
            self._step(
                ddl, f"Drop schema {self.schema}", hazard=HazardLevel.DESTRUCTIVE, retry=True
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable(_BaseOp):
    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()

    @property
    def target_table(self) -> str | None:
        return f"{self.table.schema}.{self.table.name}" if self.table.schema else self.table.name

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.table.name, self.table.name)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        tbl = self.table
        eff = tbl.schema or schema
        out = {
            dep("table", eff, tbl.name),
            dep("schema_tables", eff, ""),
            dep("all_tables", "", ""),
            *(dep("col", eff, tbl.name, c.name) for c in tbl.columns),
            *(dep("unique", eff, tbl.name, uq_cols_key(u.columns)) for u in tbl.unique_constraints),
            *(
                dep("unique", eff, tbl.name, uq_cols_key((*tc.columns, tc.range_column)))
                for tc in tbl.temporal_constraints
            ),
        }
        if pk_cols := tuple(c.name for c in tbl.columns if c.primary_key):
            out.add(dep("unique", eff, tbl.name, uq_cols_key(pk_cols)))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tbl, defer_set = self.table, set(self.defer_fks)
        eff = tbl.schema or schema
        req = {
            dep("extensions", "", ""),
            dep("schema", eff, ""),
            dep_absent("table", eff, tbl.name),
        }
        for fk in tbl.foreign_keys:
            rs = fk.ref_schema or eff
            if fk.name in defer_set or (rs == eff and fk.ref_table == tbl.name):
                continue
            req.add(dep("table", rs, fk.ref_table))
            req.update(dep("col", rs, fk.ref_table, rc) for rc in fk.ref_columns)
            req.add(dep("unique", rs, fk.ref_table, uq_cols_key(fk.ref_columns)))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        tbl = self.table
        eff_schema, defer = tbl.schema or ctx.schema, frozenset(self.defer_fks)
        for chk in tbl.checks:
            validate_sql_fragment(chk.expr_sql, label=f"CHECK {chk.name!r}")
        for ex in tbl.excludes:
            validate_sql_fragment(ex.where_sql, label=f"EXCLUDE {ex.name!r}")
        part = (
            PartitionBy(
                strategy=PartitionStrategy(tbl.partition_by.strategy.lower()),
                columns=tbl.partition_by.columns,
            )
            if tbl.partition_by is not None
            else None
        )
        ddls = [
            RustCompiledDdl.create_table(
                CreateTableDdlSpec(
                    schema=eff_schema,
                    name=tbl.name,
                    columns=[col_spec(c) for c in tbl.columns],
                    pk_columns=list(tbl.pk_columns()),
                    primary_key_name=tbl.primary_key_name,
                    uniques=tbl.unique_constraints,
                    temporals=tbl.temporal_constraints,
                    excludes=tbl.excludes,
                    fks=[fk_spec(fk) for fk in tbl.foreign_keys if fk.name not in defer],
                    checks=tbl.checks,
                    partition_by=part,
                    unlogged=tbl.unlogged,
                )
            ),
            *(
                RustCompiledDdl.create_index(index_ddl_spec(eff_schema, tbl.name, i))
                for i in tbl.indexes
            ),
        ]
        return tuple(self._step(d, f"Create table {tbl.name}") for d in ddls)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable(_TableOp):
    op_kind: ClassVar[str] = "drop_table"
    table: TableRef
    schema: str | None = None
    cascade: bool = False

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        tname = self._table_str()
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "drop_table",
                tname,
                f"Dropping table {tname!r} permanently deletes all rows.",
                "Pass allow_destructive=True after verifying no active readers.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep_absent("table", eff, bare)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep_absent("incoming_fk", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        ddl = RustCompiledDdl.drop_table(eff, bare, cascade=self.cascade)
        return (self._step(ddl, f"Drop table {bare}", hazard=HazardLevel.DESTRUCTIVE, retry=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable(_BaseOp):
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
    schema: str | None = None

    @property
    def target_table(self) -> str | None:
        return f"{self.schema}.{self.old_name.rsplit('.', 1)[-1]}" if self.schema else self.old_name

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            *ident_len_hazards(self.new_name, self.old_name),
            hazard(
                HazardLevel.BREAKING,
                "rename_table",
                self.old_name,
                f"Renaming table {self.old_name!r} -> {self.new_name!r} breaks older "
                "application replicas still querying the old table name.",
                "Coordinate deploy or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, _ = split_table(self.old_name, schema, self.schema)
        _, new_bare = split_table(self.new_name, eff)
        return frozenset({dep("table", eff, new_bare)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, old_bare = split_table(self.old_name, schema, self.schema)
        return frozenset({dep("schema", eff, ""), dep("table", eff, old_bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, old_bare = split_table(self.old_name, ctx.schema, self.schema)
        _, new_bare = split_table(self.new_name, eff)
        return (
            self._step(
                RustCompiledDdl.rename_table(eff, old_bare, new_bare),
                f"Rename table {old_bare} -> {new_bare}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameConstraint(_TableOp):
    op_kind: ClassVar[str] = "rename_constraint"
    table: TableRef
    old_name: str
    new_name: str

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self._table_str())

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {
                dep_absent("constraint", eff, bare, self.old_name),
                dep("constraint", eff, bare, self.new_name),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        return (
            self._step(
                RustCompiledDdl.rename_constraint(eff, bare, self.old_name, self.new_name),
                f"Rename constraint {self.old_name} to {self.new_name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameIndex(_TableOp):
    op_kind: ClassVar[str] = "rename_index"
    table: TableRef
    old_name: str
    new_name: str

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self._table_str())

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset(
            {dep_absent("index", eff, bare, self.old_name), dep("index", eff, bare, self.new_name)}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self._table_str(), schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        return (
            self._step(
                RustCompiledDdl.rename_index(eff, self.old_name, self.new_name),
                f"Rename index {self.old_name} to {self.new_name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn(_TableOp):
    op_kind: ClassVar[str] = "rename_column"
    table: TableRef
    old_name: ColumnRef
    new_name: str
    schema: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, "old_name", resolve_column_ref(self.old_name, self._table_str()))

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        assert isinstance(self.old_name, str)
        tname, old_col = self._table_str(), self.old_name
        return (
            *ident_len_hazards(self.new_name, tname),
            hazard(
                HazardLevel.BREAKING,
                "rename_column",
                tname,
                f"Renaming {tname}.{old_col} -> {self.new_name} breaks older "
                "replicas still selecting the old column name.",
                "Coordinate deploy or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        assert isinstance(self.old_name, str)
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("col", eff, bare, self.new_name)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        assert isinstance(self.old_name, str)
        eff, bare = split_table(self._table_str(), schema, self.schema)
        return frozenset({dep("table", eff, bare), dep("col", eff, bare, self.old_name)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        assert isinstance(self.old_name, str)
        eff, bare = split_table(self._table_str(), ctx.schema, self.schema)
        return (
            self._step(
                RustCompiledDdl.rename_column(eff, bare, self.old_name, self.new_name),
                f"Rename column {bare}.{self.old_name} -> {self.new_name}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RepackTable(_TableOp):
    """Compact and reorganize a PostgreSQL table using `REPACK` (PG 19+)."""

    op_kind: ClassVar[str] = "repack_table"
    table: TableRef
    using_index: str | None = None
    concurrently: bool = True
    analyze: bool = False

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        ddl = RustCompiledDdl.repack_table(
            eff,
            bare,
            using_index=self.using_index,
            concurrently=self.concurrently,
            analyze=self.analyze,
        )
        return (
            self._step(
                ddl,
                f"Repack table {bare}",
                transactional=False,
                lock=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE
                    if self.concurrently
                    else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard=HazardLevel.SAFE if self.concurrently else HazardLevel.LOCK_SENSITIVE,
                retry=False,
            ),
        )
