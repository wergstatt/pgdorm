"""Live PG 19 tests for copy_in, niladic SQL keywords, and UNNEST in UPDATE FROM/DELETE USING."""

from dataclasses import dataclass
from datetime import date

import pytest

import pgdorm as pgd
from extensions_and_jsonb import CabanaWindow
from pgdorm.query import (
    StageOptions,
    current_catalog,
    current_role,
    current_schema,
    current_user,
    session_user,
)
from pgdorm.runtime import DualPool
from pgdorm.testing import TestDB, assert_matches, build, make_factory, unordered
from tests.test_support.dorm import Dormitory, Guest, Region, SecurityAlert, StageGuestFeed
from tests.test_support.external_fk_fixtures import ExternalOrderTemp
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    APP_ROLE_GRANTS,
    CURRENT_TENANT,
    Document,
    Member,
    Workspace,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_guest_factory = make_factory(Guest)


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestCopyDto:
    email: str
    first_name: str
    last_name: str
    peanut_points: int
    scratch: str = "ignored"


async def test_copy_in_pool_tx_dual_scoped_temp_and_text_fallback_live(
    dorm_db: TestDB,
    pg_db: TestDB,
) -> None:
    # 1. Empty rows -> 0 in 0 RTTs.
    async with dorm_db.trace() as tr_empty:
        assert await dorm_db.copy_in(Guest, []) == 0
    assert tr_empty.rtts == 0

    # 2. Pool.copy_in binary PGCOPY fast path with TypeDecorator + NULLs + generated full_name.
    batch = [
        Guest(
            email="COPY-1@SAVANNA.ORG",
            first_name="Jumbo",
            last_name="One",
            peanut_points=10,
            phone="+351-1",
            country="PT",
        ),
        Guest(
            email="copy-2@savanna.org",
            first_name="Zuri",
            last_name="Two",
            peanut_points=25,
            phone=None,
            country="KE",
        ),
    ]
    assert await dorm_db.copy_in(Guest, batch) == 2

    # 3. Pool.copy_in(..., by_name=True, exclude=...) with DTOs & dicts.
    dtos = [
        _GuestCopyDto(
            email="DTO-3@SAVANNA.ORG", first_name="D3", last_name="Three", peanut_points=30
        )
    ]
    assert await dorm_db.copy_in(Guest, dtos, by_name=True, exclude=("scratch",)) == 1

    loaded = await dorm_db.all(pgd.select(Guest).order_by(Guest.peanut_points.asc()))
    assert [(g.email, g.full_name, g.phone) for g in loaded] == [
        ("copy-1@savanna.org", "Jumbo One", "+351-1"),
        ("copy-2@savanna.org", "Zuri Two", None),
        ("dto-3@savanna.org", "D3 Three", None),
    ]

    # 4. Transaction.copy_in: commit, rollback safety, temp table COPY, and committed-tx guard.
    async with dorm_db.transaction() as tx:
        assert (
            await tx.copy_in(
                Guest,
                [_guest_factory.build(email="tx-ok@savanna.org", peanut_points=40)],
            )
            == 1
        )
        # Temp table COPY inside transaction after creating the temp table.
        await tx.stage(StageGuestFeed, [], StageOptions(analyze=False))
        assert await tx.copy_in(StageGuestFeed, [build(StageGuestFeed)]) == 1
        assert len(await tx.all(pgd.select(StageGuestFeed))) == 1

    assert await dorm_db.exists(Guest.email, "tx-ok@savanna.org") is True

    async def _copy_and_abort() -> None:
        async with dorm_db.transaction() as tx_rb:
            assert (
                await tx_rb.copy_in(
                    Guest,
                    [_guest_factory.build(email="tx-rb@savanna.org", peanut_points=50)],
                )
                == 1
            )
            raise RuntimeError("abort-copy")

    with pytest.raises(RuntimeError, match="abort-copy"):
        await _copy_and_abort()
    assert await dorm_db.exists(Guest.email, "tx-rb@savanna.org") is False

    # 5. DualPool.copy_in (PoolMode.TRANSACTION) — both Table rows and by_name=True.
    async with await DualPool.connect(dorm_db.dsn, dorm_db.dsn) as dual:
        assert (
            await dual.copy_in(
                Guest,
                [_guest_factory.build(email="dual-copy@savanna.org", peanut_points=60)],
            )
            == 1
        )
        assert (
            await dual.copy_in(
                Guest,
                [
                    {
                        "email": "dual-dict@savanna.org",
                        "first_name": "Dual",
                        "last_name": "Dict",
                        "peanut_points": 70,
                    }
                ],
                by_name=True,
            )
            == 1
        )
        # PoolMode.TRANSACTION rejects temp=OnCommit.DELETE_ROWS across pool/tx/scoped copy_in.
        with pytest.raises(pgd.errors.QueryBuildError, match=r"OnCommit\.DROP"):
            await dual.copy_in(ExternalOrderTemp, [ExternalOrderTemp(user_id=1)])
        async with dual.transaction() as dual_tx:
            with pytest.raises(pgd.errors.QueryBuildError, match=r"OnCommit\.DROP"):
                await dual_tx.copy_in(ExternalOrderTemp, [ExternalOrderTemp(user_id=1)])
        with pytest.raises(pgd.errors.QueryBuildError, match=r"OnCommit\.DROP"):
            await dual.as_role(APP_ROLE).copy_in(ExternalOrderTemp, [ExternalOrderTemp(user_id=1)])
    assert await dorm_db.exists(Guest.email, "dual-copy@savanna.org") is True
    assert await dorm_db.exists(Guest.email, "dual-dict@savanna.org") is True

    # 6. ScopedPool.copy_in runs under scoped role + empty fast path + rollback on PG error.
    rls_reg = pgd.Registry(Workspace, Member, Document, roles={APP_ROLE: APP_ROLE_GRANTS})
    await pg_db.create_all(rls_reg)
    ws_a = await pg_db.insert(Workspace(slug="copy-ws-a"))
    scoped_a = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws_a.workspace_id})

    assert await scoped_a.copy_in(Member, []) == 0
    assert (
        await scoped_a.copy_in(
            Member,
            [build(Member, workspace=ws_a, user_handle="copy_alice")],
        )
        == 1
    )
    assert [m.user_handle for m in await scoped_a.all(pgd.select(Member))] == ["copy_alice"]

    # ScopedPool.copy_in rejects temp=OnCommit.DROP outside Transaction, and
    # ScopedPool.retry_transaction preserves role & local_settings on both rw and ro paths.
    with pytest.raises(pgd.errors.QueryBuildError, match=r"pool\.transaction"):
        await scoped_a.copy_in(StageGuestFeed, [build(StageGuestFeed)])

    from pgdorm.runtime import RetryPolicy

    ro_scoped = await scoped_a.retry_transaction(
        lambda rtx: rtx.one(
            pgd.select_expr(current_user(), pgd.func("current_setting", "app.tenant_id"))
        ),
        retry=RetryPolicy(max_attempts=2, base_delay=0.0, max_delay=0.0),
        read_only=True,
    )
    assert ro_scoped == (APP_ROLE.name, str(ws_a.workspace_id))
    rw_scoped = await scoped_a.retry_transaction(
        lambda tx: tx.one(
            pgd.select_expr(current_user(), pgd.func("current_setting", "app.tenant_id"))
        ),
    )
    assert rw_scoped == (APP_ROLE.name, str(ws_a.workspace_id))

    # PG forbids COPY FROM on RLS-enabled tables for non-BYPASSRLS roles (0A000) -> rolls back.
    with pytest.raises(pgd.errors.PostgresError) as rls_copy_err:
        await scoped_a.copy_in(Document, [build(Document, workspace=ws_a, is_public=True)])
    assert rls_copy_err.value.sqlstate == "0A000"

    # 7. Custom/geometric types trigger FORMAT text fallback (Range[date], Point, Box).
    await pg_db.create_all(CabanaWindow)
    pt1 = pgd.types.Point(1.5, -2.5)
    box1 = pgd.types.Box(pgd.types.Point(10.0, 20.0), pgd.types.Point(1.0, 2.0))
    stay = pgd.types.Range(date(2026, 6, 1), date(2026, 6, 5))
    assert (
        await pg_db.copy_in(
            CabanaWindow,
            [
                CabanaWindow(
                    cabana_code="geo-1",
                    during=stay,
                    location=pt1,
                    bounds=box1,
                )
            ],
        )
        == 1
    )
    assert_matches(
        await pg_db.one(pgd.select(CabanaWindow)),
        during=stay,
        location=pt1,
        bounds=box1,
    )


async def test_niladic_sql_keywords_and_unnest_dml_live_with_sql_cov(
    dorm_db: TestDB,
    pg_db: TestDB,
) -> None:
    # 1. All 5 niladic SQL keywords execute live with parentheseless SQL.
    cu, su, cr, cs, cc = await dorm_db.one(
        pgd.select_expr(
            current_user(),
            session_user(),
            current_role(),
            current_schema(),
            current_catalog(),
        )
    )
    assert cu == cr == su
    assert isinstance(cc, str)
    assert len(cc) > 0
    assert cs is not None

    # Under SET LOCAL ROLE, current_user/current_role switch while session_user stays login role.
    rls_reg = pgd.Registry(Workspace, Member, Document, roles={APP_ROLE: APP_ROLE_GRANTS})
    await pg_db.create_all(rls_reg)
    async with pg_db.transaction(role=APP_ROLE) as tx_role:
        r_cu, r_cr, r_su = await tx_role.one(
            pgd.select_expr(current_user(), current_role(), session_user())
        )
    assert r_cu == APP_ROLE.name
    assert r_cr == APP_ROLE.name
    assert r_su != APP_ROLE.name

    # current_user() & current_schema() predicates cover 100% of branches (incl. 3VL unknown).
    await _guest_factory.create_many(
        dorm_db,
        [
            {"email": "u1@savanna.org", "peanut_points": 10},
            {"email": "u2@savanna.org", "peanut_points": 20},
            {"email": "u3@savanna.org", "peanut_points": 30},
        ],
    )
    hit_user = await dorm_db.all(
        pgd.select(Guest)
        .where(current_user() == pgd.lit(cu))
        .order_by(Guest.guest_id.asc())
        .tag("kw.current_user_pred")
    )
    assert len(hit_user) == 3
    miss_user = await dorm_db.all(
        pgd.select(Guest)
        .where(current_user() == pgd.lit("__no_such_role__"))
        .order_by(Guest.guest_id.asc())
        .tag("kw.current_user_pred")
    )
    assert miss_user == []

    hit_schema = await dorm_db.all(
        pgd.select(Guest)
        .where(current_schema() == pgd.lit(cs))
        .order_by(Guest.guest_id.asc())
        .tag("kw.current_schema_pred")
    )
    assert len(hit_schema) == 3
    miss_schema = await dorm_db.all(
        pgd.select(Guest)
        .where(current_schema() == pgd.lit("__no_such_schema__"))
        .order_by(Guest.guest_id.asc())
        .tag("kw.current_schema_pred")
    )
    assert miss_schema == []
    # Empty search_path makes CURRENT_SCHEMA return NULL, exercising 3VL unknown branch.
    from pgdorm.runtime import TxOptions

    async with dorm_db.read_transaction(TxOptions(local_settings={"search_path": ""})) as rtx_empty:
        assert rtx_empty.search_path == dorm_db.search_path
        null_schema = await rtx_empty.all(
            pgd.select(Guest)
            .where(current_schema() == pgd.lit(cs))
            .order_by(Guest.guest_id.asc())
            .tag("kw.current_schema_pred")
        )
    assert null_schema == []

    # Verify partition detach exercises pg_inherits lookup & invalid flag guard live.
    await pg_db.create_all(Region, Dormitory, SecurityAlert)
    await pg_db.create_partition(
        SecurityAlert,
        name="security_alert_wing_z",
        bounds=pgd.PartitionBounds.list("Z"),
    )
    with pytest.raises(ValueError, match="cannot combine"):
        await pg_db.detach_partition(
            SecurityAlert,
            "security_alert_wing_z",
            concurrently=True,
            finalize=True,
        )
    detach_sql = await pg_db.detach_partition(
        SecurityAlert, "security_alert_wing_z", concurrently=True
    )
    assert "DETACH PARTITION" in detach_sql
    assert detach_sql.endswith("CONCURRENTLY")

    # 2. UPDATE ... FROM UNNEST(...) in 1 RTT (covers match, non-match, 3VL unknown & 0-row DML).
    u_upd = pgd.unnest(
        email=["u1@savanna.org", "u2@savanna.org", "missing@savanna.org", None],
        pts=[111, 222, 333, 444],
    ).as_("u")
    upd_stmt = (
        pgd.update(Guest)
        .set(peanut_points=u_upd.pts)
        .from_(u_upd)
        .where(Guest.email == u_upd.email)
        .returning(Guest.email, Guest.peanut_points)
        .tag("dml.update_from_unnest")
    )
    updated = await dorm_db.all(upd_stmt)
    assert_matches(updated, unordered([("u1@savanna.org", 111), ("u2@savanna.org", 222)]))

    u_upd_miss = pgd.unnest(email=["ghost@savanna.org"], pts=[999]).as_("u")
    assert (
        await dorm_db.all(
            pgd.update(Guest)
            .set(peanut_points=u_upd_miss.pts)
            .from_(u_upd_miss)
            .where(Guest.email == u_upd_miss.email)
            .returning(Guest.email, Guest.peanut_points)
            .tag("dml.update_from_unnest")
        )
        == []
    )

    # 3. DELETE ... USING UNNEST(...) in 1 RTT (covers match, non-match, 3VL unknown & 0-row DML).
    u_del = pgd.unnest(email=["u1@savanna.org", "ghost@savanna.org", None]).as_("d")
    del_stmt = (
        pgd.delete(Guest)
        .using(u_del)
        .where(Guest.email == u_del.email)
        .returning(Guest.email)
        .tag("dml.delete_using_unnest")
    )
    deleted = await dorm_db.all(del_stmt)
    assert deleted == [("u1@savanna.org",)]

    u_del_miss = pgd.unnest(email=["still-ghost@savanna.org"]).as_("d")
    assert (
        await dorm_db.all(
            pgd.delete(Guest)
            .using(u_del_miss)
            .where(Guest.email == u_del_miss.email)
            .returning(Guest.email)
            .tag("dml.delete_using_unnest")
        )
        == []
    )

    remaining = await dorm_db.all(pgd.select(Guest).order_by(Guest.email.asc()))
    assert [(g.email, g.peanut_points) for g in remaining] == [
        ("u2@savanna.org", 222),
        ("u3@savanna.org", 30),
    ]
