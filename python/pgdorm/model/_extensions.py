from collections.abc import Iterable

from pgdorm.model._table import AnyTable

# Extensions live once per database; pgdorm installs them here so dropping an app schema
# never takes an extension away from other schemas.
EXTENSION_SCHEMA = "public"


def _gist_needs_btree_gist(pg_type: str) -> bool:
    # Ranges and multiranges have native GiST operator classes; scalars need `btree_gist`.
    return not pg_type.lower().endswith("range")


def required_extensions(tables: Iterable[AnyTable]) -> tuple[str, ...]:
    """Extensions `tables` need (`btree_gist` for temporal keys, `pg_trgm` for trigram ops)."""
    exts: list[str] = []
    for tbl in tables:
        temporals = tbl.__pg_resolved_temporal__
        if temporals and "btree_gist" not in exts:
            types = {c.name: c.pg_type for c in tbl._to_ir_spec().columns}
            if any(_gist_needs_btree_gist(types[c]) for tc in temporals for c in tc.columns):
                exts.append("btree_gist")
        if "pg_trgm" not in exts and any(
            idx.opclass in ("gin_trgm_ops", "gist_trgm_ops") for idx in tbl.__pg_resolved_indexes__
        ):
            exts.append("pg_trgm")
    return tuple(exts)
