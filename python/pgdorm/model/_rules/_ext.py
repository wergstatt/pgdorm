"""Required PostgreSQL extension collection across tables and registries."""

from collections.abc import Iterable

from pgdorm.enums import IndexMethod
from pgdorm.model._expr import Extension, SchemaLintError, is_range_pg_type
from pgdorm.model._fields import ColBase
from pgdorm.model._rules._fk_lint import merge_extensions
from pgdorm.model._rules._ir import ResolvedIndex


def _table_needs_btree_gist(tbl: object, cols: dict[str, ColBase]) -> bool:
    for tc in getattr(tbl, "__pg_resolved_temporal__", ()):
        if any(not is_range_pg_type(cols[c].pg_type) for c in tc.columns if c in cols):
            return True
    for ex in getattr(tbl, "__pg_resolved_excludes__", ()):
        if str(ex.using).lower() == "gist" and any(
            op == "=" and cname in cols and not is_range_pg_type(cols[cname].pg_type)
            for cname, op in ex.elements
        ):
            return True
    return False


def _flatten_table_args(tables: tuple[object, ...]) -> list[object]:
    flat: list[object] = []
    for item in tables:
        if isinstance(item, type):
            flat.append(item)
        elif hasattr(item, "tables"):
            tbls = getattr(item, "tables", ())
            if isinstance(tbls, Iterable):
                flat.extend(tbls)
        elif isinstance(item, Iterable):
            flat.extend(item)
        else:
            flat.append(item)
    return flat


def required_extension_specs(*tables: object) -> tuple[Extension, ...]:
    """Collect and deduplicate all `Extension` requirements implied by `tables`."""
    exts: list[Extension] = []
    for tbl in _flatten_table_args(tables):
        exts.extend(getattr(tbl, "__pg_extensions__", ()))
        cols: dict[str, ColBase] = getattr(tbl, "__pg_columns__", {})
        for ix in getattr(tbl, "__pg_resolved_indexes__", ()):
            if any(oc and "trgm" in oc for oc in ix.opclasses):
                exts.append(Extension("pg_trgm"))
        if _table_needs_btree_gist(tbl, cols):
            exts.append(Extension("btree_gist"))
    return merge_extensions(exts)


def required_extensions(*tables: object) -> tuple[str, ...]:
    """Return ordered unique PostgreSQL extension names required by `tables`."""
    return tuple(ext.name for ext in required_extension_specs(*tables))


def finalize_partition_and_pk(
    cls: type[object],
    cols: dict[str, ColBase],
    col_order: list[str],
    part_cols: tuple[str, ...],
) -> None:
    if not part_cols:
        if any(cols[c].partition_key for c in col_order):
            raise SchemaLintError(
                f"{cls.__name__}: pg.partition_key() requires a PartitionBy or ExternalPartition "
                "constraint in __constraints__()."
            )
        cls.__pg_pk_order__ = tuple(c for c in col_order if cols[c].primary_key)  # ty: ignore[missing-attribute]
        return
    tbl_name = str(getattr(cls, "__pg_table__", ""))
    bad = [c for c in part_cols if not cols[c].partition_key]
    if bad:
        if any(cols[c].primary_key for c in bad):
            raise SchemaLintError(
                f"{cls.__name__}: partition key column(s) {bad} must use pg.partition_key() "
                "instead of bare pg.pk()."
            )
        raise SchemaLintError(
            f"Partitioned table {cls.__name__} must declare primary key "
            f"({tbl_name}_id, {', '.join(part_cols)}) using pg.partition_key()."
        )
    non_part_pks = [c for c in col_order if cols[c].primary_key and not cols[c].partition_key]
    cls.__pg_pk_order__ = (*non_part_pks, *part_cols)  # ty: ignore[missing-attribute]


def format_index_details(ix: ResolvedIndex) -> str:
    parts = [f"columns=({', '.join(ix.columns)})", f"using={ix.using}"]
    if ix.opclasses:
        parts.append(f"opclasses={ix.opclasses!r}")
    if ix.include:
        parts.append(f"include=({', '.join(ix.include)})")
    if ix.where_sql:
        parts.append(f"where={ix.where_sql!r}")
    return ", ".join(parts)


def check_duplicate_names(
    cls: type[object],
    con_names: Iterable[str],
    indexes: Iterable[ResolvedIndex],
) -> None:
    seen_con: set[str] = set()
    for name in con_names:
        if name in seen_con:
            raise SchemaLintError(f"{cls.__name__}: Duplicate constraint name '{name}'.")
        seen_con.add(name)
    seen_ix: set[str] = set()
    for ix in indexes:
        if ix.name in seen_ix:
            raise SchemaLintError(
                f"{cls.__name__}: Duplicate index name '{ix.name}' ({format_index_details(ix)})."
            )
        seen_ix.add(ix.name)


def inline_index_using(col: ColBase) -> IndexMethod:
    if col.pg_type == "jsonb":
        return IndexMethod.GIN
    if col.pg_type in ("point", "box", "custom:point", "custom:box"):
        return IndexMethod.GIST
    return IndexMethod.BTREE


__all__ = [
    "check_duplicate_names",
    "finalize_partition_and_pk",
    "format_index_details",
    "inline_index_using",
    "required_extension_specs",
    "required_extensions",
]
