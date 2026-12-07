import hashlib
from collections import defaultdict
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager

from pgdorm._pgdorm import quote_ident
from pgdorm.enums import PoolMode
from pgdorm.migrate._catalog._models import (
    ColumnSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.model import PgValue
from pgdorm.query import ResultRow
from pgdorm.runtime import Pipeline, Pool, Transaction


def as_int(v: PgValue) -> int:
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    raise TypeError(f"Expected integer catalog value, got {v!r}")  # pragma: no cover


def as_int_list(v: PgValue) -> list[int]:
    raw: PgValue = v or ()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [as_int(n) for n in raw]
    raise TypeError(f"Expected integer sequence catalog value, got {v!r}")  # pragma: no cover


_FK_ACTIONS = frozendict({"r": "RESTRICT", "c": "CASCADE", "d": "SET DEFAULT"})


def pooler_search_path(pool: Pool) -> dict[str, str]:
    """Transaction-local `search_path` making a transaction-pooled `Pool` resolve like a direct one.

    Poolers reject the `-c search_path="<schema>",public` startup option direct pools send, so the
    server keeps `"$user", public`: unqualified names in `<schema>` stop resolving, and
    `format_type()` / `pg_get_*def()` schema-qualify them (an enum renders as `t_x.mood`).
    """
    if pool.pool_mode is PoolMode.TRANSACTION and pool._search_path:
        return {"search_path": '"' + pool._search_path.replace('"', '""') + '",public'}
    return {}


@asynccontextmanager
async def catalog_pipeline(conn: Pool | Transaction) -> AsyncGenerator[Pipeline]:
    """`conn.pipeline()` whose server-rendered catalog text matches direct mode on a pooler.

    The pinned `search_path` rides one fused BEGIN + set_config + reads + COMMIT flush (0 extra
    RTTs).
    """
    if isinstance(conn, Pool) and (pinned := pooler_search_path(conn)):
        async with conn.transaction(local_settings=pinned) as tx, tx.pipeline(commit=True) as pipe:
            yield pipe
    else:
        async with conn.pipeline() as pipe:
            yield pipe


def decode_indoptions(raw_opts: list[int], nkey: int) -> tuple[str, ...]:
    orders = tuple(
        ("DESC" if o & 2 else "DESC NULLS LAST") if o & 1 else ("ASC NULLS FIRST" if o & 2 else "")
        for o in raw_opts[:nkey]
    )
    return orders if any(orders) else ()


_MANAGED_INDEX_METHODS: frozenset[str] = frozenset({"btree", "gin", "gist", "brin", "hash"})
_ORDER_TOKENS: frozenset[str] = frozenset({"asc", "desc", "nulls", "first", "last"})


def unmanaged_index_reason(
    am_str: str, key_attnums: list[int], natts: int, nkey: int
) -> str | None:
    _ = key_attnums
    if am_str not in _MANAGED_INDEX_METHODS:  # pragma: no cover - rare custom AM
        return f"non_btree:{am_str}"
    return "include_columns" if natts > nkey else None


def _split_top_level_commas(s: str) -> list[str]:
    parts: list[str] = []
    depth, start = 0, 0
    for i, ch in enumerate(s):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(s[start:i].strip())
            start = i + 1
    tail = s[start:].strip()
    if tail:  # pragma: no branch
        parts.append(tail)
    return parts


def _extract_indexdef_body(indexdef: str) -> str | None:
    using_pos = indexdef.find(" USING ")
    open_pos = indexdef.find("(", using_pos) if using_pos >= 0 else -1
    if open_pos < 0:  # pragma: no cover - pg_get_indexdef always has USING (...)
        return None
    depth = 0
    for i in range(open_pos, len(indexdef)):
        depth += (indexdef[i] == "(") - (indexdef[i] == ")")
        if depth == 0:
            return indexdef[open_pos + 1 : i]
    return None  # pragma: no cover - pg_get_indexdef has balanced parens


_TRAILING_ORDER_SUFFIXES: tuple[str, ...] = (
    " nulls first",
    " nulls last",
    " desc",
    " asc",
)


def _strip_expr_order_suffix(raw: str) -> str:
    s = raw.strip()
    while True:
        low = s.lower()
        matched = next((suf for suf in _TRAILING_ORDER_SUFFIXES if low.endswith(suf)), None)
        if matched is None:
            return s
        s = s[: -len(matched)].rstrip()


def _has_balanced_outer_parens(s: str) -> bool:
    if not (s.startswith("(") and s.endswith(")")):
        return False
    depth = 0
    for i, ch in enumerate(s):
        depth += (ch == "(") - (ch == ")")
        if depth == 0 and i < len(s) - 1:  # pragma: no cover - pg_get_indexdef wraps compound exprs
            return False
    return depth == 0


def _parse_expr_key(raw_k: str) -> tuple[str, str]:
    expr_txt = _strip_expr_order_suffix(raw_k)
    if _has_balanced_outer_parens(expr_txt):  # pragma: no branch
        expr_txt = expr_txt[1:-1].strip()
    slug = f"expr_{hashlib.blake2b(expr_txt.encode(), digest_size=4).hexdigest()}"
    return slug, expr_txt


def _extract_opclass(raw_k: str) -> str | None:
    tokens = raw_k.split()
    return tokens[1] if len(tokens) >= 2 and tokens[1].lower() not in _ORDER_TOKENS else None


def parse_indexdef_keys(
    indexdef: str, key_attnums: list[int], col_map: dict[int, str]
) -> tuple[tuple[str, ...], tuple[str | None, ...], str | None]:
    """Extract (columns, exprs, opclass) from `pg_get_indexdef(...)`."""
    body = _extract_indexdef_body(indexdef)
    if body is None:  # pragma: no cover - defensive fallback
        return tuple(col_map[n] for n in key_attnums if n > 0 and n in col_map), (), None
    raw_keys = _split_top_level_commas(body)
    cols: list[str] = []
    exprs: list[str | None] = []
    opclass: str | None = None
    for idx, attnum in enumerate(key_attnums):
        raw_k = raw_keys[idx] if idx < len(raw_keys) else ""
        if attnum == 0:
            slug, expr_txt = _parse_expr_key(raw_k)
            cols.append(slug)
            exprs.append(expr_txt)
        elif attnum in col_map:  # pragma: no branch
            cols.append(col_map[attnum])
            exprs.append(None)
            opclass = opclass or _extract_opclass(raw_k)
    return tuple(cols), (tuple(exprs) if any(e is not None for e in exprs) else ()), opclass


def format_attr_pg_type(raw_type: str, attndims: int) -> str:  # pragma: no cover
    norm = normalize_pg_type(raw_type)
    return f"{norm}{'[]' * (attndims - 1)}" if attndims >= 2 and norm.endswith("[]") else norm


def extract_comments(
    tbl_rows: Sequence[ResultRow], sc_rows: Sequence[ResultRow]
) -> tuple[dict[int, str | None], str | None]:
    tbl_comments = {as_int(r[0]): (str(r[1]) if r[1] is not None else None) for r in tbl_rows}
    sc = str(sc_rows[0][0]) if sc_rows and sc_rows[0][0] is not None else None
    return tbl_comments, sc


def format_col_type(raw_fmt: str, atttypid: int, user_type_nsp: Mapping[int, str]) -> str:
    fmt = normalize_pg_type(raw_fmt)
    nsp = user_type_nsp.get(atttypid)
    if nsp is not None and "." not in fmt:
        return f"{nsp}.{fmt}"
    return fmt


def build_table_columns(
    relid: int,
    attr_rows: Sequence[ResultRow],
    def_map: dict[tuple[int, int], str],
    pk_nums: set[int],
    nn_by_col: dict[tuple[int, int], tuple[str, bool]],
    user_type_nsp: Mapping[int, str],
) -> tuple[ColumnSnapshot, ...]:
    def _fmt(norm: str, nd: int) -> str:
        return f"{norm}{'[]' * (nd - 1)}" if nd >= 2 and norm.endswith("[]") else norm

    return tuple(
        ColumnSnapshot(
            name=str(row[2]),
            pg_type=_fmt(
                format_col_type(str(row[3]), as_int(row[7]), user_type_nsp), as_int(row[8])
            ),
            nullable=not bool(row[4]),
            not_null_constraint=nn_info[0] if nn_info else None,
            not_null_validated=nn_info[1] if nn_info else True,
            primary_key=attnum_i in pk_nums,
            identity=is_id,
            default_sql=normalize_sql_expr(expr_raw) if (not is_gen and not is_id) else None,
            generated_expr=normalize_sql_expr(expr_raw) if is_gen else None,
            generated_stored=(row[6] == "s"),
            comment=str(row[9]) if len(row) > 9 and row[9] is not None else None,
        )
        for row in attr_rows
        for attnum_i, is_id, is_gen in ((as_int(row[1]), bool(row[5]), bool(row[6])),)
        for expr_raw, nn_info in (
            (def_map.get((relid, attnum_i)), nn_by_col.get((relid, attnum_i))),
        )
    )


def decode_confdeltype(
    code: str, setnull_attnums: Sequence[int] | None, col_by_attnum: dict[int, str]
) -> str | None:
    if code == "n":
        if not setnull_attnums:
            return "SET NULL"
        names = ", ".join(
            quote_ident(col_by_attnum[n]) for n in setnull_attnums if n in col_by_attnum
        )
        return f"SET NULL ({names})"
    return _FK_ACTIONS.get(code)


type IndexedConstraints = tuple[
    dict[int, tuple[int, ...]],
    dict[int, str],
    dict[tuple[int, int], tuple[str, bool]],
    dict[int, list[ResultRow]],
    set[int],
]


def index_constraints(con_rows: Sequence[ResultRow]) -> IndexedConstraints:
    pk_order: dict[int, tuple[int, ...]] = {}
    pk_name_by_rel: dict[int, str] = {}
    nn_by_col: dict[tuple[int, int], tuple[str, bool]] = {}
    cons_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    con_idx_oids: set[int] = set()
    for row in con_rows:
        relid, conname, contype = as_int(row[0]), str(row[1]), str(row[2])
        conkey, conindid = as_int_list(row[4]), as_int(row[9])
        if conindid > 0:
            con_idx_oids.add(conindid)
        if contype == "p":
            pk_order[relid], pk_name_by_rel[relid] = tuple(conkey), conname
        elif contype == "n" and len(conkey) == 1:
            nn_by_col[(relid, conkey[0])] = (conname, bool(row[3]))
        cons_by_rel[relid].append(row)
    return pk_order, pk_name_by_rel, nn_by_col, cons_by_rel, con_idx_oids
