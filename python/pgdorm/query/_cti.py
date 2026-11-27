from typing import Any

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.query._statements import CurrvalRef, Insert, InsertSubtype, quote_ident
from pgdorm.schema import Table


def cti_chain(cls: type[Table]) -> list[type[Table]]:
    """Return Class-Table Inheritance lineage ordered root -> ... -> leaf."""
    chain: list[type[Table]] = []
    cur: type[Table] | None = cls
    while cur is not None:
        chain.append(cur)
        cur = cur.__pg_cti_parent__
    chain.reverse()
    return chain


def _qualify(schema: str | None, table: str) -> str:
    return f"{quote_ident(schema)}.{quote_ident(table)}" if schema else quote_ident(table)


def _format_returning_select(
    cls: type[Table],
    stmt_returning: tuple[Any, ...],
    owner_to_alias: dict[str, str],
) -> str:
    parts: list[str] = []
    for ref in stmt_returning:
        if ref.kind != "col":
            raise ValueError(f"CTI insert does not support RETURNING {ref.kind.upper()}()")
        col = cls.__pg_columns__[ref.column]
        alias = owner_to_alias[col.owner.__pg_table__]
        parts.append(f"{quote_ident(alias)}.{quote_ident(col.name)}")
    if len(parts) > 3:
        return "SELECT\n  " + ",\n  ".join(parts)
    return "SELECT " + ", ".join(parts)


def compile_cti_insert(
    stmt: Insert[Any, Any],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    """Compile a 1-RTT atomic multi-table CTI INSERT via PostgreSQL writable CTEs."""
    cls = stmt._table
    inst = stmt._instance
    if inst is None:
        raise ValueError("Insert statement has no .values(...) attached")
    if stmt._on_conflict is not None:
        raise ValueError("ON CONFLICT is not supported on multi-table CTI inserts")

    chain = cti_chain(cls)
    vals: list[Any] = []
    types: list[str] = []
    ctes: list[tuple[str, str]] = []
    owner_to_alias: dict[str, str] = {}

    for idx, step in enumerate(chain):
        alias = f"_pgdorm_cti_{idx}"
        owner_to_alias[step.__pg_table__] = alias
        step_schema = step.__pg_schema__ or search_path
        q_table = _qualify(step_schema, step.__pg_table__)
        ret_cols = ", ".join(quote_ident(n) for n in step.__pg_own_columns__)

        if idx == 0:
            ins_cols: list[str] = []
            val_exprs: list[str] = []
            for name in step.__pg_own_columns__:
                c = step.__pg_columns__[name]
                if c.generated is not None:
                    continue
                val = getattr(inst, c.slot_name)
                if isinstance(val, CurrvalRef):
                    ref_schema = val.table.__pg_schema__ or search_path
                    rel = _qualify(ref_schema, val.table.__pg_table__)
                    ins_cols.append(quote_ident(c.name))
                    val_exprs.append(f"currval(pg_get_serial_sequence('{rel}', '{val.column}'))")
                    continue
                if val is None and (c.identity or c.default_sql is not None or c.server_managed):
                    continue
                vals.append(val)
                types.append(c.pg_type)
                ins_cols.append(quote_ident(c.name))
                val_exprs.append(f"${len(vals)}")
            ins_sql = (
                f"INSERT INTO {q_table} ({', '.join(ins_cols)})\n"
                f"VALUES ({', '.join(val_exprs)})\n"
                f"RETURNING {ret_cols}"
            )
            ctes.append((alias, ins_sql))
        else:
            prev_alias = f"_pgdorm_cti_{idx - 1}"
            pk_name = step.__pg_cti_pk__
            assert pk_name is not None
            parent = step.__pg_cti_parent__
            assert parent is not None
            disc_name = parent.__pg_discriminator_col__ if step.__pg_variant__ is not None else None

            ins_cols = [quote_ident(pk_name)]
            sel_exprs = [quote_ident(pk_name)]
            if disc_name is not None:
                ins_cols.append(quote_ident(disc_name))
                sel_exprs.append(quote_ident(disc_name))
            for name in step.__pg_own_columns__:
                if name in (pk_name, disc_name):
                    continue
                c = step.__pg_columns__[name]
                if c.generated is not None:
                    continue
                val = getattr(inst, c.slot_name)
                if val is None and (c.identity or c.default_sql is not None or c.server_managed):
                    continue
                vals.append(val)
                types.append(c.pg_type)
                ins_cols.append(quote_ident(c.name))
                sel_exprs.append(f"${len(vals)}")

            is_last = idx == len(chain) - 1
            ret_clause = f"\nRETURNING {ret_cols}" if stmt._returning or not is_last else ""
            ins_sql = (
                f"INSERT INTO {q_table} ({', '.join(ins_cols)})\n"
                f"SELECT {', '.join(sel_exprs)}\n"
                f"FROM {quote_ident(prev_alias)}{ret_clause}"
            )
            ctes.append((alias, ins_sql))

    if stmt._returning:
        cte_parts = [
            f"{quote_ident(a)} AS (\n  " + s.replace("\n", "\n  ") + "\n)" for a, s in ctes
        ]
        select_clause = _format_returning_select(cls, stmt._returning, owner_to_alias)
        join_lines = [f"FROM {quote_ident('_pgdorm_cti_0')}"]
        for idx in range(1, len(chain)):
            pk_name = chain[idx].__pg_cti_pk__
            assert pk_name is not None
            join_lines.append(
                f"INNER JOIN {quote_ident(f'_pgdorm_cti_{idx}')} USING ({quote_ident(pk_name)})"
            )
        sql = "WITH " + ", ".join(cte_parts) + "\n" + select_clause + "\n" + "\n".join(join_lines)
    else:
        cte_parts = [
            f"{quote_ident(a)} AS (\n  " + s.replace("\n", "\n  ") + "\n)" for a, s in ctes[:-1]
        ]
        sql = "WITH " + ", ".join(cte_parts) + "\n" + ctes[-1][1]

    if stmt._tag:
        sql = f"{sql}\n/* op:{stmt._tag.replace('*/', '')} */"
    return RustCompiledQuery.compile_raw(sql, vals, types, cache_prepared=True)


def compile_insert_subtype(
    stmt: InsertSubtype[Any, Any],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    """Attach/promote an existing parent row into a CTI subtype table in 1 RTT."""
    cls = stmt._table
    parent = cls.__pg_cti_parent__
    pk_name = cls.__pg_cti_pk__
    if parent is None or pk_name is None:  # pragma: no cover - guarded by pg.insert_subtype()
        raise ValueError(f"{cls.__name__} is not a joined=True CTI subtype")

    schema = cls.__pg_schema__ or search_path
    q_sub = _qualify(schema, cls.__pg_table__)
    vals: list[Any] = []
    types: list[str] = []
    ins_cols: list[str] = []
    val_exprs: list[str] = []

    values_map = dict(stmt._values)
    disc_name = parent.__pg_discriminator_col__ if cls.__pg_variant__ is not None else None
    if disc_name is not None and disc_name not in values_map:
        values_map[disc_name] = cls.__pg_variant__

    for name in cls.__pg_own_columns__:
        c = cls.__pg_columns__[name]
        if c.generated is not None:
            continue
        if name in values_map:
            vals.append(values_map[name])
            types.append(c.pg_type)
            ins_cols.append(quote_ident(c.name))
            val_exprs.append(f"${len(vals)}")
        elif c.default_sql is not None:
            continue
        else:
            raise TypeError(f"insert_subtype({cls.__name__}) missing required column: {name!r}")

    sub_ret = ", ".join(quote_ident(n) for n in cls.__pg_own_columns__)
    base_ins = f"INSERT INTO {q_sub} ({', '.join(ins_cols)})\nVALUES ({', '.join(val_exprs)})"

    if stmt._returning and stmt._hydrate_table:
        chain = cti_chain(cls)
        owner_to_alias: dict[str, str] = {cls.__pg_table__: "_pgdorm_sub"}
        join_lines = ['FROM "_pgdorm_sub"']
        for anc in reversed(chain[:-1]):
            anc_schema = anc.__pg_schema__ or search_path
            owner_to_alias[anc.__pg_table__] = anc.__pg_table__
            join_lines.append(
                f"INNER JOIN {_qualify(anc_schema, anc.__pg_table__)} "
                f"USING ({quote_ident(pk_name)})"
            )
        select_clause = _format_returning_select(cls, stmt._returning, owner_to_alias)
        cte_body = (base_ins + f"\nRETURNING {sub_ret}").replace("\n", "\n  ")
        sql = f'WITH "_pgdorm_sub" AS (\n  {cte_body}\n)\n{select_clause}\n' + "\n".join(join_lines)
    elif stmt._returning:
        ret_items = ", ".join(quote_ident(r.column) for r in stmt._returning)
        sql = f"{base_ins}\nRETURNING {ret_items}"
    else:
        sql = base_ins

    if stmt._tag:
        sql = f"{sql}\n/* op:{stmt._tag.replace('*/', '')} */"
    return RustCompiledQuery.compile_raw(sql, vals, types, cache_prepared=True)
