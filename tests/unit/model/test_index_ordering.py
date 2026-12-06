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
    class AuditEvent(pg.Table, schema="public"):
        audit_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        tenant_id: pg.Col[int] = pg.col()
        created_at: pg.Col[str] = pg.col()
        recorded_at: pg.Col[str] = pg.col()
        rank: pg.Col[int | None] = pg.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.tenant_id, pg.Index.desc(cls.created_at)),
                pg.Index(
                    pg.Index.asc(cls.tenant_id, nulls_first=True),
                    pg.Index.desc(cls.rank, nulls_last=True),
                ),
                pg.Index(pg.Index.desc(cls.created_at)),
                pg.Index(pg.Index.asc(cls.tenant_id)),
                pg.Index(cls.recorded_at.desc(nulls_last=True)),
            )

    idxs = AuditEvent.__pg_resolved_indexes__
    assert all(idx.name.startswith("ix_") and len(idx.name) == 11 for idx in idxs)
    assert idxs[0].column_orders == ("", "DESC")
    assert idxs[1].column_orders == ("ASC NULLS FIRST", "DESC NULLS LAST")
    assert idxs[2].column_orders == ("DESC",)
    assert idxs[3].column_orders == ()
    assert idxs[4].column_orders == ("DESC NULLS LAST",)


def test_index_accepts_col_order_spec_and_rejects_conflicting_nulls() -> None:
    with pytest.raises(pg.SchemaLintError, match="only accepts column references"):

        class BadExprIndex(pg.Table, schema="public"):
            bad_expr_index_id: pg.Col[int] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(pg.func("lower", cls.recorded_at).desc()),)

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class ForeignOrderSpecIndex(pg.Table, schema="public"):
            foreign_order_spec_index_id: pg.Col[int] = pg.pk(default=pg.identity())
            other_col: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(Dormitory.opened_on.desc()),)

    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):

        class BadMetric(pg.Table, schema="public"):
            bad_metric_id: pg.Col[int] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(
                        pg.Index.desc(cls.recorded_at, nulls_first=True, nulls_last=True),
                    ),
                )


def test_auto_ix_ident_opclass_and_method_non_collision() -> None:
    base = auto_ix_ident("guest", ("last_name",))
    assert base == auto_ix_ident("guest", ("last_name",), using="btree", opclass=None)
    assert base == auto_ix_ident("guest", ("last_name",), using="BTREE", opclass="")
    assert base == auto_ix_ident("guest", ("last_name",), using="  ", opclass="  ")

    pat_ops = auto_ix_ident("guest", ("last_name",), opclass="varchar_pattern_ops")
    gist_ix = auto_ix_ident("guest", ("last_name",), using=pg.enums.IndexMethod.GIST)
    gin_trgm = auto_ix_ident(
        "guest",
        ("last_name",),
        using=pg.enums.IndexMethod.GIN,
        opclass="gin_trgm_ops",
    )
    assert len({base, pat_ops, gist_ix, gin_trgm}) == 4

    with pytest.raises(
        pg.SchemaLintError,
        match=r"Duplicate index name.*columns=\(code\).*using=btree",
    ):

        class DupIdxTable(pg.Table, schema="public"):
            dup_idx_table_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(cls.code, opclass="varchar_pattern_ops"),
                    pg.Index(cls.code, opclass="varchar_pattern_ops"),
                )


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
