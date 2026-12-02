from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog._pg_catalog import PgClass, PgDepend, PgNamespace, PgRewrite
from pgdorm.model import JsonValue, PgValue
from pgdorm.query import ResultRow, Select, select

_SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")


@dataclass(frozen=True, kw_only=True, slots=True)
class ViewDependencySnapshot:
    view_schema: str
    view_name: str
    is_materialized: bool
    table_name: str
    column_name: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ViewDependencySnapshot:
        col = data.get("column_name")
        return cls(
            view_schema=str(data["view_schema"]),
            view_name=str(data["view_name"]),
            is_materialized=bool(data["is_materialized"]),
            table_name=str(data["table_name"]),
            column_name=None if col is None else str(col),
        )


def _as_int(v: PgValue) -> int:
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    raise TypeError(f"Expected integer catalog value, got {v!r}")  # pragma: no cover


def build_view_deps_query(table_oids: Sequence[int]) -> Select[ResultRow]:
    """Build a typed `pg_catalog` query for views/matviews depending on `table_oids`."""
    view_cls = PgClass.alias("view_cls")
    view_nsp = PgNamespace.alias("view_nsp")
    return (
        select(PgDepend)
        .columns(
            view_nsp.nspname,
            view_cls.relname,
            view_cls.relkind,
            PgDepend.refobjid,
            PgDepend.refobjsubid,
        )
        .join(PgRewrite)
        .join(view_cls, via=PgRewrite.ev_class)
        .join(view_nsp, via=view_cls.relnamespace)
        .where(
            PgDepend.refobjid.in_any(list(table_oids))
            & (PgDepend.deptype == "n")
            & view_cls.relkind.in_any(["v", "m"])
            & ~view_nsp.nspname.in_any(list(_SYSTEM_SCHEMAS))
        )
    )


def parse_view_deps(
    rows: Sequence[ResultRow],
    rel_name_by_oid: Mapping[int, tuple[str, str]],
    attname_by_rel: Mapping[int, Mapping[int, str]],
) -> tuple[ViewDependencySnapshot, ...]:
    """Decode `build_view_deps_query` rows into sorted, deduplicated `ViewDependencySnapshot`s."""
    seen: set[ViewDependencySnapshot] = set()
    for v_schema_r, v_name_r, relkind_r, ref_oid_r, ref_subid_r in rows:
        ref_oid = _as_int(ref_oid_r)
        subid = _as_int(ref_subid_r)
        col_name = attname_by_rel[ref_oid].get(subid) if subid > 0 else None
        seen.add(
            ViewDependencySnapshot(
                view_schema=str(v_schema_r),
                view_name=str(v_name_r),
                is_materialized=(str(relkind_r) == "m"),
                table_name=rel_name_by_oid[ref_oid][1],
                column_name=col_name,
            )
        )
    return tuple(
        sorted(
            seen,
            key=lambda d: (d.view_schema, d.view_name, d.table_name, d.column_name or ""),
        )
    )
