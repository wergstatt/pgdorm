from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import PartitionStrategy
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    DdlColSpec,
    FkSnapshot,
    HazardLevel,
    IrreversibleMigrationError,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    validate_sql_fragment,
)
from pgdorm.migrate._plan._expr_rewrite import rewrite_table_column_refs
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    _BaseOp,
    _TableOp,
    col_spec,
    dep,
    dep_absent,
    fk_spec,
    hazard,
    ident_len_hazards,
    index_ddl_spec,
    index_function_ddls,
    rename_in_tuple,
    require_table,
    resolve_table_key,
    sequence_ddls_for_columns,
    split_table,
    uq_cols_key,
    with_table,
)
from pgdorm.migrate._plan._ops_misc import (
    EnableRls,
    SetComment,
    SetTablePersistence,
    SyncTypeTable,
)
from pgdorm.migrate._plan._serde import (
    opt_str,
    req_bool,
    req_mapping,
    req_str,
    req_str_tuple,
    require_before_table,
)
from pgdorm.migrate.enums import DependencyState
from pgdorm.model import DdlFkSpec, JsonValue, PartitionBy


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

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateSchema:
        return cls(
            schema=req_str(data, "schema"),
            if_not_exists=req_bool(data, "if_not_exists", default=True),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        if self.schema == snapshot.schema or self.schema in snapshot.schemas:
            return snapshot
        return replace(snapshot, schemas=tuple(sorted({*snapshot.schemas, self.schema})))

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        return frozenset({dep("schema", self.schema, "")})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.create_schema(self.schema, if_not_exists=self.if_not_exists)
        return (self._step(ddl, f"Create schema {self.schema}", lock=LockMode.NONE),)

    def reverse(self, before: SchemaSnapshot) -> tuple[DropSchema, ...]:
        if (
            self.schema in ("public", before.schema)
            or self.schema in before.schemas
            or any((t.schema or before.schema) == self.schema for t in before.tables.values())
        ):
            return ()
        return (DropSchema(schema=self.schema, if_exists=True, cascade=False),)


def _schema_has_objects(before: SchemaSnapshot, schema: str) -> bool:
    return (
        any((t.schema or before.schema) == schema for t in before.tables.values())
        or any(v.schema == schema for v in before.views)
        or any(f.schema == schema for f in before.functions)
        or any(tr.schema == schema for tr in before.triggers)
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema(_BaseOp):
    op_kind: ClassVar[str] = "drop_schema"
    schema: str
    if_exists: bool = True
    cascade: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropSchema:
        return cls(
            schema=req_str(data, "schema"),
            if_exists=req_bool(data, "if_exists", default=True),
            cascade=req_bool(data, "cascade", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        kept_schemas = tuple(s for s in snapshot.schemas if s != self.schema)
        kept_tables = {
            k: t for k, t in snapshot.tables.items() if (t.schema or snapshot.schema) != self.schema
        }
        return replace(snapshot, schemas=kept_schemas, tables=kept_tables)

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

    def reverse(self, before: SchemaSnapshot) -> tuple[CreateSchema]:
        if self.cascade and _schema_has_objects(before, self.schema):
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_schema' CASCADE on {self.schema!r}: "
                "schema contained objects whose cascaded dependents cannot be restored safely."
            )
        return (CreateSchema(schema=self.schema, if_not_exists=True),)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable(_BaseOp):
    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CreateTable:
        return cls(
            table=TableSnapshot.from_dict(req_mapping(data, "table")),
            defer_fks=req_str_tuple(data, "defer_fks", default=()),
        )

    @property
    def target_table(self) -> str | None:
        return self.table.name

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = self.table
        if resolve_table_key(snapshot, tbl.name, tbl.schema) in snapshot.tables:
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
        out = {
            dep("table", eff, tbl.name),
            *(dep("col", eff, tbl.name, c.name) for c in tbl.columns),
            *(dep("unique", eff, tbl.name, uq_cols_key(u.columns)) for u in tbl.unique_constraints),
        }
        if pk_cols := tuple(c.name for c in tbl.columns if c.primary_key):
            out.add(dep("unique", eff, tbl.name, uq_cols_key(pk_cols)))
        return frozenset(out)

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tbl, defer_set = self.table, set(self.defer_fks)
        eff = tbl.schema or schema
        req = {dep("schema", eff, ""), dep_absent("table", eff, tbl.name)}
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
        ddls = [
            *index_function_ddls(tbl),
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
                RustCompiledDdl.create_index(index_ddl_spec(eff_schema, tbl.name, i))
                for i in tbl.indexes
            ),
        ]
        return tuple(self._step(d, f"Create table {tbl.name}") for d in ddls)

    def reverse(self, before: SchemaSnapshot) -> tuple[DropTable]:
        del before
        return (DropTable(table=self.table.name, schema=self.table.schema, cascade=False),)


def _has_cascade_dependents(before: SchemaSnapshot, tbl: TableSnapshot) -> bool:
    eff_schema = tbl.schema or before.schema
    for other in before.tables.values():
        if other.name == tbl.name and (other.schema or before.schema) == eff_schema:
            continue
        other_schema = other.schema or before.schema
        if any(
            (fk.ref_schema or other_schema) == eff_schema and fk.ref_table == tbl.name
            for fk in other.foreign_keys
        ):
            return True
    return any(dep.table_name == tbl.name for dep in before.view_dependencies)


def _restore_table_extras(
    table: str, tbl: TableSnapshot
) -> list[SetTablePersistence | SetComment | SyncTypeTable | EnableRls]:
    extras: list[SetTablePersistence | SetComment | SyncTypeTable | EnableRls] = []
    if tbl.unlogged:
        extras.append(SetTablePersistence(table=table, unlogged=True))
    if tbl.comment is not None:
        extras.append(SetComment(kind="table", table=table, comment=tbl.comment))
    for col in tbl.columns:
        if col.comment is not None:
            extras.append(
                SetComment(kind="column", table=table, column=col.name, comment=col.comment)
            )
    if (
        tbl.type_seeds
        and len(pk_cols := tbl.pk_columns()) == 1
        and (pk_col := tbl.column_map().get(pk_cols[0])) is not None
    ):
        extras.append(
            SyncTypeTable(
                table=tbl.name,
                schema=tbl.schema,
                pk_column=pk_col.name,
                pk_pg_type=pk_col.pg_type,
                seeds=tbl.type_seeds,
                prune=False,
            )
        )
    if tbl.rls_enabled:
        extras.append(EnableRls(table=table, force=tbl.rls_forced))
    return extras


@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable(_TableOp):
    op_kind: ClassVar[str] = "drop_table"
    table: str
    schema: str | None = None
    cascade: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> DropTable:
        return cls(
            table=req_str(data, "table"),
            schema=opt_str(data, "schema"),
            cascade=req_bool(data, "cascade", default=False),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        require_table(snapshot, self.table, self.op_kind, schema=self.schema)
        key = resolve_table_key(snapshot, self.table, self.schema)
        return replace(snapshot, tables={k: v for k, v in snapshot.tables.items() if k != key})

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return (
            hazard(
                HazardLevel.DESTRUCTIVE,
                "drop_table",
                self.table,
                f"Dropping table {self.table!r} permanently deletes all rows.",
                "Pass allow_destructive=True after verifying no active readers.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset({dep_absent("table", eff, bare)})

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset({dep_absent("incoming_fk", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        ddl = RustCompiledDdl.drop_table(eff, bare, cascade=self.cascade)
        return (self._step(ddl, f"Drop table {bare}", hazard=HazardLevel.DESTRUCTIVE, retry=True),)

    def reverse(
        self, before: SchemaSnapshot
    ) -> tuple[CreateTable | SetTablePersistence | SetComment | SyncTypeTable | EnableRls, ...]:
        tbl = require_before_table(before, self.table, self.op_kind, schema=self.schema)
        if tbl.policies:
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_table' on {self.table!r}: RLS policy expressions "
                f"{list(tbl.policies)!r} are not stored in TableSnapshot."
            )
        if self.cascade and _has_cascade_dependents(before, tbl):
            raise IrreversibleMigrationError(
                f"Cannot reverse 'drop_table' CASCADE on {self.table!r}: "
                "incoming foreign keys or views were cascaded."
            )
        target_ref = (
            f"{tbl.schema}.{tbl.name}" if tbl.schema and "." not in self.table else self.table
        )
        return (CreateTable(table=tbl), *_restore_table_extras(target_ref, tbl))


def _rewrite_renamed_table_snapshot(
    tbl: TableSnapshot, old_name: str, new_name: str, new_fks: tuple[FkSnapshot, ...]
) -> TableSnapshot:
    t_rename = (old_name, new_name)
    return replace(
        tbl,
        name=new_name,
        columns=tuple(
            replace(
                c,
                generated_expr=rewrite_table_column_refs(
                    c.generated_expr, {}, table_rename=t_rename
                ),
            )
            if c.generated_expr is not None
            else c
            for c in tbl.columns
        ),
        checks=tuple(
            replace(ck, expr_sql=rewrite_table_column_refs(ck.expr_sql, {}, table_rename=t_rename))
            for ck in tbl.checks
        ),
        indexes=tuple(
            replace(i, where_sql=rewrite_table_column_refs(i.where_sql, {}, table_rename=t_rename))
            if i.where_sql is not None
            else i
            for i in tbl.indexes
        ),
        foreign_keys=new_fks,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable(_BaseOp):
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
    schema: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RenameTable:
        return cls(
            old_name=req_str(data, "old_name"),
            new_name=req_str(data, "new_name"),
            schema=opt_str(data, "schema"),
        )

    @property
    def target_table(self) -> str | None:
        return self.old_name

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        eff_schema = self.schema or snapshot.schema
        old_key = resolve_table_key(snapshot, self.old_name, self.schema)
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
        eff = self.schema or schema
        return frozenset(
            {dep_absent("table", eff, self.old_name), dep("table", eff, self.new_name)}
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_table(self.schema or ctx.schema, self.old_name, self.new_name)
        return (
            self._step(
                ddl,
                f"Rename table {self.old_name} -> {self.new_name}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[RenameTable]:
        del before
        return (RenameTable(old_name=self.new_name, new_name=self.old_name, schema=self.schema),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameConstraint(_TableOp):
    op_kind: ClassVar[str] = "rename_constraint"
    table: str
    old_name: str
    new_name: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RenameConstraint:
        return cls(
            table=req_str(data, "table"),
            old_name=req_str(data, "old_name"),
            new_name=req_str(data, "new_name"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.table, self.op_kind)
        pk_name = self.new_name if tbl.primary_key_name == self.old_name else tbl.primary_key_name
        updated = replace(
            tbl,
            primary_key_name=pk_name,
            foreign_keys=tuple(
                replace(f, name=self.new_name) if f.name == self.old_name else f
                for f in tbl.foreign_keys
            ),
            unique_constraints=tuple(
                replace(u, name=self.new_name) if u.name == self.old_name else u
                for u in tbl.unique_constraints
            ),
            checks=tuple(
                replace(c, name=self.new_name) if c.name == self.old_name else c for c in tbl.checks
            ),
            temporal_constraints=tuple(
                replace(t, name=self.new_name) if t.name == self.old_name else t
                for t in tbl.temporal_constraints
            ),
            columns=tuple(
                replace(c, not_null_constraint=self.new_name)
                if c.not_null_constraint == self.old_name
                else c
                for c in tbl.columns
            ),
        )
        if updated == tbl and self.old_name != self.new_name:
            raise MigrationError(
                f"Cannot apply rename_constraint: constraint {self.old_name!r} not found on "
                f"{self.table!r}"
            )
        return with_table(snapshot, updated)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.new_name, self.table)

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {
                dep("constraint", eff, bare, self.old_name, state=DependencyState.ABSENT),
                dep("constraint", eff, bare, self.new_name),
            }
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.rename_constraint(eff, bare, self.old_name, self.new_name)
        return (
            self._step(
                ddl,
                f"Rename constraint {self.old_name} to {self.new_name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[RenameConstraint]:
        del before
        return (RenameConstraint(table=self.table, old_name=self.new_name, new_name=self.old_name),)


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameIndex(_TableOp):
    op_kind: ClassVar[str] = "rename_index"
    table: str
    old_name: str
    new_name: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RenameIndex:
        return cls(
            table=req_str(data, "table"),
            old_name=req_str(data, "old_name"),
            new_name=req_str(data, "new_name"),
        )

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
        eff, bare = split_table(self.table, schema)
        return frozenset(
            {dep_absent("index", eff, bare, self.old_name), dep("index", eff, bare, self.new_name)}
        )

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema)
        return frozenset({dep("table", eff, bare)})

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema)
        ddl = RustCompiledDdl.rename_index(eff, self.old_name, self.new_name)
        return (
            self._step(
                ddl,
                f"Rename index {self.old_name} to {self.new_name} on {bare}",
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[RenameIndex]:
        del before
        return (RenameIndex(table=self.table, old_name=self.new_name, new_name=self.old_name),)


def _rename_table_column_refs(tbl: TableSnapshot, old: str, new: str) -> TableSnapshot:
    col_map, t_names = {old: new}, (tbl.name,)
    return replace(
        tbl,
        columns=tuple(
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
        ),
        primary_key_columns=rename_in_tuple(tbl.primary_key_columns, old, new),
        unique_constraints=tuple(
            replace(u, columns=rename_in_tuple(u.columns, old, new)) for u in tbl.unique_constraints
        ),
        checks=tuple(
            replace(
                ck, expr_sql=rewrite_table_column_refs(ck.expr_sql, col_map, table_names=t_names)
            )
            for ck in tbl.checks
        ),
        temporal_constraints=tuple(
            replace(
                tc,
                columns=rename_in_tuple(tc.columns, old, new),
                range_column=new if tc.range_column == old else tc.range_column,
            )
            for tc in tbl.temporal_constraints
        ),
        indexes=tuple(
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
        ),
        partition_by=(
            replace(tbl.partition_by, columns=rename_in_tuple(tbl.partition_by.columns, old, new))
            if tbl.partition_by is not None
            else None
        ),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn(_TableOp):
    op_kind: ClassVar[str] = "rename_column"
    table: str
    old_name: str
    new_name: str
    schema: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> RenameColumn:
        return cls(
            table=req_str(data, "table"),
            old_name=req_str(data, "old_name"),
            new_name=req_str(data, "new_name"),
            schema=opt_str(data, "schema"),
        )

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        eff_schema, bare = split_table(self.table, snapshot.schema, self.schema)
        target_key = resolve_table_key(snapshot, self.table, self.schema)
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
                        if (fk.ref_schema or cur_schema) == eff_schema and fk.ref_table == bare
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
            hazard(
                HazardLevel.BREAKING,
                "rename_column",
                self.table,
                f"Renaming {self.table}.{self.old_name} -> {self.new_name} breaks older "
                "replicas still selecting the old column name.",
                "Coordinate deploy or pass allow_breaking=True.",
            ),
        )

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        eff, bare = split_table(self.table, schema, self.schema)
        return frozenset(
            {dep_absent("col", eff, bare, self.old_name), dep("col", eff, bare, self.new_name)}
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self.table, ctx.schema, self.schema)
        ddl = RustCompiledDdl.rename_column(eff, bare, self.old_name, self.new_name)
        return (
            self._step(
                ddl,
                f"Rename column {bare}.{self.old_name} -> {self.new_name}",
                hazard=HazardLevel.BREAKING,
                retry=True,
            ),
        )

    def reverse(self, before: SchemaSnapshot) -> tuple[RenameColumn]:
        del before
        return (replace(self, old_name=self.new_name, new_name=self.old_name),)
