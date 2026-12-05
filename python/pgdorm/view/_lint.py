from collections.abc import Sequence

from pgdorm.enums import JoinKind
from pgdorm.model import ColBase, SchemaLintError, Table
from pgdorm.query import AllTableCols, Select, SelectedCols, SelectedExprs

_PG_TYPE_ALIASES: frozendict[str, str] = frozendict(
    {
        "int2": "smallint",
        "int4": "integer",
        "int8": "bigint",
        "float4": "real",
        "float8": "double precision",
        "bool": "boolean",
        "varchar": "character varying",
        "timestamptz": "timestamp with time zone",
        "decimal": "numeric",
    }
)


def _normalize_pg_type(raw: str) -> str:
    lowered = " ".join(raw.strip().lower().split())
    base = lowered.split("(", 1)[0].strip()
    return _PG_TYPE_ALIASES.get(base, base)


def _table_map_for_select(query: Select[object]) -> tuple[dict[str, type[Table]], set[str]]:
    tables: dict[str, type[Table]] = {}
    nullable_aliases: set[str] = set()
    src = query._source
    if hasattr(src, "table"):
        tbl: type[Table] = getattr(src, "table", Table)
        alias = str(getattr(src, "alias", None) or tbl.__pg_table__)
        tables[alias] = tbl
        tables[tbl.__pg_table__] = tbl
    for join in query._joins:
        target = join.target
        if hasattr(target, "table"):
            jtbl: type[Table] = getattr(target, "table", Table)
            jalias = str(getattr(target, "alias", None) or jtbl.__pg_table__)
            tables[jalias] = jtbl
            tables[jtbl.__pg_table__] = jtbl
            if join.kind in (JoinKind.LEFT, JoinKind.FULL):
                nullable_aliases.add(jalias)
                nullable_aliases.add(jtbl.__pg_table__)
    return tables, nullable_aliases


def _lookup_col_info(
    tables: dict[str, type[Table]],
    nullable_aliases: set[str],
    qual: str | None,
    col_name: str,
) -> tuple[str | None, bool | None]:
    if qual is not None and qual in tables and (col := tables[qual].__pg_columns__.get(col_name)):
        return col.pg_type, col.nullable or (qual in nullable_aliases)
    for alias, tbl in tables.items():
        col = tbl.__pg_columns__.get(col_name)
        if col is not None:
            return col.pg_type, col.nullable or (alias in nullable_aliases)
    return None, None


def extract_projection(
    cls_name: str,
    query: Select[object],
) -> tuple[tuple[str, str | None, bool | None], ...]:
    """Return `(name, pg_type, nullable)` for every projected column of `query`."""
    proj = query._projection
    tables, nullable_aliases = _table_map_for_select(query)
    if isinstance(proj, AllTableCols):
        src = query._source
        if not hasattr(src, "table"):
            raise SchemaLintError(
                f"View {cls_name!r}: __query__() must project explicit columns or a Table."
            )
        tbl: type[Table] = getattr(src, "table", Table)
        return tuple(
            (
                tbl.__pg_columns__[n].name,
                tbl.__pg_columns__[n].pg_type,
                tbl.__pg_columns__[n].nullable,
            )
            for n in tbl.__pg_column_order__
        )
    if isinstance(proj, SelectedCols):
        out: list[tuple[str, str | None, bool | None]] = []
        for idx, (qual, name) in enumerate(proj.cols):
            pg_t, nullable = _lookup_col_info(tables, nullable_aliases, qual, name)
            explicit_t = proj.pg_types[idx] if idx < len(proj.pg_types) else None
            out.append((name, explicit_t or pg_t, nullable))
        return tuple(out)
    assert isinstance(proj, SelectedExprs)
    out = []
    for idx, (col_name, pg_t) in enumerate(proj.meta):
        if not col_name:
            raise SchemaLintError(
                f"View {cls_name!r}: projected expression at position {idx} has no column name; "
                "use .alias('<name>')."
            )
        src_t, nullable = _lookup_col_info(tables, nullable_aliases, None, col_name)
        out.append((col_name, pg_t or src_t, nullable))
    return tuple(out)


def lint_view_projection(
    cls_name: str,
    declared: Sequence[ColBase],
    query: Select[object],
) -> None:
    """Verify declared `Col[...]` fields match `query`'s projection."""
    projected = extract_projection(cls_name, query)
    decl_names = [c.name for c in declared]
    proj_names = [p[0] for p in projected]
    if decl_names != proj_names:
        raise SchemaLintError(
            f"View {cls_name!r}: declared columns {decl_names} do not match "
            f"__query__() projection {proj_names}."
        )
    for col, (proj_name, proj_type, proj_nullable) in zip(declared, projected, strict=True):
        if proj_type is not None and _normalize_pg_type(col.pg_type) != _normalize_pg_type(
            proj_type
        ):
            raise SchemaLintError(
                f"View {cls_name!r}.{proj_name}: declared type {col.pg_type!r} does not match "
                f"projected type {proj_type!r}."
            )
        if proj_nullable is not None and col.nullable != proj_nullable:
            raise SchemaLintError(
                f"View {cls_name!r}.{proj_name}: declared nullable={col.nullable} does not match "
                f"projected nullable={proj_nullable}."
            )
