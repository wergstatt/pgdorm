from dataclasses import dataclass, replace
from typing import ClassVar

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import IndexMethod, IndexOrder, UniqueNulls
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    IndexSnapshot,
    LockMode,
    MigrationHazard,
    MigrationStep,
    PartitionedIndexSpec,
    SchemaSnapshot,
    clamp_pg_ident,
    normalize_sql_expr,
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
    resolve_column_ref,
    resolve_table_key,
    resolve_table_ref,
    split_table,
)
from pgdorm.model import ColBase, ExprBase, Index, IndexAccessMethod, auto_ix_ident, expr_slug


def _index_order_from_flags(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


def _resolve_declarative_index_item(
    item: object, *, table: str
) -> tuple[str, IndexOrder, str | None, str | None]:
    if isinstance(item, ColBase):
        return (resolve_column_ref(item, table), IndexOrder.ASC, None, None)
    if isinstance(item, ExprBase):
        sql = item._rust.to_ddl_sql()
        return (expr_slug(sql), IndexOrder.ASC, normalize_sql_expr(sql), None)
    col_ref = getattr(item, "col_ref", None)
    if col_ref is not None:
        order = _index_order_from_flags(
            desc=bool(getattr(item, "desc", False)),
            nulls_first=bool(getattr(item, "nulls_first", False)),
            nulls_last=bool(getattr(item, "nulls_last", False)),
        )
        opclass: str | None = getattr(item, "opclass", None)
        if isinstance(col_ref, ExprBase):
            sql = col_ref._rust.to_ddl_sql()
            return (expr_slug(sql), order, normalize_sql_expr(sql), opclass)
        return (resolve_column_ref(col_ref, table), order, None, opclass)
    raise TypeError(f"Unsupported pg.Index column item: {type(item).__name__}")  # pragma: no cover


def _coerce_index_snapshot(
    raw: IndexSnapshot | Index, *, table: str, bare_table: str, name: str | None
) -> IndexSnapshot:
    if isinstance(raw, IndexSnapshot):
        return replace(raw, name=name) if name is not None else raw
    if not isinstance(raw, Index):
        raise TypeError(
            f"CreateIndex(index=...) expected IndexSnapshot or pg.Index, got {type(raw).__name__}."
        )
    resolved = [_resolve_declarative_index_item(item, table=table) for item in raw.col_refs]
    cols = tuple(c for c, _, _, _ in resolved)
    orders_raw = tuple(o for _, o, _, _ in resolved)
    column_orders = orders_raw if any(orders_raw) else ()
    exprs_raw = tuple(e for _, _, e, _ in resolved)
    exprs = exprs_raw if any(e is not None for e in exprs_raw) else ()
    opclasses_raw = tuple(oc for _, _, _, oc in resolved)
    opclasses = opclasses_raw if any(oc is not None for oc in opclasses_raw) else ()
    include = tuple(resolve_column_ref(c, table) for c in raw.include_refs)
    using_val: IndexMethod | str = (
        raw.using.name if isinstance(raw.using, IndexAccessMethod) else raw.using
    )
    where_sql = normalize_sql_expr(raw.where_sql)
    idx_name = name or clamp_pg_ident(
        auto_ix_ident(
            bare_table,
            cols,
            column_orders,
            unique=raw.unique,
            where_sql=raw.where_sql,
            using=str(using_val),
            opclasses=opclasses,
        )
    )
    return IndexSnapshot(
        name=idx_name,
        columns=cols,
        column_orders=column_orders,
        unique=raw.unique,
        nulls_not_distinct=raw.nulls is UniqueNulls.NOT_DISTINCT,
        where_sql=where_sql,
        valid=True,
        using=using_val,
        opclasses=opclasses,
        include=include,
        exprs=exprs,
        storage_params=raw.storage_params,
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateIndex(_TableOp):
    op_kind: ClassVar[str] = "create_index"
    table: TableRef
    index: IndexSnapshot
    partitioned: bool = False

    def __init__(
        self,
        *,
        table: TableRef,
        index: IndexSnapshot | Index,
        partitioned: bool = False,
        name: str | None = None,
    ) -> None:
        object.__setattr__(self, "table", resolve_table_ref(table))
        object.__setattr__(
            self,
            "index",
            _coerce_index_snapshot(
                index, table=self._table_str(), bare_table=self._bare_table(), name=name
            ),
        )
        object.__setattr__(self, "partitioned", partitioned)

    def hazards(self, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
        return ident_len_hazards(self.index.name, self._table_str())

    def requires(
        self, schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        tname = self._table_str()
        idx = self.index
        eff, bare = split_table(tname, schema)
        known = known_cols_by_table.get(tname) or known_cols_by_table.get(bare, set())
        return frozenset(
            {
                dep("extensions", "", ""),
                dep("table", eff, bare),
                dep_absent("index", eff, bare, idx.name),
                *(dep("col", eff, bare, c) for c in _index_referenced_columns(idx, known)),
            }
        )

    def compile_steps(self, ctx: CompileContext) -> tuple[MigrationStep, ...]:
        eff, bare = split_table(self._table_str(), ctx.schema)
        idx = self.index
        if self.partitioned and not ctx.is_new_table and ctx.online:
            only_ddl = RustCompiledDdl.create_index(
                index_ddl_spec(eff, bare, idx, concurrently=False, only=True)
            )
            step = self._step(
                only_ddl,
                f"Create partitioned index {idx.name} on {bare} online",
                transactional=False,
                lock=LockMode.SHARE_UPDATE_EXCLUSIVE,
            )
            spec = PartitionedIndexSpec(schema=eff, table=bare, index=idx)
            return (replace(step, action=DdlAction(ddl=only_ddl, partitioned_index=spec)),)
        use_concurrent = ctx.online and not ctx.is_new_table and not self.partitioned
        ddl = RustCompiledDdl.create_index(
            index_ddl_spec(eff, bare, idx, concurrently=use_concurrent)
        )
        part_blocking = self.partitioned and not ctx.is_new_table and not ctx.online
        step = self._step(
            ddl,
            f"Create index {idx.name} on {bare}",
            transactional=not use_concurrent,
            lock=LockMode.SHARE_UPDATE_EXCLUSIVE if use_concurrent else LockMode.SHARE,
            hazard=HazardLevel.LOCK_SENSITIVE if part_blocking else HazardLevel.SAFE,
        )
        if use_concurrent:
            step = replace(step, action=DdlAction(ddl=ddl, concurrent_index=(eff, idx.name)))
        return (step,)


def _index_referenced_columns(idx: IndexSnapshot, known_cols: set[str]) -> set[str]:
    cols = {c for i, c in enumerate(idx.columns) if i >= len(idx.exprs) or idx.exprs[i] is None}
    cols.update(index_include(idx))
    if idx.where_sql is not None:
        cols.update(expr_referenced_columns(idx.where_sql, known_cols))
    for expr in idx.exprs:
        if expr is not None:
            cols.update(expr_referenced_columns(expr, known_cols))
    return cols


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
            col_names = {c.name for c in tbl.columns}
            for idx in tbl.indexes:
                if idx.name == self.name:
                    out.update(
                        dep_absent("col_dep", eff, bare, c)
                        for c in _index_referenced_columns(idx, col_names)
                    )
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
