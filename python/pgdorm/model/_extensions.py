from collections.abc import Iterable

from pgdorm.model._table import Table

# Extensions live once per database; pgdorm installs them here so dropping an app schema
# never takes an extension away from other schemas.
EXTENSION_SCHEMA = "public"


def _gist_needs_btree_gist(pg_type: str) -> bool:
    # Ranges and multiranges have native GiST operator classes; scalars need `btree_gist`.
    return not pg_type.lower().endswith("range")


def required_extensions(tables: Iterable[type[Table]]) -> tuple[str, ...]:
    """Extensions `tables` need: `btree_gist` when a WITHOUT OVERLAPS key has a scalar column."""
    for tbl in tables:
        temporals = tbl.__pg_resolved_temporal__
        if not temporals:
            continue
        types = {c.name: c.pg_type for c in tbl._to_ir_spec().columns}
        if any(_gist_needs_btree_gist(types[c]) for tc in temporals for c in tc.columns):
            return ("btree_gist",)
    return ()
