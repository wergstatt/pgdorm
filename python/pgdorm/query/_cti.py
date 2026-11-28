from typing import Any

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.query._statements import CurrvalRef, Insert, InsertSubtype, quote_ident
from pgdorm.schema import UNSET, CtiSubtypeInfo, Table


def cti_chain(cls: type[Table]) -> tuple[type[Table], list[tuple[type[Table], CtiSubtypeInfo]]]:
    """Return `(root_table, [(subtype, info), ...])` ordered root -> ... -> leaf."""
    subtypes: list[tuple[type[Table], CtiSubtypeInfo]] = []
    cur: type[Table] = cls
    while isinstance(cur.__pg_inheritance__, CtiSubtypeInfo):
        info = cur.__pg_inheritance__
        subtypes.append((cur, info))
        cur = info.parent
    subtypes.reverse()
    return cur, subtypes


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

    root, subtypes = cti_chain(cls)
    vals: list[Any] = []
    types: list[str] = []
    ctes: list[tuple[str, str]] = []
    owner_to_alias: dict[str, str] = {root.__pg_table__: "_pgdorm_cti_0"}

    root_schema = root.__pg_schema__ or search_path
    q_root = _qualify(root_schema, root.__pg_table__)
    root_ret_cols = ", ".join(quote_ident(n) for n in root.__pg_own_columns__)
    ins_cols: list[str] = []
    val_exprs: list[str] = []
    for name in root.__pg_own_columns__:
        c = root.__pg_columns__[name]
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
    ctes.append(
        (
            "_pgdorm_cti_0",
            f"INSERT INTO {q_root} ({', '.join(ins_cols)})\n"
            f"VALUES ({', '.join(val_exprs)})\n"
            f"RETURNING {root_ret_cols}",
        )
    )

    for idx, (step, info) in enumerate(subtypes, start=1):
        alias = f"_pgdorm_cti_{idx}"
        prev_alias = f"_pgdorm_cti_{idx - 1}"
        owner_to_alias[step.__pg_table__] = alias
        step_schema = step.__pg_schema__ or search_path
        q_table = _qualify(step_schema, step.__pg_table__)
        ret_cols = ", ".join(quote_ident(n) for n in step.__pg_own_columns__)
        pk_name = info.pk_name
        disc_name = info.disjoint.discriminator_col if info.disjoint is not None else None

        sub_cols = [quote_ident(pk_name)]
        sel_exprs = [quote_ident(pk_name)]
        if disc_name is not None:
            sub_cols.append(quote_ident(disc_name))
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
            sub_cols.append(quote_ident(c.name))
            sel_exprs.append(f"${len(vals)}")

        is_last = idx == len(subtypes)
        ret_clause = f"\nRETURNING {ret_cols}" if stmt._returning or not is_last else ""
        ins_sql = (
            f"INSERT INTO {q_table} ({', '.join(sub_cols)})\n"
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
        for idx, (_step, info) in enumerate(subtypes, start=1):
            join_lines.append(
                f"INNER JOIN {quote_ident(f'_pgdorm_cti_{idx}')} "
                f"USING ({quote_ident(info.pk_name)})"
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
    info = cls.__pg_inheritance__
    if not isinstance(info, CtiSubtypeInfo):  # pragma: no cover - guarded by pg.insert_subtype()
        raise ValueError(f"{cls.__name__} is not a joined=True CTI subtype")
    pk_name = info.pk_name

    schema = cls.__pg_schema__ or search_path
    q_sub = _qualify(schema, cls.__pg_table__)
    vals: list[Any] = []
    types: list[str] = []
    ins_cols: list[str] = []
    val_exprs: list[str] = []

    values_map = dict(stmt._values)
    if info.disjoint is not None and info.disjoint.discriminator_col not in values_map:
        values_map[info.disjoint.discriminator_col] = info.disjoint.variant

    for name in cls.__pg_own_columns__:
        c = cls.__pg_columns__[name]
        if c.generated is not None:
            continue
        if name in values_map and values_map[name] is not UNSET:
            val = values_map[name]
        elif c.default_factory is not None:
            val = c.default_factory()
        elif c.default is not UNSET:
            val = c.default
        elif c.identity or c.default_sql is not None or c.server_managed or c.nullable:
            continue
        else:
            raise TypeError(f"insert_subtype({cls.__name__}) missing required column: {name!r}")
        vals.append(val)
        types.append(c.pg_type)
        ins_cols.append(quote_ident(c.name))
        val_exprs.append(f"${len(vals)}")

    sub_ret = ", ".join(quote_ident(n) for n in cls.__pg_own_columns__)
    base_ins = f"INSERT INTO {q_sub} ({', '.join(ins_cols)})\nVALUES ({', '.join(val_exprs)})"

    if stmt._returning and stmt._hydrate_table:
        root, subtypes = cti_chain(cls)
        ancestors = [root, *(step for step, _ in subtypes[:-1])]
        owner_to_alias: dict[str, str] = {cls.__pg_table__: "_pgdorm_sub"}
        join_lines = ['FROM "_pgdorm_sub"']
        for anc in reversed(ancestors):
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
