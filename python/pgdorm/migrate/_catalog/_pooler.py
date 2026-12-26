import re
from collections import defaultdict
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager

from pgdorm._compat import frozendict
from pgdorm._pgdorm import quote_ident
from pgdorm.enums import IndexOrder, PoolMode
from pgdorm.migrate._catalog._models_objects import ColumnSnapshot
from pgdorm.migrate._catalog._sql_norm import (
    balanced_outer_parens,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.model import PgValue, expr_slug
from pgdorm.query import ResultRow
from pgdorm.runtime import Pipeline, Pool, Transaction, TxOptions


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
_ORDER_TOKENS = frozenset({"asc", "desc", "nulls", "first", "last"})
_TRAILING_ORDER_SUFFIXES = (" nulls first", " nulls last", " desc", " asc")
_EXCLUDE_HEAD_RE = re.compile(
    r'^EXCLUDE\s+USING\s+("[^"]+"|[a-zA-Z_][a-zA-Z0-9_$]*)\s*\(',
    re.IGNORECASE,
)
_OPERATOR_WRAP_RE = re.compile(r"^OPERATOR\s*\((.+)\)$", re.IGNORECASE)
_WITH_SEP_RE = re.compile(r"\s+WITH\s+", re.IGNORECASE)
_WHERE_LEAD_RE = re.compile(r"^WHERE\s+", re.IGNORECASE)


def pooler_search_path(pool: Pool) -> dict[str, str]:
    """Transaction-local `search_path` matching direct mode on transaction poolers."""
    if pool.pool_mode is not PoolMode.TRANSACTION:
        return {}
    raw_schemas = pool._search_path_schemas
    parts = [quote_ident(s.strip()) for s in raw_schemas if s.strip()]
    if not parts:
        return {}
    if "public" not in parts:
        parts.append("public")
    return {"search_path": ",".join(parts)}


@asynccontextmanager
async def catalog_pipeline(conn: Pool | Transaction) -> AsyncGenerator[Pipeline]:
    """`conn.pipeline()` whose server-rendered catalog text matches direct mode on a pooler."""
    if isinstance(conn, Pool) and (pinned := pooler_search_path(conn)):
        async with (
            conn.transaction(TxOptions(local_settings=pinned)) as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            yield pipe
    else:
        async with conn.pipeline() as pipe:
            yield pipe


def decode_indoptions(raw_opts: list[int], nkey: int) -> tuple[IndexOrder, ...]:
    orders = tuple(
        (IndexOrder.DESC if o & 2 else IndexOrder.DESC_NULLS_LAST)
        if o & 1
        else (IndexOrder.ASC_NULLS_FIRST if o & 2 else IndexOrder.ASC)
        for o in raw_opts[:nkey]
    )
    return orders if any(orders) else ()


def parse_reloptions(raw: object) -> tuple[tuple[str, str], ...]:
    """Parse PostgreSQL `pg_class.reloptions` (`text[]`) into sorted `(key, value)` pairs."""
    if not raw or not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    pairs: list[tuple[str, str]] = []
    for item in raw:
        s = str(item)
        if "=" in s:  # pragma: no branch - PG reloptions are always key=value
            key, val = s.split("=", 1)
            pairs.append((key.strip().lower(), val.strip()))
    return tuple(sorted(pairs))


def _unquote_pg_ident(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def _normalize_exclude_op(raw_op: str) -> str:
    op = raw_op.strip()
    if m := _OPERATOR_WRAP_RE.match(op):
        inner = m.group(1).strip()
        return inner.rsplit(".", 1)[-1].strip()
    return op


def _find_matching_paren(s: str, open_pos: int) -> int:
    depth = 0
    quote = ""
    for i in range(open_pos, len(s)):
        ch = s[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1  # pragma: no cover - pg_get_constraintdef has balanced parens


def parse_exclude_condef(condef: str) -> tuple[str, tuple[tuple[str, str], ...], str | None]:
    """Parse `pg_get_constraintdef()` for an `EXCLUDE` constraint."""
    text = condef.strip()
    head = _EXCLUDE_HEAD_RE.match(text)
    if head is None:  # pragma: no cover - pg_get_constraintdef for contype='x' starts with EXCLUDE
        return "gist", (), None
    using = _unquote_pg_ident(head.group(1)).lower()
    open_pos = head.end() - 1
    close_pos = _find_matching_paren(text, open_pos)
    if close_pos < 0:  # pragma: no cover
        return using, (), None
    body = text[open_pos + 1 : close_pos]
    elements: list[tuple[str, str]] = []
    for raw_part in _split_top_level_commas(body):
        matches = list(_WITH_SEP_RE.finditer(raw_part))
        if not matches:  # pragma: no cover - PG EXCLUDE elements always include WITH <op>
            continue
        last = matches[-1]
        col = _unquote_pg_ident(raw_part[: last.start()])
        op = _normalize_exclude_op(raw_part[last.end() :])
        elements.append((col, op))
    tail = text[close_pos + 1 :].strip()
    where_sql = (
        normalize_sql_expr(_WHERE_LEAD_RE.sub("", tail)) if _WHERE_LEAD_RE.match(tail) else None
    )
    return using, tuple(elements), where_sql


def _split_top_level_commas(s: str) -> list[str]:
    parts: list[str] = []
    depth, start = 0, 0
    for i, ch in enumerate(s):
        if ch in "()":
            depth += 1 if ch == "(" else -1
        elif ch == "," and depth == 0:
            parts.append(s[start:i].strip())
            start = i + 1
    if tail := s[start:].strip():  # pragma: no branch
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


def _strip_expr_order_suffix(raw: str) -> str:
    s = raw.strip()
    while matched := next((suf for suf in _TRAILING_ORDER_SUFFIXES if s.lower().endswith(suf)), ""):
        s = s[: -len(matched)].rstrip()
    return s


_EXPR_NON_OPCLASS_PREV = frozenset(
    {"as", "and", "or", "is", "not", "collate", "then", "else", "when", "case", "cast", "null"}
)
_OPCLASS_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?$")


def _last_top_level_space(text: str) -> int:
    depth, quote, last_space = 0, "", -1
    for i, ch in enumerate(text):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "()":
            depth += 1 if ch == "(" else -1
        elif ch.isspace() and depth == 0:
            last_space = i
    return last_space


def _is_expr_opclass_split(head: str, tail: str) -> bool:
    return (
        bool(head)
        and _OPCLASS_TOKEN_RE.match(tail) is not None
        and tail.lower() not in _ORDER_TOKENS
        and (head[-1] in ")\"'_" or head[-1].isalnum())
        and head.rsplit(None, 1)[-1].lower() not in _EXPR_NON_OPCLASS_PREV
    )


def _extract_expr_and_opclass(raw_k: str) -> tuple[str, str, str | None]:
    expr_txt = _strip_expr_order_suffix(raw_k)
    opclass: str | None = None
    last_space = _last_top_level_space(expr_txt)
    if last_space > 0:
        head = expr_txt[:last_space].rstrip()
        tail = expr_txt[last_space + 1 :].strip()
        if _is_expr_opclass_split(head, tail):
            opclass = tail
            expr_txt = head
    if expr_txt.startswith("(") and expr_txt.endswith(")") and balanced_outer_parens(expr_txt):
        expr_txt = expr_txt[1:-1].strip()
    return expr_slug(expr_txt), expr_txt, opclass


def _extract_opclass(raw_k: str) -> str | None:
    tokens = raw_k.split()
    return tokens[1] if len(tokens) >= 2 and tokens[1].lower() not in _ORDER_TOKENS else None


def parse_indexdef_keys(
    indexdef: str, key_attnums: list[int], col_map: dict[int, str]
) -> tuple[tuple[str, ...], tuple[str | None, ...], tuple[str | None, ...]]:
    """Extract (columns, exprs, opclasses) from `pg_get_indexdef(...)`."""
    body = _extract_indexdef_body(indexdef)
    if body is None:  # pragma: no cover - defensive fallback
        return tuple(col_map[n] for n in key_attnums if n > 0 and n in col_map), (), ()
    raw_keys = _split_top_level_commas(body)
    cols: list[str] = []
    exprs: list[str | None] = []
    opclasses: list[str | None] = []
    for idx, attnum in enumerate(key_attnums):
        raw_k = raw_keys[idx] if idx < len(raw_keys) else ""
        if attnum == 0:
            slug, expr_txt, oc = _extract_expr_and_opclass(raw_k)
            cols.append(slug)
            exprs.append(expr_txt)
            opclasses.append(oc)
        elif attnum in col_map:  # pragma: no branch
            cols.append(col_map[attnum])
            exprs.append(None)
            opclasses.append(_extract_opclass(raw_k))
    return (
        tuple(cols),
        (tuple(exprs) if any(e is not None for e in exprs) else ()),
        (tuple(opclasses) if any(o is not None for o in opclasses) else ()),
    )


def format_col_type(raw_fmt: str, atttypid: int, user_type_nsp: Mapping[int, str]) -> str:
    fmt = normalize_pg_type(raw_fmt)
    nsp = user_type_nsp.get(atttypid)
    return f"{nsp}.{fmt}" if nsp is not None and "." not in fmt else fmt


def _format_collation(coll_name: object, coll_nsp: object) -> str | None:
    if coll_name is None:
        return None
    name = str(coll_name)
    nsp = str(coll_nsp) if coll_nsp is not None else "pg_catalog"
    if nsp == "pg_catalog" and name == "default":
        return None
    return name if nsp == "pg_catalog" else f"{nsp}.{name}"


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
            collation=_format_collation(row[10], row[11]) if len(row) > 11 else None,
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
