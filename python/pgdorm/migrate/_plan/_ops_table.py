from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl, create_extension_ddl
from pgdorm.migrate._catalog import (
    HazardLevel,
    LockMode,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._expr_rewrite import rewrite_table_column_refs
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    CreateIndexDdlSpec,
    OperationDependency,
    _BaseOp,
    _TableOp,
    col_spec,
    cols_key,
    dep,
    dep_absent,
    fk_spec,
    ident_len_hazards,
    require_table,
    with_table,
)
from pgdorm.migrate._plan._seq_helpers import sequence_ddls_for_columns
from pgdorm.model import EXTENSION_SCHEMA
from pgdorm.routine import registered_functions


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTableDdlSpec:
    schema: str
    name: str
    columns: list[tuple[str, str, bool, bool, str | None, str | None, bool]]
    pk_columns: list[str]
    uniques: list[tuple[str, list[str], bool]]
    temporals: list[tuple[str, list[str], str, bool]]
    fks: list[tuple[str, list[str], str | None, str, list[str], str | None, bool, bool]]
    checks: list[tuple[str, str]]
    partition_by: tuple[str, list[str]] | None = None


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
            out.add(dep("unique", eff, tbl.name, cols_key(pk_cols)))
        out.update(
            dep("unique", eff, tbl.name, cols_key(u.columns)) for u in tbl.unique_constraints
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
            req.add(dep("unique", rs, fk.ref_table, cols_key(fk.ref_columns)))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        tbl = self.table
        eff_schema, defer = tbl.schema or ctx.schema, frozenset(self.defer_fks)
        part = (
            (tbl.partition_by.strategy, list(tbl.partition_by.columns))
            if tbl.partition_by is not None
            else None
        )
        seq_before, seq_after = sequence_ddls_for_columns(
            tbl.columns, table_schema=eff_schema, table_name=tbl.name
        )
        fn_ddls: list[RustCompiledDdl] = []
        seen_fns: set[str] = set()
        reg = registered_functions()
        for idx in tbl.indexes:
            for expr in idx.exprs:
                if not expr:
                    continue
                for qname, fn in reg.items():
                    if qname not in seen_fns and f"{qname}(" in expr:
                        seen_fns.add(qname)
                        stmts = fn.to_ddl()
                        if any("unaccent(" in s.sql for s in stmts):
                            fn_ddls.append(create_extension_ddl("unaccent", EXTENSION_SCHEMA))
                        fn_ddls.extend(stmts)
        ddls = [
            *fn_ddls,
            *seq_before,
            RustCompiledDdl.create_table(
                CreateTableDdlSpec(
                    schema=eff_schema,
                    name=tbl.name,
                    columns=[col_spec(c) for c in tbl.columns],
                    pk_columns=list(tbl.pk_columns()),
                    uniques=[
                        (u.name, list(u.columns), u.nulls_not_distinct)
                        for u in tbl.unique_constraints
                    ],
                    temporals=[
                        (t.name, list(t.columns), t.range_column, t.is_primary_key)
                        for t in tbl.temporal_constraints
                    ],
                    fks=[fk_spec(fk) for fk in tbl.foreign_keys if fk.name not in defer],
                    checks=[(c.name, c.expr_sql) for c in tbl.checks],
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
                        column_orders=list(i.column_orders) or None,
                        using=i.using,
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


@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable(_BaseOp):
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str

    @property
    def target_table(self) -> str | None:
        return self.old_name

    def apply(self, snapshot: SchemaSnapshot) -> SchemaSnapshot:
        tbl = require_table(snapshot, self.old_name, self.op_kind)
        if self.new_name in snapshot.tables:
            raise MigrationError(
                f"Cannot apply rename_table: target {self.new_name!r} already exists"
            )
        tables: dict[str, TableSnapshot] = {}
        for tname, cur in snapshot.tables.items():
            new_fks = tuple(
                replace(fk, ref_table=self.new_name)
                if (fk.ref_schema or snapshot.schema) == snapshot.schema
                and fk.ref_table == self.old_name
                else fk
                for fk in cur.foreign_keys
            )
            if tname == self.old_name:
                t_rename = (self.old_name, self.new_name)
                rewritten_cols = tuple(
                    replace(
                        c,
                        generated_expr=rewrite_table_column_refs(
                            c.generated_expr, {}, table_rename=t_rename
                        ),
                    )
                    if c.generated_expr is not None
                    else c
                    for c in tbl.columns
                )
                rewritten_chks = tuple(
                    replace(
                        ck,
                        expr_sql=rewrite_table_column_refs(ck.expr_sql, {}, table_rename=t_rename),
                    )
                    for ck in tbl.checks
                )
                rewritten_idxs = tuple(
                    replace(
                        i,
                        where_sql=rewrite_table_column_refs(i.where_sql, {}, table_rename=t_rename),
                    )
                    if i.where_sql is not None
                    else i
                    for i in tbl.indexes
                )
                tables[self.new_name] = replace(
                    tbl,
                    name=self.new_name,
                    columns=rewritten_cols,
                    checks=rewritten_chks,
                    indexes=rewritten_idxs,
                    foreign_keys=new_fks,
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
        return frozenset(
            {
                dep_absent("table", schema, self.old_name),
                dep("table", schema, self.new_name),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        ddl = RustCompiledDdl.rename_table(ctx.schema, self.old_name, self.new_name)
        desc = f"Rename table {self.old_name} -> {self.new_name}"
        return (self._step(ddl, desc, hazard=HazardLevel.BREAKING, retry=True),)
