from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import IndexMethod, IndexOrder, PartitionStrategy
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    DdlColSpec,
    FkSnapshot,
    HazardLevel,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._expr_rewrite import rewrite_table_column_refs
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    CreateIndexDdlSpec,
    OperationDependency,
    _BaseOp,
    _TableOp,
    col_spec,
    dep,
    dep_absent,
    fk_spec,
    ident_len_hazards,
    index_function_ddls,
    rename_in_tuple,
    require_table,
    sequence_ddls_for_columns,
    uq_cols_key,
    with_table,
)
from pgdorm.migrate.enums import DependencyState
from pgdorm.model import DdlFkSpec, PartitionBy


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTableDdlSpec:
    schema: str
    name: str
    columns: Sequence[DdlColSpec]
    pk_columns: list[str]
    uniques: Sequence[UniqueSnapshot]
    temporals: Sequence[TemporalSnapshot]
    fks: Sequence[DdlFkSpec]
    checks: Sequence[CheckSnapshot]
    partition_by: PartitionBy | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema(_BaseOp):
    op_kind: ClassVar[str] = "create_schema"
    schema: str
    if_not_exists: bool = True

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("schema", self.schema, "")})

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
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_schema",
                table=None,
                message=f"Dropping schema {self.schema!r} permanently deletes all objects in it.",
                suggestion="Pass allow_destructive=True after verifying no active readers.",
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
        return self.table.name

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = self.table
        if tbl.name in snapshot.tables:
            raise MigrationError(f"Cannot apply create_table: {tbl.name!r} already exists")
        defer_set = set(self.defer_fks)
        created = (
            replace(
                tbl, foreign_keys=tuple(fk for fk in tbl.foreign_keys if fk.name not in defer_set)
            )
            if defer_set
            else tbl
        )
        return with_table(snapshot, created)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.table.name, self.table.name)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        tbl = self.table
        eff = tbl.schema or schema
        out: set[OperationDependency] = {dep("table", eff, tbl.name)}
        out.update(dep("col", eff, tbl.name, c.name) for c in tbl.columns)
        pk_cols = tuple(c.name for c in tbl.columns if c.primary_key)
        if pk_cols:
            out.add(dep("unique", eff, tbl.name, uq_cols_key(pk_cols)))
        out.update(
            dep("unique", eff, tbl.name, uq_cols_key(u.columns)) for u in tbl.unique_constraints
        )
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tbl, defer_set = self.table, set(self.defer_fks)
        eff = tbl.schema or schema
        req: set[OperationDependency] = {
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
        part = (
            PartitionBy(
                strategy=PartitionStrategy(tbl.partition_by.strategy.lower()),
                columns=tbl.partition_by.columns,
            )
            if tbl.partition_by is not None
            else None
        )
        seq_before, seq_after = sequence_ddls_for_columns(
            tbl.columns, table_schema=eff_schema, table_name=tbl.name
        )
        fn_ddls = index_function_ddls(tbl)
        ddls = [
            *fn_ddls,
            *seq_before,
            RustCompiledDdl.create_table(
                CreateTableDdlSpec(
                    schema=eff_schema,
                    name=tbl.name,
                    columns=[col_spec(c) for c in tbl.columns],
                    pk_columns=list(tbl.pk_columns()),
                    uniques=tbl.unique_constraints,
                    temporals=tbl.temporal_constraints,
                    fks=[fk_spec(fk) for fk in tbl.foreign_keys if fk.name not in defer],
                    checks=tbl.checks,
                    partition_by=part,
                )
            ),
            *seq_after,
            *(
                RustCompiledDdl.create_index(
                    CreateIndexDdlSpec(
                        schema=eff_schema,
                        table=tbl.name,
                        name=i.name,
                        columns=list(i.columns),
                        unique=i.unique,
                        nulls_not_distinct=i.nulls_not_distinct,
                        concurrently=False,
                        where_sql=i.where_sql,
                        column_orders=[IndexOrder(o) for o in i.column_orders] or None,
                        using=IndexMethod(i.using.lower()),
                        opclass=i.opclass,
                        exprs=list(i.exprs),
                    )
                )
                for i in tbl.indexes
            ),
        ]
        return tuple(self._step(d, f"Create table {tbl.name}") for d in ddls)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable(_TableOp):
    op_kind: ClassVar[str] = "drop_table"
    table: str
    schema: str | None = None
    cascade: bool = False

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        require_table(snapshot, self.table, self.op_kind)
        return replace(
            snapshot, tables={k: v for k, v in snapshot.tables.items() if k != self.table}
        )

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.DESTRUCTIVE,
                code="drop_table",
                table=self.table,
                message=f"Dropping table {self.table!r} permanently deletes all rows.",
                suggestion="Pass allow_destructive=True after verifying no active readers.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep_absent("table", schema, self.table)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        return frozenset({dep_absent("incoming_fk", schema, self.table)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.drop_table(
            self.schema or ctx.schema, self.table, cascade=self.cascade
        )
        return (
            self._step(ddl, f"Drop table {self.table}", hazard=HazardLevel.DESTRUCTIVE, retry=True),
        )


def _rewrite_renamed_table_snapshot(
    tbl: TableSnapshot, old_name: str, new_name: str, new_fks: tuple[FkSnapshot, ...]
) -> TableSnapshot:
    t_rename = (old_name, new_name)
    rewritten_cols = tuple(
        replace(
            c,
            generated_expr=rewrite_table_column_refs(c.generated_expr, {}, table_rename=t_rename),
        )
        if c.generated_expr is not None
        else c
        for c in tbl.columns
    )
    rewritten_chks = tuple(
        replace(ck, expr_sql=rewrite_table_column_refs(ck.expr_sql, {}, table_rename=t_rename))
        for ck in tbl.checks
    )
    rewritten_idxs = tuple(
        replace(i, where_sql=rewrite_table_column_refs(i.where_sql, {}, table_rename=t_rename))
        if i.where_sql is not None
        else i
        for i in tbl.indexes
    )
    return replace(
        tbl,
        name=new_name,
        columns=rewritten_cols,
        checks=rewritten_chks,
        indexes=rewritten_idxs,
        foreign_keys=new_fks,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable(_BaseOp):
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
    schema: str | None = None

    @property
    def target_table(self) -> str | None:
        return self.old_name

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        eff_schema = self.schema or snapshot.schema
        old_key = (
            f"{eff_schema}.{self.old_name}"
            if self.old_name not in snapshot.tables
            and f"{eff_schema}.{self.old_name}" in snapshot.tables
            else self.old_name
        )
        new_key = f"{eff_schema}.{self.new_name}" if "." in old_key else self.new_name
        tbl = require_table(snapshot, self.old_name, self.op_kind, schema=self.schema)
        if new_key in snapshot.tables:
            raise MigrationError(
                f"Cannot apply rename_table: target {self.new_name!r} already exists"
            )
        tables: dict[str, TableSnapshot] = {}
        for tname, cur in snapshot.tables.items():
            cur_schema = cur.schema or snapshot.schema
            new_fks = tuple(
                replace(fk, ref_table=self.new_name)
                if (fk.ref_schema or cur_schema) == eff_schema and fk.ref_table == self.old_name
                else fk
                for fk in cur.foreign_keys
            )
            if tname == old_key:
                tables[new_key] = _rewrite_renamed_table_snapshot(
                    tbl, self.old_name, self.new_name, new_fks
                )
            else:
                tables[tname] = replace(cur, foreign_keys=new_fks)
        return replace(snapshot, tables=tables)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            *ident_len_hazards(self.new_name, self.old_name),
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="rename_table",
                table=self.old_name,
                message=(
                    f"Renaming table {self.old_name!r} -> {self.new_name!r} breaks older "
                    "application replicas still querying the old table name."
                ),
                suggestion="Coordinate deploy or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff = self.schema or schema
        return frozenset(
            {dep_absent("table", eff, self.old_name), dep("table", eff, self.new_name)}
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_table(self.schema or ctx.schema, self.old_name, self.new_name)
        desc = f"Rename table {self.old_name} -> {self.new_name}"
        return (self._step(ddl, desc, hazard=HazardLevel.BREAKING, retry=True),)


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
        eff_schema = self.schema or snapshot.schema
        target_key = (
            f"{eff_schema}.{self.table}"
            if self.table not in snapshot.tables and f"{eff_schema}.{self.table}" in snapshot.tables
            else self.table
        )
        tbl = require_table(snapshot, self.table, self.op_kind, schema=self.schema)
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
            base = renamed if tname == target_key else cur
            cur_schema = cur.schema or snapshot.schema
            updated_fks = tuple(
                replace(
                    fk,
                    columns=(
                        rename_in_tuple(fk.columns, self.old_name, self.new_name)
                        if tname == target_key
                        else fk.columns
                    ),
                    ref_columns=(
                        rename_in_tuple(fk.ref_columns, self.old_name, self.new_name)
                        if (fk.ref_schema or cur_schema) == eff_schema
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
