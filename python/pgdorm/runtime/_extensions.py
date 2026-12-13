from collections.abc import Sequence
from dataclasses import replace

from pgdorm._pgdorm import (
    PostgresError,
    RustCompiledDdl,
    RustCompiledQuery,
    create_extension_ddl,
    ddl_as_query,
)
from pgdorm.model import (
    EXTENSION_SCHEMA,
    AnyTable,
    DdlFkSpec,
    FrozenRegistry,
    Registry,
    ResolvedForeignKey,
    RoutineSpec,
    SchemaLintError,
    order_tables_for_ddl,
    required_extensions,
)
from pgdorm.query import compile_type_table_seed
from pgdorm.routine import SqlFunction, registered_functions
from pgdorm.runtime._tx import Transaction
from pgdorm.trigger import Trigger
from pgdorm.view import View, compile_create_view, compile_drop_view


class _DdlBatch:
    __slots__ = ("executed", "owner_by_sql", "queries")

    def __init__(self) -> None:
        self.queries: list[RustCompiledQuery] = []
        self.executed: list[str] = []
        self.owner_by_sql: dict[str, AnyTable] = {}

    def add(self, ddl: RustCompiledDdl, owner: AnyTable | None = None) -> None:
        self.queries.append(ddl_as_query(ddl))
        self.executed.append(ddl.sql)
        if owner is not None:
            self.owner_by_sql[ddl.sql] = owner


async def _commit_batch(tx: Transaction, queries: list[RustCompiledQuery]) -> None:
    # One pipeline, one Sync: BEGIN (lazy), every statement, and COMMIT share a single RTT.
    await tx._rust.execute_pipeline(queries, commit=True)
    tx._committed = True


def _collect_non_public_schemas(ordered: Sequence[AnyTable], search_path: str | None) -> list[str]:
    return list(
        dict.fromkeys(
            sch
            for tbl in ordered
            if tbl.__pg_temp_mode__ is None
            and (sch := tbl.__pg_schema__ or search_path)
            and sch != "public"
        )
    )


def _build_deferred_fk_ddls(  # pragma: no cover - cyclic FK deferral path
    deferred_fks: Sequence[tuple[AnyTable, ResolvedForeignKey]],
    search_path: str | None,
) -> list[tuple[AnyTable, RustCompiledDdl]]:
    out: list[tuple[AnyTable, RustCompiledDdl]] = []
    for tbl, fk in deferred_fks:
        schema = tbl.__pg_schema__ or search_path or "public"
        fk_spec = DdlFkSpec(
            name=fk.name or "",
            columns=list(fk.columns),
            ref_schema=fk.ref_schema or search_path,
            ref_table=fk.ref_table,
            ref_columns=list(fk.ref_columns),
            on_delete=fk.on_delete,
            on_delete_columns=fk.on_delete_columns,
            deferrable=fk.deferrable,
            initially_deferred=fk.initially_deferred,
            enforced=fk.enforced,
        )
        ddl = RustCompiledDdl.add_foreign_key(
            schema, tbl.__pg_table__, fk_spec, not_valid=False, enforced=fk.enforced
        )
        out.append((tbl, ddl))
    return out


def _append_table_ddls(
    ordered: Sequence[AnyTable],
    deferred_by_table: dict[int, set[str | None]],
    search_path: str | None,
    batch: _DdlBatch,
) -> None:
    for tbl in ordered:
        spec = tbl._to_ir_spec()
        if skip_fks := deferred_by_table.get(id(tbl)):  # pragma: no cover - cyclic FK deferral
            spec = replace(
                spec,
                foreign_keys=tuple(fk for fk in spec.foreign_keys if fk.name not in skip_fks),
            )
        for ddl in RustCompiledDdl.create_table_from_ir(spec, default_schema=search_path):
            batch.add(ddl, tbl)
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
            seed_sql, compiled = compile_type_table_seed(
                tbl, search_path=tbl.__pg_schema__ or search_path
            )
            batch.queries.append(compiled)
            batch.executed.append(seed_sql)


def unpack_schema_targets(
    args: Sequence[AnyTable | Registry | FrozenRegistry],
    *,
    method_name: str,
) -> tuple[tuple[AnyTable, ...], tuple[type[View], ...], tuple[RoutineSpec, ...]]:
    """Unpack `*tables` or a single `Registry`/`FrozenRegistry`, rejecting bare collections."""
    for item in args:
        if isinstance(item, (tuple, list, set, frozenset)):
            raise TypeError(
                f"pool.{method_name}() does not accept a bare {type(item).__name__}; "
                f"pass `pool.{method_name}(*TABLES)` or wrap them in "
                f"`SCHEMA = pg.Registry(*TABLES)` and pass `pool.{method_name}(SCHEMA)`."
            )
    if len(args) == 1 and isinstance(args[0], (Registry, FrozenRegistry)):
        reg = args[0]
        reg_views = tuple(v for v in reg.views if isinstance(v, type) and issubclass(v, View))
        return reg.tables, reg_views, reg.routines
    if any(isinstance(item, (Registry, FrozenRegistry)) for item in args):
        raise TypeError(
            f"pool.{method_name}() accepts either a single pg.Registry/FrozenRegistry "
            "or individual tables, not both."
        )
    raw_tables = tuple(t for t in args if not isinstance(t, (Registry, FrozenRegistry)))
    phys = tuple(t for t in raw_tables if not issubclass(t, View))
    views = tuple(t for t in raw_tables if issubclass(t, View))
    return phys, views, ()


def _collect_index_functions(ordered: Sequence[AnyTable]) -> list[SqlFunction[object]]:
    reg = registered_functions()
    exprs = [e for tbl in ordered for idx in tbl.__pg_resolved_indexes__ for e in idx.exprs if e]
    return [fn for qname, fn in reg.items() if any(f"{qname}(" in e for e in exprs)]


def _split_routines(
    idx_fns: Sequence[SqlFunction[object]],
    explicit: Sequence[RoutineSpec],
) -> tuple[list[SqlFunction[object]], list[SqlFunction[object]], list[RoutineSpec]]:
    pre_fns: list[SqlFunction[object]] = list(idx_fns)
    seen = {fn.qualified_name for fn in pre_fns}
    post_fns: list[SqlFunction[object]] = []
    legacy: list[RoutineSpec] = []
    for item in explicit:
        if isinstance(item, SqlFunction):
            if item.qualified_name not in seen:
                seen.add(item.qualified_name)
                post_fns.append(item)
        else:
            legacy.append(item)
    return pre_fns, post_fns, legacy


def _append_preamble_ddls(
    ordered: Sequence[AnyTable],
    views: Sequence[type[View]],
    pre_fns: Sequence[SqlFunction[object]],
    all_fns: Sequence[SqlFunction[object]],
    search_path: str | None,
    batch: _DdlBatch,
) -> None:
    exts = list(
        dict.fromkeys(
            [*required_extensions(ordered), *(e for fn in all_fns for e in fn.extensions)]
        )
    )
    for name in exts:
        batch.add(create_extension_ddl(name, EXTENSION_SCHEMA))
    schemas = list(
        dict.fromkeys(
            [
                *_collect_non_public_schemas([*ordered, *views], search_path),
                *(fn.schema for fn in all_fns if fn.schema and fn.schema != "public"),
            ]
        )
    )
    for sch in schemas:
        batch.add(RustCompiledDdl.create_schema(sch, if_not_exists=True))
    for fn in pre_fns:
        for ddl in fn.to_ddl():
            batch.add(ddl)


def _append_trigger_ddls(
    ordered: Sequence[AnyTable],
    search_path: str | None,
    batch: _DdlBatch,
) -> None:
    emitted_fns: set[tuple[str, str]] = set()
    for tbl in ordered:
        for tr in getattr(tbl, "__pg_triggers__", ()):
            if not isinstance(tr, Trigger):  # pragma: no cover - defensive guard
                continue
            fn_ddl, tr_ddl = tr.compile_ddl(tbl, default_schema=search_path)
            fn_key = (
                tr.fn.resolve_schema(table_cls=tbl, default_schema=search_path),
                tr.fn.resolve_name(table_cls=tbl),
            )
            if fn_key not in emitted_fns:
                emitted_fns.add(fn_key)
                batch.add(fn_ddl, tbl)
            batch.add(tr_ddl, tbl)


def _append_post_table_ddls(
    post_fns: Sequence[SqlFunction[object]],
    legacy_routines: Sequence[RoutineSpec],
    all_views: Sequence[type[View]],
    batch: _DdlBatch,
) -> None:
    for fn in post_fns:
        for ddl in fn.to_ddl():
            batch.add(ddl)
    for leg in legacy_routines:
        ddl_obj = leg.to_ddl()
        if isinstance(ddl_obj, RustCompiledDdl):
            batch.add(ddl_obj)
    for view_cls in all_views:
        for ddl in compile_create_view(view_cls):
            batch.add(ddl, view_cls)


async def create_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    views: Sequence[type[View]] = (),
    routines: Sequence[RoutineSpec] = (),
    search_path: str | None,
) -> list[str]:
    """Create extensions, schemas, routines, tables, seeds, views, and triggers in 1 RTT."""
    phys_tables = [t for t in tables if not issubclass(t, View)]
    all_views: list[type[View]] = list(
        dict.fromkeys([*(t for t in tables if issubclass(t, View)), *views])
    )
    ordered, deferred_fks = order_tables_for_ddl(phys_tables, default_schema=search_path)
    pre_fns, post_fns, legacy_routines = _split_routines(
        _collect_index_functions(ordered), routines
    )
    batch = _DdlBatch()
    _append_preamble_ddls(ordered, all_views, pre_fns, [*pre_fns, *post_fns], search_path, batch)
    deferred_by_table: dict[int, set[str | None]] = {}
    for tbl, fk in deferred_fks:  # pragma: no cover - cyclic FK deferral
        deferred_by_table.setdefault(id(tbl), set()).add(fk.name)
    _append_table_ddls(ordered, deferred_by_table, search_path, batch)
    for tbl, ddl in _build_deferred_fk_ddls(deferred_fks, search_path):  # pragma: no cover
        batch.add(ddl, tbl)
    _append_post_table_ddls(post_fns, legacy_routines, all_views, batch)
    _append_trigger_ddls(ordered, search_path, batch)
    try:
        await _commit_batch(tx, batch.queries)
    except PostgresError as err:
        owner = batch.owner_by_sql.get(err.sql or "")
        if owner is not None and err.sqlstate == "42704" and 'access method "gist"' in err.message:
            raise SchemaLintError(
                f"Table {owner.__name__!r}: a WITHOUT OVERLAPS key column type "
                "has no GiST operator class, even with `btree_gist`."
            ) from err
        raise
    return batch.executed


def _append_drop_trigger_fn_ddls(
    ordered: Sequence[AnyTable],
    search_path: str | None,
    cascade: bool,
    ddls: list[RustCompiledDdl],
) -> None:
    seen: set[tuple[str, str]] = set()
    for tbl in reversed(ordered):
        for tr in getattr(tbl, "__pg_triggers__", ()):
            if not isinstance(tr, Trigger):  # pragma: no cover - defensive guard
                continue
            key = (
                tr.fn.resolve_schema(table_cls=tbl, default_schema=search_path),
                tr.fn.resolve_name(table_cls=tbl),
            )
            if key not in seen:
                seen.add(key)
                ddls.append(
                    tr.fn.drop_ddl(
                        table_cls=tbl, default_schema=search_path, if_exists=True, cascade=cascade
                    )
                )


async def drop_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    views: Sequence[type[View]] = (),
    routines: Sequence[RoutineSpec] = (),
    search_path: str | None,
    cascade: bool = False,
) -> list[str]:
    """Drop views, tables (reverse FK/CTI order), trigger functions, and routines in 1 RTT."""
    phys_tables = [t for t in tables if not issubclass(t, View)]
    all_views: list[type[View]] = list(
        dict.fromkeys([*(t for t in tables if issubclass(t, View)), *views])
    )
    ordered, _ = order_tables_for_ddl(phys_tables, default_schema=search_path)
    pre_fns, post_fns, _ = _split_routines(_collect_index_functions(ordered), routines)
    ddls: list[RustCompiledDdl] = [
        compile_drop_view(v, if_exists=True, cascade=cascade) for v in reversed(all_views)
    ]
    for fn in reversed(post_fns):
        ddls.extend(fn.to_drop_ddl(if_exists=True, cascade=cascade))
    for tbl in reversed(ordered):
        # Mirror create_all: temp tables and tables without a known schema stay unqualified so
        # the session search_path resolves the drop to the very relation it created.
        target_schema = (
            None if tbl.__pg_temp_mode__ is not None else tbl.__pg_schema__ or search_path
        )
        ddls.append(RustCompiledDdl.drop_table(target_schema, tbl.__pg_table__, cascade=cascade))
    _append_drop_trigger_fn_ddls(ordered, search_path, cascade, ddls)
    for fn in reversed(pre_fns):
        ddls.extend(fn.to_drop_ddl(if_exists=True, cascade=cascade))
    await _commit_batch(tx, [ddl_as_query(ddl) for ddl in ddls])
    return [ddl.sql for ddl in ddls]
