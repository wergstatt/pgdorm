"""Pooler search-path helpers and `pg_get_indexdef` expression/opclass extraction."""

import re
from typing import Protocol, overload, runtime_checkable

from pgdorm.migrate._catalog._norm_types import next_quoted_end
from pgdorm.migrate._catalog._types import HasEngineProto


@runtime_checkable
class _HasSearchPath(Protocol):
    @property
    def search_path(self) -> object: ...


@runtime_checkable
class _HasSearchPathSql(Protocol):
    @property
    def search_path_sql(self) -> object: ...


_OPCLASS_IDENT_RE = re.compile(
    r'^(?:(?:"[^"]+"|[a-z_][a-z0-9_]*)\.)?(?:"[^"]+"|[a-z_][a-z0-9_]*)$',
    re.IGNORECASE,
)
_SQL_KEYWORDS_NOT_OPCLASS: frozenset[str] = frozenset(
    {"and", "asc", "collate", "desc", "first", "last", "nulls", "or"}
)
_INFIX_TAIL_WORDS: frozenset[str] = frozenset(
    {"and", "or", "not", "is", "in", "like", "ilike", "collate"}
)
_TRAILING_ORDER_RE = re.compile(
    r"\s+(?:ASC|DESC)(?:\s+NULLS\s+(?:FIRST|LAST))?$|\s+NULLS\s+(?:FIRST|LAST)$",
    re.IGNORECASE,
)


def _quote_sp_ident(ident: str) -> str:
    clean = ident.strip().strip('"')
    if re.fullmatch(r"[a-z_][a-z0-9_]*", clean):
        return clean
    return '"' + clean.replace('"', '""') + '"'


def _clean_sp_token(token: str) -> str:
    return token.strip().strip('"').strip()


def _extract_pool_sp_parts(pool: object) -> list[str]:
    raw_sp: object = pool.search_path if isinstance(pool, _HasSearchPath) else None
    if (
        not raw_sp
        and isinstance(pool, HasEngineProto)
        and isinstance(pool._engine, _HasSearchPathSql)
    ):
        raw_sp = pool._engine.search_path_sql
    if isinstance(raw_sp, str):
        return [c for p in raw_sp.split(",") if (c := _clean_sp_token(p))]
    if isinstance(raw_sp, (list, tuple)):
        return [c for p in raw_sp if (c := _clean_sp_token(str(p)))]
    return []


def _dedupe_schemas(items: tuple[str, ...]) -> list[str]:
    seen: list[str] = []
    for item in items:
        clean = _clean_sp_token(item)
        if clean and clean not in seen:
            seen.append(clean)
    return seen


@overload
def pooler_search_path(schema_or_pool: str, *, extra_schemas: tuple[str, ...] = ()) -> str: ...


@overload
def pooler_search_path(
    schema_or_pool: object, *, extra_schemas: tuple[str, ...] = ()
) -> dict[str, str]: ...


def pooler_search_path(
    schema_or_pool: object, *, extra_schemas: tuple[str, ...] = ()
) -> dict[str, str] | str:
    """Build a deterministic pooler-safe search_path dict (for a Pool) or string (for a schema)."""
    if not isinstance(schema_or_pool, str):
        parts = [*_extract_pool_sp_parts(schema_or_pool), *extra_schemas]
        if not parts:
            return {}
        seen = _dedupe_schemas((*parts, "public"))
        return {"search_path": ",".join(_quote_sp_ident(s) for s in seen)}
    seen_s = _dedupe_schemas((schema_or_pool, *extra_schemas, "public"))
    return ", ".join(seen_s)


def _find_top_level_space_split(expr: str) -> tuple[str, str] | None:
    """Split `expr` at the last top-level whitespace outside parens and quotes."""
    depth = 0
    last_space = -1
    i = 0
    n = len(expr)
    while i < n:
        q_end = next_quoted_end(expr, i)
        if q_end is not None:
            i = q_end
            continue
        ch = expr[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch.isspace() and depth == 0:
            last_space = i
        i += 1
    if last_space <= 0:
        return None
    left, right = expr[:last_space].rstrip(), expr[last_space:].lstrip()
    return (left, right) if left and right else None


_SIMPLE_COL_IDENT_RE = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_$]*|"(?:[^"]|"")+")$')


def _extract_expr_and_opclass(elem: str) -> tuple[str, bool, str | None]:
    """Extract `(expr_text, is_expr, opclass)` from a single `pg_get_indexdef` key element."""
    cleaned = _TRAILING_ORDER_RE.sub("", elem.strip()).strip()
    opclass: str | None = None
    split = _find_top_level_space_split(cleaned)
    if split is not None:
        left, right = split
        bare_right = right.split(".")[-1].strip('"').lower()
        left_tail = left.split()[-1].lower()
        if (
            _OPCLASS_IDENT_RE.match(right)
            and bare_right not in _SQL_KEYWORDS_NOT_OPCLASS
            and not right.startswith("'")
            and left_tail not in _INFIX_TAIL_WORDS
        ):
            cleaned = left
            opclass = right
    return cleaned, _SIMPLE_COL_IDENT_RE.match(cleaned) is None, opclass
