import dataclasses
from collections.abc import Callable
from datetime import date
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Network,
)
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.enums import IndexMethod, IndexOrder, OnCommit, OnDelete, UniqueNulls
from pgdorm.model import (
    Box,
    Point,
    auto_ck_ident,
    auto_ex_ident,
    auto_ix_ident,
    auto_temporal_ident,
    dump_json,
    resolve_constraints,
    resolve_pg_type,
)
from tests.test_support.dorm import DoorEvent, Dormitory, Region, SecurityDeskLog
from tests.test_support.external_fk_fixtures import AuthUser, ExternalOrder, ExternalOrderTemp
from tests.test_support.model_fixtures import (
    CUSTOM_GIST,
    GEO_OVERLAP,
    PGVECTOR,
    POSTGIS,
    TIMESCALEDB,
    MemberProfile,
    Polygon4326,
    ProfilePrefs,
    RangeOnlySlot,
    ScheduleBooking,
    ScheduleSlot,
    Vec8,
    VectorDoc,
)


def test_index_sort_orders_from_static_helpers_and_cols() -> None:
    ix_mixed = pgd.Index(Dormitory.region_id, pgd.Index.desc(Dormitory.opened_on))
    ix_nulls = pgd.Index(
        pgd.Index.asc(Dormitory.region_id, nulls_first=True),
        pgd.Index.desc(Dormitory.city_tax, nulls_last=True),
    )
    ix_desc = pgd.Index(pgd.Index.desc(Dormitory.opened_on))
    ix_asc = pgd.Index(pgd.Index.asc(Dormitory.region_id))
    ix_col_oc = pgd.Index(
        pgd.Index.col(Dormitory.code, opclass="varchar_pattern_ops"),
        include=(Dormitory.name,),
    )
    ix_expr_oc = pgd.Index(
        pgd.Index.col(pgd.func("lower", Dormitory.name), opclass="gin_trgm_ops"),
        using=pgd.enums.IndexMethod.GIN,
    )

    assert ix_mixed.col_refs[0] is Dormitory.region_id
    assert len(ix_mixed.col_refs) == 2
    assert len(ix_nulls.col_refs) == 2
    assert len(ix_desc.col_refs) == 1
    assert len(ix_asc.col_refs) == 1
    assert ix_col_oc.include_refs == (Dormitory.name,)
    assert len(ix_expr_oc.col_refs) == 1


def test_index_rejects_query_order_spec_invalid_items_and_bad_include() -> None:
    with pytest.raises(pgd.SchemaLintError, match="does not accept OrderSpec"):

        class OrderSpecIndex(pgd.Table, schema="public"):
            order_spec_index_id: pgd.Col[int] = pgd.pk()
            recorded_at: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.recorded_at.desc()),)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="expects a Col descriptor or Expr"):
        pgd.Index.col("nope")  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"include=.*expects a sequence"):
        pgd.Index(Dormitory.region_id, include=Dormitory.name)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"include=.*must be Col descriptors"):
        pgd.Index(
            Dormitory.region_id,
            include=(pgd.func("lower", Dormitory.name),),  # ty: ignore[invalid-argument-type]
        )

    with pytest.raises(pgd.SchemaLintError, match="overlaps with index key"):

        class OverlapIncludeIndex(pgd.Table, schema="public"):
            overlap_include_index_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.code, include=(cls.code,)),)

    with pytest.raises(pgd.SchemaLintError, match="duplicate include column"):

        class DupIncludeIndex(pgd.Table, schema="public"):
            dup_include_index_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()
            label: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.code, include=(cls.label, cls.label)),)

    with pytest.raises(pgd.SchemaLintError, match="does not belong"):

        class ForeignIncludeIndex(pgd.Table, schema="public"):
            foreign_include_index_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.code, include=(Dormitory.name,)),)

    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):

        class BadMetric(pgd.Table, schema="public"):
            bad_metric_id: pgd.Col[int] = pgd.pk()
            recorded_at: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.Index(
                        pgd.Index.desc(cls.recorded_at, nulls_first=True, nulls_last=True),
                    ),
                )


def test_auto_ix_ident_opclasses_and_method_non_collision() -> None:
    base = auto_ix_ident("guest", ("last_name",))
    assert base == auto_ix_ident("guest", ("last_name",), using="btree", opclasses=())
    assert base == auto_ix_ident("guest", ("last_name",), using="BTREE", opclasses=(None, ""))
    assert base == auto_ix_ident("guest", ("last_name",), using="  ", opclasses=("  ",))

    pat_ops = auto_ix_ident("guest", ("last_name",), opclasses=("varchar_pattern_ops",))
    pat_trail = auto_ix_ident("guest", ("last_name",), opclasses=("varchar_pattern_ops", None))
    pat_second = auto_ix_ident("guest", ("last_name",), opclasses=(None, "varchar_pattern_ops"))
    gist_ix = auto_ix_ident("guest", ("last_name",), using=pgd.enums.IndexMethod.GIST)
    gin_trgm = auto_ix_ident(
        "guest",
        ("last_name",),
        using=pgd.enums.IndexMethod.GIN,
        opclasses=("gin_trgm_ops",),
    )
    assert pat_ops == pat_trail
    assert len({base, pat_ops, pat_second, gist_ix, gin_trgm}) == 5
    for ident in (base, pat_ops, pat_second, gist_ix, gin_trgm):
        assert ident.startswith("ix__guest__last_name__")
        assert len(ident) == len("ix__guest__last_name__") + 6
        assert ident[-6:].isascii()
        assert ident[-6:].islower()

    long_ix = auto_ix_ident(
        "very_long_dormitory_reservation_schedule",
        ("primary_elephant_guest_id", "assigned_room_category_type_id"),
    )
    assert len(long_ix.encode()) <= 63
    assert "___" in long_ix
    assert long_ix[-6:].isascii()
    assert long_ix[-6:].islower()

    with pytest.raises(
        pgd.SchemaLintError,
        match=r"Duplicate index name.*columns=\(code\).*using=btree",
    ):

        class DupIdxTable(pgd.Table, schema="public"):
            dup_idx_table_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.Index(
                        pgd.Index.col(cls.code, opclass="varchar_pattern_ops"),
                        include=(cls.dup_idx_table_id,),
                    ),
                    pgd.Index(
                        pgd.Index.col(cls.code, opclass="varchar_pattern_ops"),
                        include=(cls.dup_idx_table_id,),
                    ),
                )


def test_collate_annotation_auto_ex_ident_and_unlogged_external_partition() -> None:
    from pgdorm.model import Collate, auto_ex_ident, required_extension_specs
    from tests.test_support.model_fixtures import CollatedEntry

    ir = CollatedEntry._to_ir_spec()
    by_name = {c.name: c for c in ir.columns}
    assert by_name["label"].collation == "C"
    assert by_name["icu_label"].collation == '"en-US-x-icu"'
    assert by_name["icu_label"].pg_type == "varchar(32)"
    assert by_name["alt_label"].collation == "pg_catalog.C"
    assert CollatedEntry.label.collation == "C"
    assert any(ext.name == "pg_trgm" for ext in required_extension_specs((CollatedEntry,)))

    with pytest.raises(TypeError, match="Collate name must be a str"):
        Collate(123)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL collation"):
        Collate("C\0bad")
    with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL collation"):
        Collate("en-US-x-icu")

    ex_id = auto_ex_ident("booking", "GIST", [("room_id", "="), ("during", "&&")], "active")
    assert ex_id == auto_ex_ident("booking", "gist", [("room_id", "="), ("during", "&&")], "active")
    assert ex_id.startswith("ex__booking__")
    assert len(ex_id.encode("utf-8")) <= 63

    with pytest.raises(pgd.SchemaLintError, match=r"unlogged=True.*ExternalPartition") as exc_info:

        class UnloggedExtPart(pgd.Table, schema="public", unlogged=True):
            unlogged_ext_part_id: pgd.Col[int] = pgd.pk()
            ts: pgd.Col[str] = pgd.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.ExternalPartition(pgd.Extension("timescaledb"), cls.ts),)

    assert "PartitionBy" not in str(exc_info.value)


def test_cidr_inet_column_resolution_and_network_ops() -> None:
    r_cidr = resolve_pg_type(pgd.Col[pgd.Cidr], col_origin=pgd.Col)
    assert (r_cidr.pg_type, r_cidr.nullable) == ("cidr", False)
    r_cidr_opt = resolve_pg_type(pgd.Col[pgd.Cidr | None], col_origin=pgd.Col)
    assert (r_cidr_opt.pg_type, r_cidr_opt.nullable) == ("cidr", True)
    r_inet = resolve_pg_type(pgd.Col[pgd.Inet], col_origin=pgd.Col)
    assert (r_inet.pg_type, r_inet.nullable) == ("inet", False)
    r_inet_opt = resolve_pg_type(pgd.Col[pgd.Inet | None], col_origin=pgd.Col)
    assert (r_inet_opt.pg_type, r_inet_opt.nullable) == ("inet", True)
    r_v4_net = resolve_pg_type(pgd.Col[IPv4Network], col_origin=pgd.Col)
    assert r_v4_net.pg_type == "cidr"
    r_v6_net = resolve_pg_type(pgd.Col[IPv6Network], col_origin=pgd.Col)
    assert r_v6_net.pg_type == "cidr"
    r_arr = resolve_pg_type(pgd.Col[list[pgd.Cidr]], col_origin=pgd.Col)
    assert (r_arr.pg_type, r_arr.array_dims) == ("cidr[]", 1)

    with pytest.raises(TypeError, match="Unsupported union"):
        resolve_pg_type(pgd.Col[int | str], col_origin=pgd.Col)

    assert dump_json({"net": IPv4Network("10.0.0.0/8")}) == '{"net": "10.0.0.0/8"}'

    net = IPv4Network("10.0.0.0/8")
    host = IPv4Address("10.1.2.3")
    q = pgd.select_expr(
        pgd.lit(host, pg_type="inet").inet_contained_by(net),
        pgd.lit(host, pg_type="inet").inet_contained_by_or_eq(net),
        pgd.lit(net, pg_type="cidr").inet_contains(host),
        pgd.lit(net, pg_type="cidr").inet_contains_or_eq(net),
    )
    sql = pgd.compile(q).sql
    assert " << " in sql
    assert " <<= " in sql
    assert " >> " in sql
    assert " >>= " in sql


@pytest.mark.parametrize(
    ("col_name", "ref_schema", "ref_table", "ref_col", "auto_index", "expected_auto_where"),
    [
        pytest.param("auth_user_id", "auth", "auth_user", "id", True, None, id="non_null_full"),
        pytest.param(
            "owner_auth_user_id",
            "auth",
            "auth_user",
            "id",
            True,
            "owner_auth_user_id IS NOT NULL",
            id="nullable_partial",
        ),
        pytest.param(
            "approver_auth_user_code",
            "auth",
            "auth_user",
            "code",
            False,
            "NONE",
            id="auto_index_disabled",
        ),
        pytest.param(
            "legacy_customer_id",
            "legacy",
            "legacy_customer",
            "legacy_customer_id",
            True,
            "COVERED_BY_COMPOSITE_INDEX",
            id="covered_by_composite_index",
        ),
        pytest.param(
            "unique_auth_user_id",
            "auth",
            "auth_user",
            "id",
            True,
            "NONE",
            id="covered_by_inline_unique",
        ),
        pytest.param(
            "uq_auth_user_id",
            "auth",
            "auth_user",
            "id",
            True,
            "NONE",
            id="covered_by_table_unique",
        ),
        pytest.param(
            "partial_auth_user_id",
            "auth",
            "auth_user",
            "id",
            True,
            None,
            id="partial_index_does_not_suppress_auto_index",
        ),
        pytest.param(
            "explicit_partial_auth_user_id",
            "auth",
            "auth_user",
            "id",
            True,
            "explicit_partial_auth_user_id IS NOT NULL",
            id="explicit_matching_partial_deduplicated",
        ),
    ],
)
def test_logical_fk_metadata_and_auto_index_matrix(
    col_name: str,
    ref_schema: str,
    ref_table: str,
    ref_col: str,
    auto_index: bool,
    expected_auto_where: str | None,
) -> None:
    lfk = next(fk for fk in ExternalOrder.__pg_logical_fks__ if fk.columns == (col_name,))
    assert lfk.name is None
    assert lfk.ref_schema == ref_schema
    assert lfk.ref_table == ref_table
    assert lfk.ref_columns == (ref_col,)
    assert lfk.on_delete is OnDelete.NO_ACTION
    assert lfk.auto_index is auto_index

    single_col_indexes = [
        ix for ix in ExternalOrder.__pg_resolved_indexes__ if ix.columns == (col_name,)
    ]
    if expected_auto_where == "NONE":
        assert single_col_indexes == []
    elif expected_auto_where == "COVERED_BY_COMPOSITE_INDEX":
        assert single_col_indexes == []
        assert any(
            ix.columns == (col_name, "created_code") for ix in ExternalOrder.__pg_resolved_indexes__
        )
    elif col_name == "partial_auth_user_id":
        # Existing partial index (notes <> '') plus full btree auto-index (where_sql is None).
        assert len(single_col_indexes) == 2
        assert any(ix.where_sql is None for ix in single_col_indexes)
        assert any(ix.where_sql is not None for ix in single_col_indexes)
    else:
        assert len(single_col_indexes) == 1
        ix = single_col_indexes[0]
        if col_name == "explicit_partial_auth_user_id":
            assert ix.where_sql is not None
        else:
            assert ix.where_sql == expected_auto_where
            assert ix.name == auto_ix_ident("external_order", (col_name,), where_sql=ix.where_sql)

    assert len(ExternalOrderTemp.__pg_resolved_indexes__) == 1
    assert ExternalOrderTemp.__pg_resolved_indexes__[0].columns == ("user_id",)
    assert ExternalOrderTemp.__pg_resolved_indexes__[0].where_sql is None


def test_resolved_index_temporal_exclude_and_extension_invariants() -> None:
    # VectorDoc: custom IndexAccessMethod, opclasses, partial where, storage_params, deduped exts
    assert len(VectorDoc.__pg_resolved_indexes__) == 1
    vec_ix = VectorDoc.__pg_resolved_indexes__[0]
    assert vec_ix.using == "hnsw"
    assert vec_ix.columns == ("embedding",)
    assert vec_ix.opclasses == ("vector_l2_ops",)
    assert vec_ix.column_orders == ()
    assert vec_ix.exprs == ()
    assert vec_ix.include == ()
    assert vec_ix.unique is False
    assert vec_ix.nulls_not_distinct is False
    assert vec_ix.where_sql == "is_active"
    assert vec_ix.storage_params == (
        ("m", "16"),
        ("ef_construction", "64"),
        ("fastupdate", "false"),
        ("enable_fast", "true"),
        ("ratio", "0.5"),
        ("mode", "'exact'"),
        ("label", "'v1'"),
    )
    assert vec_ix.name == auto_ix_ident(
        "vector_doc",
        ("embedding",),
        where_sql="is_active",
        using="hnsw",
        opclasses=("vector_l2_ops",),
    )
    assert VectorDoc.__pg_extensions__ == (PGVECTOR, POSTGIS)

    # MemberProfile: inline jsonb(index=True) selects GIN; explicit opclass index stays distinct
    assert len(MemberProfile.__pg_resolved_indexes__) == 2
    inline_gin, path_ops_gin = MemberProfile.__pg_resolved_indexes__
    assert inline_gin.using is IndexMethod.GIN
    assert inline_gin.opclasses == ()
    assert inline_gin.name == auto_ix_ident("member_profile", ("prefs",), using="gin")
    assert path_ops_gin.using is IndexMethod.GIN
    assert path_ops_gin.opclasses == ("jsonb_path_ops",)
    assert path_ops_gin.name != inline_gin.name

    # TemporalUnique, Exclude, and TemporalForeignKey resolved fields
    slot_tc = ScheduleSlot.__pg_resolved_temporal__[0]
    assert slot_tc.name == auto_temporal_ident(
        "schedule_slot", ("resource_id",), "during", is_pk=False
    )
    assert slot_tc.columns == ("resource_id",)
    assert slot_tc.range_column == "during"
    assert slot_tc.is_primary_key is False

    range_tc = RangeOnlySlot.__pg_resolved_temporal__[0]
    assert range_tc.columns == ("span",)
    assert range_tc.range_column == "during"

    ex = ScheduleBooking.__pg_resolved_excludes__[0]
    assert ex.name == auto_ex_ident(
        "schedule_booking", "gist", (("resource_id", "="), ("during", "&&")), "confirmed"
    )
    assert ex.using is IndexMethod.GIST
    assert ex.elements == (("resource_id", "="), ("during", "&&"))
    assert ex.where_sql == "confirmed"
    assert ex.where_expr is not None

    tfk = ScheduleBooking.__pg_resolved_fks__[0]
    assert tfk.period is True
    assert tfk.columns == ("resource_id", "during")
    assert tfk.ref_schema == "ext"
    assert tfk.ref_table == "schedule_slot"
    assert tfk.ref_columns == ("resource_id", "during")
    assert tfk.on_delete is OnDelete.NO_ACTION
    assert tfk.auto_index is True
    assert tfk.enforced is True
    assert tfk.deferrable is False
    assert tfk.initially_deferred is False

    # Read-only and abstract tables pass validate_schema_set cleanly alongside concrete tables.
    pgd.model.validate_schema_set([AuthUser, SecurityDeskLog, Region, Dormitory])


@pytest.mark.negative_guardrail
def test_index_detail_formatting_and_mixed_expr_opclass_order_resolution() -> None:
    class MixedIdxProbe(pgd.Table, schema="public"):
        mixed_idx_probe_id: pgd.Col[int] = pgd.pk()
        code: pgd.Col[str] = pgd.col()
        label: pgd.Col[str] = pgd.col()
        opt: pgd.Col[str | None] = pgd.col(default=None)
        active: pgd.Col[bool] = pgd.col(default=True)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(
                    cls.code,
                    pgd.Index.desc(pgd.func("lower", cls.label, returns=str)),
                    include=(cls.active, cls.opt),
                ),
                pgd.Index(
                    cls.code,
                    pgd.Index.col(cls.label, opclass="varchar_pattern_ops"),
                ),
                pgd.Index(cls.opt, unique=True, where=cls.opt.is_not_null()),
                pgd.Index(cls.opt, unique=UniqueNulls.NOT_DISTINCT),
                pgd.Index(cls.opt, unique=UniqueNulls.DISTINCT, where=cls.active),
            )

    mixed_expr, mixed_oc, guarded_uq, nnd_uq, distinct_uq = MixedIdxProbe.__pg_resolved_indexes__
    assert mixed_expr.exprs == (None, "lower(label)")
    assert mixed_expr.column_orders == (IndexOrder.ASC, IndexOrder.DESC)
    assert mixed_expr.opclasses == ()
    assert mixed_expr.include == ("active", "opt")
    assert mixed_oc.opclasses == (None, "varchar_pattern_ops")
    assert mixed_oc.exprs == ()
    assert mixed_oc.column_orders == ()
    assert guarded_uq.unique is True
    assert guarded_uq.nulls_not_distinct is False
    assert nnd_uq.unique is True
    assert nnd_uq.nulls_not_distinct is True
    assert distinct_uq.unique is True
    assert distinct_uq.nulls_not_distinct is False

    # Duplicate index error surfaces opclasses, include, and where details from format_index_details
    with pytest.raises(
        pgd.SchemaLintError,
        match=(
            r"Duplicate index name.*columns=\(code\).*using=btree.*"
            r"opclasses=\('varchar_pattern_ops',\).*include=\(label\).*where='active'"
        ),
    ):

        class DupRichIdx(pgd.Table, schema="public"):
            dup_rich_idx_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col()
            label: pgd.Col[str] = pgd.col()
            active: pgd.Col[bool] = pgd.col(default=True)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                ix = pgd.Index(
                    pgd.Index.col(cls.code, opclass="varchar_pattern_ops"),
                    include=(cls.label,),
                    where=cls.active,
                )
                return (ix, ix)


@pytest.mark.negative_guardrail
@pytest.mark.parametrize(
    ("inline_index", "constraints_fn", "match_pat"),
    [
        pytest.param(
            True,
            lambda cls: (pgd.Index(cls.code),),
            "Duplicate index name",
            id="inline_explicit_ix",
        ),
        pytest.param(
            False,
            lambda cls: (pgd.Check(cls.num > 0), pgd.Check(cls.num > 0)),
            "Duplicate constraint name",
            id="dup_check",
        ),
        pytest.param(
            False,
            lambda cls: (pgd.Exclude((cls.span, "&&")), pgd.Exclude((cls.span, "&&"))),
            "Duplicate constraint name",
            id="dup_exclude",
        ),
        pytest.param(
            False,
            lambda cls: (
                pgd.TemporalUnique(cls.num, cls.span),
                pgd.TemporalUnique(cls.num, cls.span),
            ),
            "Duplicate constraint name",
            id="dup_temporal_unique",
        ),
        pytest.param(
            False,
            lambda cls: (pgd.TemporalUnique(cls.span, cls.num),),
            r"TemporalUnique.*requires a PostgreSQL range type",
            id="temporal_non_range_trailing",
        ),
        pytest.param(
            False,
            lambda cls: (pgd.Policy("bad_pol", using=cls.num > 0),),
            r"pg\.Policy\(\.\.\.\) cannot be returned from `__constraints__`",
            id="policy_in_constraints",
        ),
        pytest.param(
            False,
            lambda cls: (
                pgd.TemporalForeignKey(
                    (cls.resource_id, cls.num),
                    (ScheduleSlot.resource_id, ScheduleSlot.during),
                    on_delete=OnDelete.NO_ACTION,
                ),
            ),
            r"TemporalForeignKey.*trailing local column",
            id="period_fk_non_range_local",
        ),
        pytest.param(
            False,
            lambda cls: (
                pgd.TemporalForeignKey(
                    (cls.resource_id, cls.span),
                    (ScheduleSlot.resource_id, ScheduleSlot.resource_id),
                    on_delete=OnDelete.NO_ACTION,
                ),
            ),
            r"TemporalForeignKey.*trailing referenced column",
            id="period_fk_non_range_ref",
        ),
    ],
)
def test_constraint_and_index_lint_invariants(
    inline_index: bool,
    constraints_fn: Callable[[Any], tuple[Any, ...]],
    match_pat: str,
) -> None:
    with pytest.raises(pgd.SchemaLintError, match=match_pat):

        class ConstraintLintProbe(pgd.Table, schema="public"):
            constraint_lint_probe_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.col(index=inline_index)
            num: pgd.Col[int] = pgd.col()
            resource_id: pgd.Col[int] = pgd.col()
            span: pgd.Col[pgd.Range[date]] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return constraints_fn(cls)


_RESOLVED_TABLE_ATTRS = (
    "__pg_pk_order__",
    "__pg_preserved_constraints__",
    "__pg_resolved_fks__",
    "__pg_logical_fks__",
    "__pg_resolved_uniques__",
    "__pg_resolved_indexes__",
    "__pg_resolved_temporal__",
    "__pg_resolved_excludes__",
    "__pg_resolved_checks__",
    "__pg_partition_by__",
    "__pg_external_partition__",
    "__pg_extensions__",
)


def _snapshot_resolved_attrs(tbl: type[pgd.Table]) -> dict[str, Any]:
    return {
        "pk_order": tbl.__pg_pk_order__,
        "preserved": tbl.__pg_preserved_constraints__,
        "fks": tbl.__pg_resolved_fks__,
        "logical_fks": tbl.__pg_logical_fks__,
        "uniques": tbl.__pg_resolved_uniques__,
        "indexes": tbl.__pg_resolved_indexes__,
        "temporal": tbl.__pg_resolved_temporal__,
        "excludes": tuple(
            (ex.name, ex.using, ex.elements, ex.where_sql, ex.where_expr is not None)
            for ex in tbl.__pg_resolved_excludes__
        ),
        "checks": tuple(
            (ck.name, ck.expr_sql, ck.enforced, ck.expr is not None)
            for ck in tbl.__pg_resolved_checks__
        ),
        "partition_by": tbl.__pg_partition_by__,
        "external_partition": tbl.__pg_external_partition__,
        "extensions": tbl.__pg_extensions__,
    }


def _rerun_resolve_constraints(monkeypatch: pytest.MonkeyPatch, tbl: type[pgd.Table]) -> None:
    for attr in _RESOLVED_TABLE_ATTRS:
        monkeypatch.setattr(tbl, attr, getattr(tbl, attr))
    for col in tbl.__pg_columns__.values():
        if col.self_fk is not None:
            monkeypatch.setattr(col, "fk", None)
    tbl.__pg_resolved_checks__ = []
    tbl.__pg_partition_by__ = None
    tbl.__pg_external_partition__ = None
    resolve_constraints(tbl, dict(tbl.__pg_columns__), list(tbl.__pg_column_order__))


@pytest.mark.parametrize(
    "fixture_tbl",
    [
        pytest.param(ExternalOrder, id="external_order_logical_fks"),
        pytest.param(ExternalOrderTemp, id="temp_logical_fk"),
        pytest.param(ScheduleSlot, id="temporal_unique"),
        pytest.param(RangeOnlySlot, id="range_only_temporal"),
        pytest.param(ScheduleBooking, id="temporal_fk_and_exclude"),
        pytest.param(VectorDoc, id="hnsw_and_ext_dedup"),
        pytest.param(MemberProfile, id="inline_jsonb_gin"),
        pytest.param(DoorEvent, id="partition_by_pk_order"),
        pytest.param(Region, id="self_fk_and_pk"),
    ],
)
def test_resolve_constraints_runtime_reexecution_matches_frozen_invariants(
    monkeypatch: pytest.MonkeyPatch, fixture_tbl: type[pgd.Table]
) -> None:
    """Re-execute `resolve_constraints` at test runtime so mutation runs trace every branch."""
    expected = _snapshot_resolved_attrs(fixture_tbl)
    _rerun_resolve_constraints(monkeypatch, fixture_tbl)
    assert _snapshot_resolved_attrs(fixture_tbl) == expected


@pytest.mark.negative_guardrail
def test_runtime_inline_index_methods_exclude_exts_ndims_and_logical_fk_btree_rules() -> None:
    class RuntimeConstraintsProbe(pgd.Table, schema="ext"):
        runtime_constraints_probe_id: pgd.Col[int] = pgd.pk()
        emb: pgd.Col[Vec8] = pgd.col()
        geom: pgd.Col[Polygon4326] = pgd.col()
        prefs: pgd.Col[ProfilePrefs] = pgd.jsonb(index=True)
        pt: pgd.Col[Point] = pgd.col(index=True)
        bx: pgd.Col[Box] = pgd.col(index=True)
        tag: pgd.Col[str] = pgd.col(index=True)
        vec_1d_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: pgd.Col[list[int]]
        vec_1d_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: pgd.Col[list[int]]
        auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)
        num: pgd.Col[int] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.num > 0, enforced=False),
                pgd.Index(cls.auth_user_id, using=IndexMethod.HASH),
                pgd.Exclude((cls.geom, GEO_OVERLAP), using=CUSTOM_GIST),
            )

    # Inline index method dispatch: jsonb->GIN, point/box->GIST, scalar->BTREE
    using_by_col = {
        ix.columns[0]: ix.using
        for ix in RuntimeConstraintsProbe.__pg_resolved_indexes__
        if ix.columns in (("prefs",), ("pt",), ("bx",), ("tag",))
    }
    assert using_by_col == {
        "prefs": IndexMethod.GIN,
        "pt": IndexMethod.GIST,
        "bx": IndexMethod.GIST,
        "tag": IndexMethod.BTREE,
    }
    # Non-btree (HASH) index must NOT suppress logical FK btree auto-index.
    auth_ixs = [
        ix
        for ix in RuntimeConstraintsProbe.__pg_resolved_indexes__
        if ix.columns == ("auth_user_id",)
    ]
    assert {ix.using for ix in auth_ixs} == {IndexMethod.HASH, IndexMethod.BTREE}
    # Check preserves name, expr_sql, enforced=False, and expr AST.
    ck = RuntimeConstraintsProbe.__pg_resolved_checks__[0]
    assert ck.name == auto_ck_ident("runtime_constraints_probe", "num > 0")
    assert ck.expr_sql == "num > 0"
    assert ck.enforced is False
    assert ck.expr is not None
    # Extensions from Vec8 + Polygon4326 + Exclude(using=CUSTOM_GIST, op=GEO_OVERLAP) dedup cleanly.
    assert RuntimeConstraintsProbe.__pg_extensions__ == (PGVECTOR, POSTGIS)

    # Composite-PK logical FK in 2nd PK position (pk_order[1]) is NOT covered by pk_order[:1].
    class CompositePkLogicalFk(pgd.Table, temp=OnCommit.DROP):
        first_id: pgd.Col[int] = pgd.pk()
        auth_user_id: pgd.Col[int] = dataclasses.replace(pgd.logical_fk(AuthUser), primary_key=True)

    assert len(CompositePkLogicalFk.__pg_resolved_indexes__) == 1
    assert CompositePkLogicalFk.__pg_resolved_indexes__[0].columns == ("auth_user_id",)

    # ExternalPartition records its extension on __pg_extensions__.
    class ExtPartExtProbe(pgd.Table, schema="ext"):
        ext_part_ext_probe_id: pgd.Col[int] = pgd.pk()
        bucket: pgd.Col[int] = pgd.partition_key()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.ExternalPartition(TIMESCALEDB, cls.bucket),)

    assert ExtPartExtProbe.__pg_extensions__ == (TIMESCALEDB,)

    # 2D arrays register ck_<table>_<col>_ndims (unlike 1D arrays above); 63-byte collision fails.
    with pytest.raises(pgd.SchemaLintError, match="Duplicate constraint name"):

        class Arr2dCollision(pgd.Table, schema="ext"):
            arr2d_collision_id: pgd.Col[int] = pgd.pk()
            m_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: pgd.Col[list[list[int]]]
            m_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: pgd.Col[list[list[int]]]
