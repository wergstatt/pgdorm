from dataclasses import replace

from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.migrate._catalog._from_pg import strip_check_wrapper
from pgdorm.migrate._catalog._models import SchemaSnapshot, TableSnapshot, normalize_sql_expr
from pgdorm.migrate._catalog._pg_catalog import PgAttrdef, PgAttribute, PgClass, PgConstraint
from pgdorm.migrate._catalog._pooler import as_int, pooler_search_path
from pgdorm.query import func, select
from pgdorm.runtime import Pool


class _RollbackScratch(Exception):
    pass


def _scratch_ddl(scratch_name: str, tbl: TableSnapshot) -> RustCompiledDdl:
    col_specs = [
        (
            c.name,
            c.pg_type,
            c.nullable,
            c.identity,
            c.default_sql,
            c.generated_expr,
            c.generated_stored,
        )
        for c in tbl.columns
    ]
    chk_specs = [(chk.name, chk.expr_sql) for chk in tbl.checks]
    return RustCompiledDdl.create_temp_scratch(scratch_name, col_specs, chk_specs)


async def canonicalize_snapshot_with_pg(pool: Pool, desired: SchemaSnapshot) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated expressions on the server in a rolled-back temp tx."""
    targets = [
        tbl
        for tbl in desired.tables.values()
        if tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
    ]
    if not targets:
        return desired

    scratch_to_orig = {f"_pgdorm_canon_{idx}": tbl.name for idx, tbl in enumerate(targets)}
    canon_defs: dict[tuple[str, str], str] = {}
    canon_checks: dict[tuple[str, str], str] = {}
    # Three round trips in total: all scratch DDL, all catalog reads (joined by relname, so they
    # need no oids from a previous read), and the ROLLBACK that discards the scratch tables.
    try:
        async with pool.transaction(local_settings=pooler_search_path(pool)) as tx:
            await tx._rust.execute_pipeline(
                [
                    ddl_as_query(_scratch_ddl(scratch, tbl))
                    for scratch, tbl in zip(scratch_to_orig, targets, strict=True)
                ],
                commit=False,
            )
            scratch_rel = (PgClass.relnamespace == func("pg_catalog.pg_my_temp_schema")) & (
                PgClass.relname.in_any(list(scratch_to_orig))
            )
            async with tx.pipeline() as pipe:
                attrs = pipe.add(
                    select(PgAttribute)
                    .join(PgClass)
                    .columns(PgClass.relname, PgAttribute.attnum, PgAttribute.attname)
                    .where(scratch_rel & (PgAttribute.attnum > 0))
                    .allow_seq_scan(reason="catalog lookup of freshly created temp tables")
                )
                defaults = pipe.add(
                    select(PgAttrdef)
                    .join(PgClass)
                    .columns(
                        PgClass.relname,
                        PgAttrdef.adnum,
                        func("pg_catalog.pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
                    )
                    .where(scratch_rel)
                    .allow_seq_scan(reason="catalog lookup of freshly created temp tables")
                )
                checks = pipe.add(
                    select(PgConstraint)
                    .join(PgClass)
                    .columns(
                        PgClass.relname,
                        PgConstraint.conname,
                        func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
                    )
                    .where(scratch_rel & (PgConstraint.contype == "c"))
                    .allow_seq_scan(reason="catalog lookup of freshly created temp tables")
                )
            attname = {(str(rel), as_int(num)): str(name) for rel, num, name in attrs.all()}
            for rel, num, expr in defaults.all():
                norm = normalize_sql_expr(str(expr))
                if norm is not None:  # pragma: no branch
                    cname = attname[(str(rel), as_int(num))]
                    canon_defs[(scratch_to_orig[str(rel)], cname)] = norm
            for rel, conname, condef in checks.all():
                tname = scratch_to_orig[str(rel)]
                canon_checks[(tname, str(conname))] = strip_check_wrapper(str(condef))
            raise _RollbackScratch
    except _RollbackScratch:
        pass

    new_tables: dict[str, TableSnapshot] = {}
    for tname, tbl in desired.tables.items():
        new_cols = tuple(
            replace(
                c,
                default_sql=canon_defs.get((tname, c.name), c.default_sql)
                if (c.default_sql is not None and not c.identity and c.generated_expr is None)
                else c.default_sql,
                generated_expr=canon_defs.get((tname, c.name), c.generated_expr)
                if c.generated_expr is not None
                else None,
            )
            for c in tbl.columns
        )
        new_checks = tuple(
            replace(chk, expr_sql=canon_checks.get((tname, chk.name), chk.expr_sql))
            for chk in tbl.checks
        )
        new_tables[tname] = replace(tbl, columns=new_cols, checks=new_checks)
    return replace(desired, tables=new_tables)
