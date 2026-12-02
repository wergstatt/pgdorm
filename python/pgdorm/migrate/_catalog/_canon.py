import re
from dataclasses import replace

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog._from_pg import as_int, strip_check_wrapper
from pgdorm.migrate._catalog._models import SchemaSnapshot, TableSnapshot, normalize_sql_expr
from pgdorm.migrate._catalog._pg_catalog import PgAttrdef, PgAttribute, PgClass, PgConstraint
from pgdorm.migrate._catalog._pooler import pooler_search_path
from pgdorm.query import func, select
from pgdorm.runtime import Pool, Transaction

_FALSE = False
_CANON_NEXTVAL_RE = re.compile(
    r"^\s*nextval\(\s*'((?:[^']|'')+)'(?:::regclass)?\s*\)\s*$", re.IGNORECASE
)
_CANON_IDENT_RE = re.compile(r'"((?:[^"]|"")+)"|([^".\s]+)')


async def _ensure_canon_sequences(tx: Transaction, tbl: TableSnapshot, default_schema: str) -> None:
    for col in tbl.columns:
        if col.default_sql is None:
            continue
        m = _CANON_NEXTVAL_RE.match(col.default_sql)
        if m is None:
            continue
        raw = m.group(1).replace("''", "'").strip()
        parts = [q.replace('""', '"') if q else u for q, u in _CANON_IDENT_RE.findall(raw)]
        seq_schema, seq_name = (
            (parts[0], parts[1]) if len(parts) == 2 else (tbl.schema or default_schema, parts[0])
        )
        await tx._execute_ddl(
            RustCompiledDdl.create_sequence(
                seq_schema, seq_name, data_type="bigint", if_not_exists=True
            )
        )


class _RollbackScratch(Exception):
    pass


async def canonicalize_snapshot_with_pg(pool: Pool, desired: SchemaSnapshot) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated expressions via PG 18 inside a rolled-back temp tx."""
    targets = [
        tbl
        for tbl in desired.tables.values()
        if tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
    ]
    if not targets:
        return desired

    scratch_to_orig: dict[str, str] = {}
    canon_defs: dict[tuple[str, str], str] = {}
    canon_checks: dict[tuple[str, str], str] = {}
    try:
        async with pool.transaction(local_settings=pooler_search_path(pool)) as tx:
            for idx, tbl in enumerate(targets):
                await _ensure_canon_sequences(tx, tbl, desired.schema)
                scratch_name = f"_pgdorm_canon_{idx}"
                scratch_to_orig[scratch_name] = tbl.name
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
                ddl = RustCompiledDdl.create_temp_scratch(scratch_name, col_specs, chk_specs)
                await tx._execute_ddl(ddl)

            scratch_names = list(scratch_to_orig)
            rels = await tx.all(
                select(PgClass).where(
                    (PgClass.relnamespace == func("pg_catalog.pg_my_temp_schema"))
                    & PgClass.relname.in_any(scratch_names)
                )
            )
            oid_to_orig = {r.oid: scratch_to_orig[r.relname] for r in rels}
            rel_oids = list(oid_to_orig)
            if rel_oids:  # pragma: no branch - scratch tables were just created
                attr_rows = await tx.all(
                    select(PgAttribute)
                    .columns(PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attname)
                    .where(
                        PgAttribute.attrelid.in_any(rel_oids)
                        & (PgAttribute.attnum > 0)
                        & (PgAttribute.attisdropped == _FALSE)
                    )
                )
                attname = {(r, n): name for r, n, name in attr_rows}
                def_rows = await tx.all(
                    select(PgAttrdef)
                    .columns(
                        PgAttrdef.adrelid,
                        PgAttrdef.adnum,
                        func("pg_catalog.pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
                    )
                    .where(PgAttrdef.adrelid.in_any(rel_oids))
                )
                for r_raw, n_raw, expr in def_rows:
                    tname = oid_to_orig[as_int(r_raw)]
                    cname = attname[(as_int(r_raw), as_int(n_raw))]
                    norm = normalize_sql_expr(str(expr))
                    if norm is not None:  # pragma: no branch
                        canon_defs[(tname, cname)] = norm

                chk_rows = await tx.all(
                    select(PgConstraint)
                    .columns(
                        PgConstraint.conrelid,
                        PgConstraint.conname,
                        func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
                    )
                    .where(PgConstraint.conrelid.in_any(rel_oids) & (PgConstraint.contype == "c"))
                )
                for r_raw, conname, condef in chk_rows:
                    tname = oid_to_orig[as_int(r_raw)]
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
    return SchemaSnapshot(schema=desired.schema, tables=new_tables)
