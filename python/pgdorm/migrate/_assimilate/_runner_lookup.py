from collections.abc import Mapping
from uuid import UUID

from pgdorm.migrate._assimilate._adoption import AdoptionMap
from pgdorm.migrate._assimilate._audit import TypeTableCandidate
from pgdorm.migrate._catalog import SchemaSnapshot, normalize_pg_type
from pgdorm.model import BigInt, Col, Int2, Int4, Table, col
from pgdorm.query import select
from pgdorm.runtime import Pool


async def fetch_type_table_rows(
    pool: Pool,
    schema: str,
    table_name: str,
    pk_col_name: str,
    pk_pg_type: str,
    code_col_name: str,
) -> tuple[tuple[str, str], ...]:
    """Read `(pk, code)` rows from a legacy lookup table via a dynamic read-only `Table`."""
    norm_pk = normalize_pg_type(pk_pg_type)
    pk_ann: object = {
        "smallint": Col[Int2],
        "integer": Col[Int4],
        "bigint": Col[BigInt],
        "uuid": Col[UUID],
    }.get(norm_pk, Col[str])

    ns: dict[str, object] = {
        "__annotations__": {pk_col_name: pk_ann, code_col_name: Col[str]},
        pk_col_name: col(),
        code_col_name: col(),
    }
    dyn_cls: type[Table] = type(
        "_LegacyLookupProbe",
        (Table,),
        ns,
        read_only=True,
        schema=schema,
    )
    dyn_cls.__pg_table__ = table_name
    pk_desc = dyn_cls.__pg_columns__[pk_col_name]
    code_desc = dyn_cls.__pg_columns__[code_col_name]
    rows = await pool.all(select(dyn_cls).columns(pk_desc, code_desc).order_by(pk_desc.asc()))
    return tuple((str(r[0]), str(r[1])) for r in rows)


async def collect_type_table_rows(
    pool: Pool,
    target_schema: str,
    live: SchemaSnapshot,
    eff_adoption: AdoptionMap,
    cand_by_table: Mapping[str, TypeTableCandidate],
) -> dict[str, tuple[tuple[str, str], ...]]:
    tt_rows: dict[str, tuple[tuple[str, str], ...]] = {}
    for src, mapping in eff_adoption.tables.items():
        if not mapping.as_type_table or src not in live.tables:
            continue
        tbl = live.tables[src]
        pk_cols = [c for c in tbl.columns if c.primary_key]
        if len(pk_cols) != 1:
            continue
        code_col = (
            cand_by_table[src].code_column
            if src in cand_by_table
            else next(
                (
                    c.name
                    for c in tbl.columns
                    if not c.primary_key
                    and normalize_pg_type(c.pg_type).startswith(("text", "character varying"))
                ),
                None,
            )
        )
        if code_col is not None:
            tt_rows[src] = await fetch_type_table_rows(
                pool, target_schema, src, pk_cols[0].name, pk_cols[0].pg_type, code_col
            )
    return tt_rows
