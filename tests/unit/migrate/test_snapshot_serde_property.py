"""Property tests for schema snapshot JSON round-tripping and validation error paths."""

import json
from types import MappingProxyType
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import (
    GrantTargetKind,
    IndexMethod,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)

pytestmark = pytest.mark.unit

_IDENT = st.from_regex(r"[a-z][a-z0-9_]{0,12}", fullmatch=True)
_OPT_IDENT = st.one_of(st.none(), _IDENT)
_OPT_EXPR = st.one_of(st.none(), st.sampled_from(["0", "'a'", "true", "x > 0", "lower(code)"]))
_PG_TYPES = st.sampled_from(["integer", "bigint", "text", "boolean", "timestamptz", "uuid"])
_COLLATIONS = st.one_of(st.none(), st.sampled_from(["C", "POSIX", "und-x-icu"]))
_STR_PAIRS = st.lists(st.tuples(_IDENT, _IDENT), max_size=3).map(tuple)


def _col_st() -> st.SearchStrategy[pgdm.ColumnSnapshot]:
    return st.builds(
        pgdm.ColumnSnapshot,
        name=_IDENT,
        pg_type=_PG_TYPES,
        nullable=st.booleans(),
        primary_key=st.booleans(),
        identity=st.booleans(),
        default_sql=_OPT_EXPR,
        generated_expr=_OPT_EXPR,
        generated_stored=st.booleans(),
        not_null_constraint=_OPT_IDENT,
        not_null_validated=st.booleans(),
        server_managed=st.booleans(),
        collation=_COLLATIONS,
        comment=_OPT_IDENT,
    )


def _fk_st() -> st.SearchStrategy[pgdm.FkSnapshot]:
    return st.builds(
        pgdm.FkSnapshot,
        name=_IDENT,
        columns=st.lists(_IDENT, min_size=1, max_size=2).map(tuple),
        ref_schema=_OPT_IDENT,
        ref_table=_IDENT,
        ref_columns=st.lists(_IDENT, min_size=1, max_size=2).map(tuple),
        on_delete=st.one_of(st.none(), st.sampled_from(["CASCADE", "RESTRICT", "SET NULL"])),
        validated=st.booleans(),
        enforced=st.booleans(),
        deferrable=st.booleans(),
        initially_deferred=st.booleans(),
        period=st.booleans(),
    )


def _unique_st() -> st.SearchStrategy[pgdm.UniqueSnapshot]:
    return st.builds(
        pgdm.UniqueSnapshot,
        name=_IDENT,
        columns=st.lists(_IDENT, min_size=1, max_size=2).map(tuple),
        nulls_not_distinct=st.booleans(),
    )


def _check_st() -> st.SearchStrategy[pgdm.CheckSnapshot]:
    return st.builds(
        pgdm.CheckSnapshot,
        name=_IDENT,
        expr_sql=st.sampled_from(["x > 0", "code <> ''", "qty >= 0"]),
        validated=st.booleans(),
        enforced=st.booleans(),
    )


def _temporal_st() -> st.SearchStrategy[pgdm.TemporalSnapshot]:
    return st.builds(
        pgdm.TemporalSnapshot,
        name=_IDENT,
        columns=st.lists(_IDENT, min_size=1, max_size=2).map(tuple),
        range_column=_IDENT,
        is_primary_key=st.booleans(),
    )


def _exclude_st() -> st.SearchStrategy[pgdm.ExcludeSnapshot]:
    return st.builds(
        pgdm.ExcludeSnapshot,
        name=_IDENT,
        using=st.one_of(st.sampled_from(list(IndexMethod)), st.sampled_from(["spgist", "hnsw"])),
        elements=st.lists(st.tuples(_IDENT, st.sampled_from(["=", "&&"])), max_size=2).map(tuple),
        where_sql=_OPT_EXPR,
    )


@st.composite
def _index_st(draw: st.DrawFn) -> pgdm.IndexSnapshot:
    cols = tuple(draw(st.lists(_IDENT, min_size=1, max_size=2)))
    n = len(cols)
    orders = (
        tuple(draw(st.lists(st.sampled_from(list(IndexOrder)), min_size=n, max_size=n)))
        if draw(st.booleans())
        else ()
    )
    opclasses = (
        tuple(draw(st.lists(_OPT_IDENT, min_size=n, max_size=n))) if draw(st.booleans()) else ()
    )
    exprs = tuple(draw(st.lists(_OPT_EXPR, min_size=n, max_size=n))) if draw(st.booleans()) else ()
    return pgdm.IndexSnapshot(
        name=draw(_IDENT),
        columns=cols,
        unique=draw(st.booleans()),
        using=draw(st.one_of(st.sampled_from(list(IndexMethod)), st.sampled_from(["hnsw"]))),
        where_sql=draw(_OPT_EXPR),
        valid=draw(st.booleans()),
        nulls_not_distinct=draw(st.booleans()),
        column_orders=orders,
        opclasses=opclasses,
        exprs=exprs,
        include=tuple(draw(st.lists(_IDENT, max_size=2))),
        storage_params=draw(_STR_PAIRS),
    )


def _partition_st() -> st.SearchStrategy[pgdm.PartitionSnapshot]:
    return st.builds(
        pgdm.PartitionSnapshot,
        strategy=st.sampled_from(list(PartitionStrategy)),
        columns=st.lists(_IDENT, min_size=1, max_size=2).map(tuple),
    )


def _policy_st() -> st.SearchStrategy[pgdm.PolicySnapshot]:
    return st.builds(
        pgdm.PolicySnapshot,
        name=_IDENT,
        permissive=st.booleans(),
        cmd=st.sampled_from(list(PolicyCmd)),
        roles=st.lists(st.one_of(_IDENT, st.just("PUBLIC")), max_size=2).map(tuple),
        using_sql=_OPT_EXPR,
        with_check_sql=_OPT_EXPR,
    )


def _role_st() -> st.SearchStrategy[pgdm.RoleSnapshot]:
    return st.builds(
        pgdm.RoleSnapshot,
        name=_IDENT,
        members=st.lists(_IDENT, max_size=3).map(tuple),
    )


def _grant_st() -> st.SearchStrategy[pgdm.GrantSnapshot]:
    return st.builds(
        pgdm.GrantSnapshot,
        role=st.one_of(_IDENT, st.just("PUBLIC")),
        target_kind=st.sampled_from(list(GrantTargetKind)),
        schema=_IDENT,
        table=_OPT_IDENT,
        columns=st.lists(_IDENT, max_size=2).map(tuple),
        privileges=st.lists(st.sampled_from(list(Privilege)), max_size=3).map(tuple),
    )


def _table_st() -> st.SearchStrategy[pgdm.TableSnapshot]:
    return st.builds(
        pgdm.TableSnapshot,
        name=_IDENT,
        schema=_OPT_IDENT,
        columns=st.lists(_col_st(), max_size=3, unique_by=lambda c: c.name).map(tuple),
        primary_key_columns=st.lists(_IDENT, max_size=2).map(tuple),
        primary_key_name=_OPT_IDENT,
        foreign_keys=st.lists(_fk_st(), max_size=2, unique_by=lambda f: f.name).map(tuple),
        unique_constraints=st.lists(_unique_st(), max_size=2, unique_by=lambda u: u.name).map(
            tuple
        ),
        checks=st.lists(_check_st(), max_size=2, unique_by=lambda c: c.name).map(tuple),
        temporal_constraints=st.lists(_temporal_st(), max_size=1).map(tuple),
        excludes=st.lists(_exclude_st(), max_size=1).map(tuple),
        indexes=st.lists(_index_st(), max_size=2, unique_by=lambda i: i.name).map(tuple),
        partition_by=st.one_of(st.none(), _partition_st()),
        unlogged=st.booleans(),
        storage_params=_STR_PAIRS,
        type_seeds=_STR_PAIRS,
        comment=_OPT_IDENT,
        rls_enabled=st.booleans(),
        rls_forced=st.booleans(),
        policies=st.lists(_policy_st(), max_size=2, unique_by=lambda p: p.name).map(tuple),
        preserved_constraints=st.lists(_IDENT, max_size=2).map(tuple),
    )


@st.composite
def _schema_st(draw: st.DrawFn) -> pgdm.SchemaSnapshot:
    default_schema = draw(_IDENT)
    tbl_list = draw(
        st.lists(_table_st(), max_size=3, unique_by=lambda t: (t.schema or default_schema, t.name))
    )
    tables = {f"{t.schema}.{t.name}" if t.schema else t.name: t for t in tbl_list}
    return pgdm.SchemaSnapshot(
        schema=default_schema,
        schemas=tuple(draw(st.lists(_IDENT, max_size=2))),
        tables=tables,
        extensions=tuple(draw(st.lists(_IDENT, max_size=2))),
        roles=tuple(draw(st.lists(_role_st(), max_size=2, unique_by=lambda r: r.name))),
        grants=tuple(draw(st.lists(_grant_st(), max_size=2))),
    )


@settings(max_examples=50, deadline=None)
@given(snap=_schema_st())
def test_schema_snapshot_json_roundtrip_preserves_equality_and_hash(
    snap: pgdm.SchemaSnapshot,
) -> None:
    dumped = snap.to_dict()
    encoded = json.dumps(dumped, sort_keys=False)
    decoded = json.loads(encoded)
    reloaded = pgdm.SchemaSnapshot.from_dict(decoded)
    assert reloaded == snap
    assert json.dumps(reloaded.to_dict(), sort_keys=False) == encoded
    assert reloaded.canonical_hash() == snap.canonical_hash()


def test_snapshot_serde_edge_cases_and_non_dict_mappings() -> None:
    # Non-dict Mapping (MappingProxyType) validates cleanly
    proxy = MappingProxyType({"name": "id", "pg_type": "int4"})
    assert pgdm.ColumnSnapshot.from_dict(proxy) == pgdm.ColumnSnapshot(name="id", pg_type="int4")

    # Non-mapping top-level payload reports class-level MigrationError without trailing dot
    bad_root: Any = "not_a_mapping"
    with pytest.raises(pgdm.MigrationError, match=r"^Invalid ColumnSnapshot:"):
        pgdm.ColumnSnapshot.from_dict(bad_root)

    # Enum & index validators reject non-string invalid types with MigrationError + field path
    with pytest.raises(pgdm.MigrationError, match=r"IndexSnapshot\.using"):
        pgdm.IndexSnapshot.from_dict({"name": "ix", "columns": ["a"], "using": "   "})
    with pytest.raises(pgdm.MigrationError, match=r"IndexSnapshot\.column_orders\.0"):
        pgdm.IndexSnapshot.from_dict({"name": "ix", "columns": ["a"], "column_orders": [123]})
    with pytest.raises(pgdm.MigrationError, match=r"PartitionSnapshot\.strategy"):
        pgdm.PartitionSnapshot.from_dict({"strategy": 123, "columns": ["a"]})
    with pytest.raises(pgdm.MigrationError, match=r"PolicySnapshot\.cmd"):
        pgdm.PolicySnapshot.from_dict({"name": "p", "cmd": 123})

    # PolicySnapshot instances pass through validate_policy_entry unchanged
    pol = pgdm.PolicySnapshot(name="p_direct", cmd=PolicyCmd.SELECT)
    raw_tbl: dict[str, Any] = {"name": "t", "policies": [pol]}
    tbl = pgdm.TableSnapshot.from_dict(raw_tbl)
    assert tbl.policies == (pol,)

    # Enum instances pass through enum_validator unchanged
    part = pgdm.PartitionSnapshot.from_dict(
        {"strategy": PartitionStrategy.LIST, "columns": ["kind"]}
    )
    assert part.strategy is PartitionStrategy.LIST
