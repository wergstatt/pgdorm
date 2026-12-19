"""Partition attach/detach helpers with `pg_inherits.inhdetachpending` FINALIZE auto-resume."""

from pgdorm.model import Table
from pgdorm.query import compile_detach_partition, func, resolve_partition_target, select
from pgdorm.runtime._pool._read_pool import ReadPool
from pgdorm.runtime._primitives import PgClass, PgInherits, PgNamespace


async def is_detach_pending(
    pool: ReadPool,
    parent: type[Table],
    partition: type[Table] | str,
    *,
    search_path: str | None,
) -> bool:
    """Return True when `pg_inherits.inhdetachpending` is set from an interrupted detach."""
    parent_schema = parent.__pg_schema__ or search_path
    part_schema, part_name = resolve_partition_target(partition, parent_schema)
    p_cls = PgClass.alias("p")
    p_ns = PgNamespace.alias("pn")
    c_cls = PgClass.alias("c")
    c_ns = PgNamespace.alias("cn")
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
        select(PgInherits)
        .join(p_cls, on=PgInherits.inhparent == p_cls.oid)
        .join(p_ns, on=p_cls.relnamespace == p_ns.oid)
        .join(c_cls, on=PgInherits.inhrelid == c_cls.oid)
        .join(c_ns, on=c_cls.relnamespace == c_ns.oid)
        .columns(PgInherits.inhdetachpending)
        .where(
            parent_ns_cond
            & part_ns_cond
            & (p_cls.relname == parent.__pg_table__)
            & (c_cls.relname == part_name)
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
