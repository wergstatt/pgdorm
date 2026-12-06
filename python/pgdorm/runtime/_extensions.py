from collections.abc import Iterator, Sequence
from dataclasses import replace

from pgdorm._pgdorm import (
    PostgresError,
    RustCompiledDdl,
    RustCompiledQuery,
    create_extension_ddl,
    ddl_as_query,
    quote_ident,
)
from pgdorm.model import (
    EXTENSION_SCHEMA,
    AnyTable,
    ResolvedForeignKey,
    SchemaLintError,
    order_tables_for_ddl,
    required_extensions,
)
from pgdorm.query import compile_type_table_seed
from pgdorm.routine import SqlFunction, registered_functions
from pgdorm.runtime._tx import Transaction
from pgdorm.trigger import Trigger
from pgdorm.view import View, compile_create_view, compile_drop_view


async def _commit_batch(tx: Transaction, queries: list[RustCompiledQuery]) -> None:
    # One pipeline, one Sync: BEGIN (lazy), every statement, and COMMIT share a single RTT.
    await tx._rust.execute_pipeline(queries, commit=True)
    tx._committed = True


def _collect_non_public_schemas(ordered: Sequence[AnyTable], search_path: str | None) -> list[str]:
    seen: list[str] = []
    for tbl in ordered:
        if tbl.__pg_temp_mode__ is None:  # pragma: no branch
            sch = tbl.__pg_schema__ or search_path
            if sch and sch != "public" and sch not in seen:
                seen.append(sch)
    return seen


def _build_deferred_fk_ddls(  # pragma: no cover - cyclic FK deferral path
    deferred_fks: Sequence[tuple[AnyTable, ResolvedForeignKey]],
    search_path: str | None,
) -> list[tuple[AnyTable, RustCompiledDdl]]:
    out: list[tuple[AnyTable, RustCompiledDdl]] = []
    for tbl, fk in deferred_fks:
        schema = tbl.__pg_schema__ or search_path or "public"
        on_delete: str | None = None
        if fk.on_delete is not None:
            if fk.on_delete_columns:
                cols = ", ".join(quote_ident(c) for c in fk.on_delete_columns)
                on_delete = f"SET NULL ({cols})"
            else:
                on_delete = fk.on_delete.value
        fk_tuple = (
            fk.name or "",
            list(fk.columns),
            fk.ref_schema or search_path,
            fk.ref_table,
            list(fk.ref_columns),
            on_delete,
            fk.deferrable,
            fk.initially_deferred,
            fk.enforced,
        )
        ddl = RustCompiledDdl.add_foreign_key(
            schema, tbl.__pg_table__, fk_tuple, not_valid=False, enforced=fk.enforced
        )
        out.append((tbl, ddl))
    return out


def _append_table_ddls(
    ordered: Sequence[AnyTable],
    deferred_by_table: dict[int, set[str | None]],
    search_path: str | None,
    queries: list[RustCompiledQuery],
    executed: list[str],
    owner_by_sql: dict[str, AnyTable],
) -> None:
    for tbl in ordered:
        spec = tbl._to_ir_spec()
        if skip_fks := deferred_by_table.get(id(tbl)):  # pragma: no cover - cyclic FK deferral
            spec = replace(
                spec,
                foreign_keys=tuple(fk for fk in spec.foreign_keys if fk.name not in skip_fks),
            )
        for ddl in RustCompiledDdl.create_table_from_ir(spec, default_schema=search_path):
            queries.append(ddl_as_query(ddl))
            executed.append(ddl.sql)
            owner_by_sql[ddl.sql] = tbl
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
            schema = tbl.__pg_schema__ or search_path
            seed_sql, compiled = compile_type_table_seed(tbl, search_path=schema)
            queries.append(compiled)
            executed.append(seed_sql)


def _iter_index_exprs(ordered: Sequence[AnyTable]) -> Iterator[str]:
    for tbl in ordered:
        for idx in tbl.__pg_resolved_indexes__:
            for expr in idx.exprs:
                if expr:  # pragma: no branch
                    yield expr


def _collect_index_functions(ordered: Sequence[AnyTable]) -> list[SqlFunction[object]]:
    reg = registered_functions()
    found: list[SqlFunction[object]] = []
    seen: set[str] = set()
    for expr in _iter_index_exprs(ordered):
        for qname, fn in reg.items():
            if qname not in seen and f"{qname}(" in expr:
                seen.add(qname)
                found.append(fn)
    return found


def _append_preamble_ddls(
    ordered: Sequence[AnyTable],
    views: Sequence[type[View]],
    idx_fns: Sequence[SqlFunction[object]],
    search_path: str | None,
    queries: list[RustCompiledQuery],
    executed: list[str],
) -> None:
    exts = list(required_extensions(ordered))
    for fn in idx_fns:
        for ext in fn.extensions:
            if ext not in exts:  # pragma: no branch
                exts.append(ext)
    for name in exts:
        ddl = create_extension_ddl(name, EXTENSION_SCHEMA)
        queries.append(ddl_as_query(ddl))
        executed.append(ddl.sql)
    schemas = _collect_non_public_schemas([*ordered, *views], search_path)
    for fn in idx_fns:
        if fn.schema and fn.schema != "public" and fn.schema not in schemas:  # pragma: no cover
            schemas.append(fn.schema)
    for sch in schemas:
        ddl = RustCompiledDdl.create_schema(sch, if_not_exists=True)
        queries.append(ddl_as_query(ddl))
        executed.append(ddl.sql)
    for fn in idx_fns:
        for ddl in fn.to_ddl():
            queries.append(ddl_as_query(ddl))
            executed.append(ddl.sql)


def _append_trigger_ddls(
    ordered: Sequence[AnyTable],
    search_path: str | None,
    queries: list[RustCompiledQuery],
    executed: list[str],
    owner_by_sql: dict[str, AnyTable],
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
                queries.append(ddl_as_query(fn_ddl))
                executed.append(fn_ddl.sql)
                owner_by_sql[fn_ddl.sql] = tbl
            queries.append(ddl_as_query(tr_ddl))
            executed.append(tr_ddl.sql)
            owner_by_sql[tr_ddl.sql] = tbl


async def create_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
) -> list[str]:
    """Create extensions, schemas, tables (FK/CTI order), TypeTable seeds, and views in 1 RTT."""
    phys_tables = [t for t in tables if not issubclass(t, View)]
    views: list[type[View]] = [t for t in tables if issubclass(t, View)]
    ordered, deferred_fks = order_tables_for_ddl(phys_tables, default_schema=search_path)
    idx_fns = _collect_index_functions(ordered)
    queries: list[RustCompiledQuery] = []
    executed: list[str] = []
    owner_by_sql: dict[str, AnyTable] = {}
    _append_preamble_ddls(ordered, views, idx_fns, search_path, queries, executed)
    deferred_by_table: dict[int, set[str | None]] = {}
    for tbl, fk in deferred_fks:  # pragma: no cover - cyclic FK deferral
        deferred_by_table.setdefault(id(tbl), set()).add(fk.name)
    _append_table_ddls(ordered, deferred_by_table, search_path, queries, executed, owner_by_sql)
    for tbl, ddl in _build_deferred_fk_ddls(deferred_fks, search_path):  # pragma: no cover
        queries.append(ddl_as_query(ddl))
        executed.append(ddl.sql)
        owner_by_sql[ddl.sql] = tbl
    for view_cls in views:
        for ddl in compile_create_view(view_cls):
            queries.append(ddl_as_query(ddl))
            executed.append(ddl.sql)
            owner_by_sql[ddl.sql] = view_cls
    _append_trigger_ddls(ordered, search_path, queries, executed, owner_by_sql)
    try:
        await _commit_batch(tx, queries)
    except PostgresError as err:
        owner = owner_by_sql.get(err.sql or "")
        if owner is not None and err.sqlstate == "42704" and 'access method "gist"' in err.message:
            raise SchemaLintError(
                f"Table {owner.__name__!r}: a WITHOUT OVERLAPS key column type "
                "has no GiST operator class, even with `btree_gist`."
            ) from err
        raise
    return executed


async def drop_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
    cascade: bool = False,
) -> list[str]:
    """Drop views then `tables` in reverse FK/CTI order as one committed pipeline."""
    phys_tables = [t for t in tables if not issubclass(t, View)]
    views: list[type[View]] = [t for t in tables if issubclass(t, View)]
    ordered, _ = order_tables_for_ddl(phys_tables, default_schema=search_path)
    ddls: list[RustCompiledDdl] = [
        compile_drop_view(v, if_exists=True, cascade=cascade) for v in reversed(views)
    ]
    for tbl in reversed(ordered):
        # Mirror create_all: temp tables and tables without a known schema stay unqualified so
        # the session search_path resolves the drop to the very relation it created.
        target_schema = (
            None if tbl.__pg_temp_mode__ is not None else tbl.__pg_schema__ or search_path
        )
        ddls.append(RustCompiledDdl.drop_table(target_schema, tbl.__pg_table__, cascade=cascade))
    await _commit_batch(tx, [ddl_as_query(ddl) for ddl in ddls])
    return [ddl.sql for ddl in ddls]
