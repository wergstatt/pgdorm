from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    IndexSnapshot,
    LockMode,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._op_base import (
    CompileContext,
    OperationDependency,
    TableRef,
    _BaseOp,
    _TableOp,
    dep,
    dep_absent,
    expr_referenced_columns,
    ident_len_hazards,
    index_ddl_spec,
    index_include,
    resolve_table_key,
    split_table,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex(_TableOp):
    op_kind: ClassVar[str] = "create_index"
    table: TableRef
    index: IndexSnapshot
    partitioned: bool = False

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.index.name, self._table_str())

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        eff, bare = split_table(tname, schema)
        req: set[OperationDependency] = {
            dep("extensions", "", ""),
            dep("table", eff, bare),
            dep_absent("index", eff, bare, self.index.name),
            *(
                dep("col", eff, bare, c)
                for i, c in enumerate(self.index.columns)
                if i >= len(self.index.exprs) or self.index.exprs[i] is None
            ),
            *(dep("col", eff, bare, c) for c in index_include(self.index)),
        }
        known = known_cols_by_table.get(tname) or known_cols_by_table.get(bare, set())
        if self.index.where_sql is not None:
            req.update(
                dep("col", eff, bare, c)
                for c in expr_referenced_columns(self.index.where_sql, known)
            )
        for expr in self.index.exprs:
            if expr is not None:
                req.update(dep("col", eff, bare, c) for c in expr_referenced_columns(expr, known))
        return frozenset(req)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        use_concurrent = ctx.online and not ctx.is_new_table and not self.partitioned
        ddl = RustCompiledDdl.create_index(
            index_ddl_spec(eff, bare, self.index, concurrently=use_concurrent)
        )
        step = self._step(
            ddl,
            f"Create index {self.index.name} on {bare}",
            transactional=not use_concurrent,
            lock=LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.SHARE,
        )
        if use_concurrent:
            step = replace(step, action=DdlAction(ddl=ddl, concurrent_index=(eff, self.index.name)))
        return (step,)


@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex(_TableOp):
    op_kind: ClassVar[str] = "drop_index"
    table: TableRef
    name: str
    partitioned: bool = False

    def provides(
        self, schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        eff, bare = split_table(tname, schema)
        out = {dep_absent("index", eff, bare, self.name)}
        if current is not None and (tbl := current.tables.get(resolve_table_key(current, tname))):
            for idx in tbl.indexes:
                if idx.name == self.name:
                    out.update(dep_absent("col_dep", eff, bare, c) for c in idx.columns)
        return frozenset(out)

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, _ = split_table(self._table_str(), ctx.schema)
        use_concurrent = ctx.online and not self.partitioned
        ddl = RustCompiledDdl.drop_index(eff, self.name, concurrently=use_concurrent)
        return (
            self._step(
                ddl,
                f"Drop index {self.name}",
                transactional=not use_concurrent,
                lock=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard=HazardLevel.LOCK_SENSITIVE,
                retry=not use_concurrent,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ReindexIndex(_BaseOp):
    """Rebuild an existing PostgreSQL index (`REINDEX INDEX [CONCURRENTLY]`)."""

    op_kind: ClassVar[str] = "reindex_index"
    name: str
    concurrently: bool = True
    schema: str | None = None

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff = self.schema or ctx.schema
        ddl = RustCompiledDdl.reindex_index(eff, self.name, concurrently=self.concurrently)
        return (
            self._step(
                ddl,
                f"Reindex {self.name}",
                transactional=not self.concurrently,
                lock=(LockMode.SHARE_UPDATE_EXCLUSIVE if self.concurrently else LockMode.SHARE),
                hazard=HazardLevel.SAFE if self.concurrently else HazardLevel.LOCK_SENSITIVE,
                retry=not self.concurrently,
            ),
        )
