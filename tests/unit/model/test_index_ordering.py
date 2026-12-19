from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Network,
)

import pytest

import pgdorm as pg
from pgdorm.model import auto_ix_ident, dump_json, resolve_pg_type
from tests.test_support.dorm import Dormitory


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
    from typing import Annotated

    from pgdorm.model import Collate, auto_ex_ident, required_extension_specs

    class CollatedEntry(pg.Table, schema="public"):
        collated_entry_id: pg.Col[int] = pg.pk()
        label: pg.Col[Annotated[str, Collate("C")]]
        icu_label: pg.Col[Annotated[str, pg.MaxLen(32), Collate('"en-US-x-icu"')]]
        alt_label: pg.Col[Annotated[str, Collate("pg_catalog.C")]]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(
                    pg.Index.col(pg.func("lower", cls.label), opclass="gin_trgm_ops"),
                    using=pg.enums.IndexMethod.GIN,
                ),
            )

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

    with pytest.raises(pg.SchemaLintError, match="unlogged=True"):

        class UnloggedExtPart(pg.Table, schema="public", unlogged=True):
            unlogged_ext_part_id: pg.Col[int] = pg.pk()
            ts: pg.Col[str] = pg.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.ExternalPartition(pg.Extension("timescaledb"), cls.ts),)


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
