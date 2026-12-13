"""Partition attach/detach helpers with `pg_inherits.inhdetachpending` FINALIZE auto-resume."""

from pgdorm.model import Col, Table, col
from pgdorm.query import compile_detach_partition, func, select
from pgdorm.runtime._read_pool import ReadPool


class _PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = col()
    nspname: Col[str] = col()


_PgNamespace.__pg_table__ = "pg_namespace"


class _PgClass(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = col()
    relname: Col[str] = col()
    relnamespace: Col[int] = col()


_PgClass.__pg_table__ = "pg_class"


class _PgInherits(Table, schema="pg_catalog", read_only=True):
    inhrelid: Col[int] = col()
    inhparent: Col[int] = col()
    inhdetachpending: Col[bool] = col()


_PgInherits.__pg_table__ = "pg_inherits"


def _resolve_part_schema_name(
    partition: type[Table] | str, fallback_schema: str | None
) -> tuple[str | None, str]:
    if isinstance(partition, str):
        if "." in partition:
            p_sch, p_name = partition.split(".", 1)
            return p_sch, p_name
        return fallback_schema, partition
    return partition.__pg_schema__ or fallback_schema, partition.__pg_table__


async def is_detach_pending(
    pool: ReadPool,
    parent: type[Table],
    partition: type[Table] | str,
    *,
    search_path: str | None,
) -> bool:
    """Return True when `pg_inherits.inhdetachpending` is set from an interrupted detach."""
    parent_schema = parent.__pg_schema__ or search_path
    part_schema, part_name = _resolve_part_schema_name(partition, parent_schema)
    p_cls = _PgClass.alias("p")
    p_ns = _PgNamespace.alias("pn")
    c_cls = _PgClass.alias("c")
    c_ns = _PgNamespace.alias("cn")
    parent_ns_cond = (
        p_ns.nspname == parent_schema
        if parent_schema
        else p_ns.nspname == func("current_schema", returns=str)
    )
    part_ns_cond = (
        c_ns.nspname == part_schema
        if part_schema
        else c_ns.nspname == func("current_schema", returns=str)
    )
    stmt = (
        select(_PgInherits)
        .join(p_cls, on=_PgInherits.inhparent == p_cls.oid)
        .join(p_ns, on=p_cls.relnamespace == p_ns.oid)
        .join(c_cls, on=_PgInherits.inhrelid == c_cls.oid)
        .join(c_ns, on=c_cls.relnamespace == c_ns.oid)
        .columns(_PgInherits.inhdetachpending)
        .where(
            (p_cls.relname == parent.__pg_table__)
            & parent_ns_cond
            & (c_cls.relname == part_name)
            & part_ns_cond
        )
    )
    row = await pool.one_or_none(stmt)
    return bool(row is not None and row[0])


async def execute_detach_partition(
    pool: ReadPool,
    parent: type[Table],
    partition: type[Table] | str,
    *,
    concurrently: bool = True,
    finalize: bool = False,
    search_path: str | None = None,
) -> str:
    """Detach a partition, auto-resuming `FINALIZE` if `inhdetachpending` is already set."""
    if concurrently and finalize:
        raise ValueError("detach_partition cannot combine `concurrently=True` and `finalize=True`")
    eff_concurrently, eff_finalize = concurrently, finalize
    if eff_concurrently and await is_detach_pending(
        pool, parent, partition, search_path=search_path
    ):
        eff_concurrently, eff_finalize = False, True
    ddl = compile_detach_partition(
        parent,
        partition,
        concurrently=eff_concurrently,
        finalize=eff_finalize,
        search_path=search_path,
    )
    await pool._rust.execute_ddl(ddl)
    return ddl.sql
