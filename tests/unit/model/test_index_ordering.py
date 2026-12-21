from collections.abc import Callable
from datetime import date
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Network,
)
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.enums import IndexMethod, IndexOrder, OnDelete, UniqueNulls
from pgdorm.model import (
    auto_ex_ident,
    auto_ix_ident,
    auto_temporal_ident,
    dump_json,
    resolve_pg_type,
)
from tests.test_support.dorm import Dormitory, Region, SecurityDeskLog
from tests.test_support.external_fk_fixtures import AuthUser, ExternalOrder, ExternalOrderTemp
from tests.test_support.model_fixtures import (
    PGVECTOR,
    POSTGIS,
    MemberProfile,
    RangeOnlySlot,
    ScheduleBooking,
    ScheduleSlot,
    VectorDoc,
)


def test_index_sort_orders_from_static_helpers_and_cols() -> None:
    ix_mixed = pg.Index(Dormitory.region_id, pg.Index.desc(Dormitory.opened_on))
    ix_nulls = pg.Index(
        pg.Index.asc(Dormitory.region_id, nulls_first=True),
        pg.Index.desc(Dormitory.city_tax, nulls_last=True),
    )
    ix_desc = pg.Index(pg.Index.desc(Dormitory.opened_on))
    ix_asc = pg.Index(pg.Index.asc(Dormitory.region_id))
    ix_col_oc = pg.Index(
        pg.Index.col(Dormitory.code, opclass="varchar_pattern_ops"),
        include=(Dormitory.name,),
    )
    ix_expr_oc = pg.Index(
        pg.Index.col(pg.func("lower", Dormitory.name), opclass="gin_trgm_ops"),
        using=pg.enums.IndexMethod.GIN,
    )

    assert ix_mixed.col_refs[0] is Dormitory.region_id
    assert len(ix_mixed.col_refs) == 2
    assert len(ix_nulls.col_refs) == 2
    assert len(ix_desc.col_refs) == 1
    assert len(ix_asc.col_refs) == 1
    assert ix_col_oc.include_refs == (Dormitory.name,)
    assert len(ix_expr_oc.col_refs) == 1


def test_index_rejects_query_order_spec_invalid_items_and_bad_include() -> None:
    with pytest.raises(pg.SchemaLintError, match="does not accept OrderSpec"):

        class OrderSpecIndex(pg.Table, schema="public"):
            order_spec_index_id: pg.Col[int] = pg.pk()
            recorded_at: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.recorded_at.desc()),)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="expects a Col descriptor or Expr"):
        pg.Index.col("nope")  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"include=.*expects a sequence"):
        pg.Index(Dormitory.region_id, include=Dormitory.name)  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match=r"include=.*must be Col descriptors"):
        pg.Index(
            Dormitory.region_id,
            include=(pg.func("lower", Dormitory.name),),  # ty: ignore[invalid-argument-type]
        )

    with pytest.raises(pg.SchemaLintError, match="overlaps with index key"):

        class OverlapIncludeIndex(pg.Table, schema="public"):
            overlap_include_index_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.code, include=(cls.code,)),)

    with pytest.raises(pg.SchemaLintError, match="duplicate include column"):

        class DupIncludeIndex(pg.Table, schema="public"):
            dup_include_index_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()
            label: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.code, include=(cls.label, cls.label)),)

    with pytest.raises(pg.SchemaLintError, match="does not belong"):

        class ForeignIncludeIndex(pg.Table, schema="public"):
            foreign_include_index_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.code, include=(Dormitory.name,)),)

    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):

        class BadMetric(pg.Table, schema="public"):
            bad_metric_id: pg.Col[int] = pg.pk()
            recorded_at: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(
                        pg.Index.desc(cls.recorded_at, nulls_first=True, nulls_last=True),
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
    gist_ix = auto_ix_ident("guest", ("last_name",), using=pg.enums.IndexMethod.GIST)
    gin_trgm = auto_ix_ident(
        "guest",
        ("last_name",),
        using=pg.enums.IndexMethod.GIN,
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
        pg.SchemaLintError,
        match=r"Duplicate index name.*columns=\(code\).*using=btree",
    ):

        class DupIdxTable(pg.Table, schema="public"):
            dup_idx_table_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(
                        pg.Index.col(cls.code, opclass="varchar_pattern_ops"),
                        include=(cls.dup_idx_table_id,),
                    ),
                    pg.Index(
                        pg.Index.col(cls.code, opclass="varchar_pattern_ops"),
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
    with pytest.raises(pg.SchemaLintError, match="Invalid PostgreSQL collation"):
        Collate("C\0bad")
    with pytest.raises(pg.SchemaLintError, match="Invalid PostgreSQL collation"):
        Collate("en-US-x-icu")

    ex_id = auto_ex_ident("booking", "GIST", [("room_id", "="), ("during", "&&")], "active")
    assert ex_id == auto_ex_ident("booking", "gist", [("room_id", "="), ("during", "&&")], "active")
    assert ex_id.startswith("ex__booking__")
    assert len(ex_id.encode("utf-8")) <= 63

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*ExternalPartition") as exc_info:

        class UnloggedExtPart(pg.Table, schema="public", unlogged=True):
            unlogged_ext_part_id: pg.Col[int] = pg.pk()
            ts: pg.Col[str] = pg.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.ExternalPartition(pg.Extension("timescaledb"), cls.ts),)

    assert "PartitionBy" not in str(exc_info.value)


def test_cidr_inet_column_resolution_and_network_ops() -> None:
    r_cidr = resolve_pg_type(pg.Col[pg.Cidr], col_origin=pg.Col)
    assert (r_cidr.pg_type, r_cidr.nullable) == ("cidr", False)
    r_cidr_opt = resolve_pg_type(pg.Col[pg.Cidr | None], col_origin=pg.Col)
    assert (r_cidr_opt.pg_type, r_cidr_opt.nullable) == ("cidr", True)
    r_inet = resolve_pg_type(pg.Col[pg.Inet], col_origin=pg.Col)
    assert (r_inet.pg_type, r_inet.nullable) == ("inet", False)
    r_inet_opt = resolve_pg_type(pg.Col[pg.Inet | None], col_origin=pg.Col)
    assert (r_inet_opt.pg_type, r_inet_opt.nullable) == ("inet", True)
    r_v4_net = resolve_pg_type(pg.Col[IPv4Network], col_origin=pg.Col)
    assert r_v4_net.pg_type == "cidr"
    r_v6_net = resolve_pg_type(pg.Col[IPv6Network], col_origin=pg.Col)
    assert r_v6_net.pg_type == "cidr"
    r_arr = resolve_pg_type(pg.Col[list[pg.Cidr]], col_origin=pg.Col)
    assert (r_arr.pg_type, r_arr.array_dims) == ("cidr[]", 1)

    with pytest.raises(TypeError, match="Unsupported union"):
        resolve_pg_type(pg.Col[int | str], col_origin=pg.Col)

    assert dump_json({"net": IPv4Network("10.0.0.0/8")}) == '{"net": "10.0.0.0/8"}'

    net = IPv4Network("10.0.0.0/8")
    host = IPv4Address("10.1.2.3")
    q = pg.select_expr(
        pg.lit(host, pg_type="inet").inet_contained_by(net),
        pg.lit(host, pg_type="inet").inet_contained_by_or_eq(net),
        pg.lit(net, pg_type="cidr").inet_contains(host),
        pg.lit(net, pg_type="cidr").inet_contains_or_eq(net),
    )
    sql = pg.compile(q).sql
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
    pg.model.validate_schema_set([AuthUser, SecurityDeskLog, Region, Dormitory])


@pytest.mark.negative_guardrail
def test_index_detail_formatting_and_mixed_expr_opclass_order_resolution() -> None:
    class MixedIdxProbe(pg.Table, schema="public"):
        mixed_idx_probe_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col()
        label: pg.Col[str] = pg.col()
        opt: pg.Col[str | None] = pg.col(default=None)
        active: pg.Col[bool] = pg.col(default=True)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(
                    cls.code,
                    pg.Index.desc(pg.func("lower", cls.label, returns=str)),
                    include=(cls.active, cls.opt),
                ),
                pg.Index(
                    cls.code,
                    pg.Index.col(cls.label, opclass="varchar_pattern_ops"),
                ),
                pg.Index(cls.opt, unique=True, where=cls.opt.is_not_null()),
                pg.Index(cls.opt, unique=UniqueNulls.NOT_DISTINCT),
                pg.Index(cls.opt, unique=UniqueNulls.DISTINCT, where=cls.active),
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
        pg.SchemaLintError,
        match=(
            r"Duplicate index name.*columns=\(code\).*using=btree.*"
            r"opclasses=\('varchar_pattern_ops',\).*include=\(label\).*where='active'"
        ),
    ):

        class DupRichIdx(pg.Table, schema="public"):
            dup_rich_idx_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()
            label: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                ix = pg.Index(
                    pg.Index.col(cls.code, opclass="varchar_pattern_ops"),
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
            lambda cls: (pg.Index(cls.code),),
            "Duplicate index name",
            id="inline_explicit_ix",
        ),
        pytest.param(
            False,
            lambda cls: (pg.Check(cls.num > 0), pg.Check(cls.num > 0)),
            "Duplicate constraint name",
            id="dup_check",
        ),
        pytest.param(
            False,
            lambda cls: (pg.Exclude((cls.span, "&&")), pg.Exclude((cls.span, "&&"))),
            "Duplicate constraint name",
            id="dup_exclude",
        ),
        pytest.param(
            False,
            lambda cls: (
                pg.TemporalUnique(cls.num, cls.span),
                pg.TemporalUnique(cls.num, cls.span),
            ),
            "Duplicate constraint name",
            id="dup_temporal_unique",
        ),
        pytest.param(
            False,
            lambda cls: (pg.TemporalUnique(cls.span, cls.num),),
            r"TemporalUnique.*requires a PostgreSQL range type",
            id="temporal_non_range_trailing",
        ),
        pytest.param(
            False,
            lambda cls: (pg.Policy("bad_pol", using=cls.num > 0),),
            r"pg\.Policy\(\.\.\.\) cannot be returned from `__constraints__`",
            id="policy_in_constraints",
        ),
        pytest.param(
            False,
            lambda cls: (
                pg.TemporalForeignKey(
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
                pg.TemporalForeignKey(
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
    with pytest.raises(pg.SchemaLintError, match=match_pat):

        class ConstraintLintProbe(pg.Table, schema="public"):
            constraint_lint_probe_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col(index=inline_index)
            num: pg.Col[int] = pg.col()
            resource_id: pg.Col[int] = pg.col()
            span: pg.Col[pg.Range[date]] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return constraints_fn(cls)
