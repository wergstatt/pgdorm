"""Static type-reveal checks for model sugar, runtime shortcuts, pipelines, and RBAC."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, assert_type
from uuid import UUID, uuid4

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    Booking,
    BookingStatusType,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Room,
)
from tests.typing.test_reveal_matrix import GuestCard


def check_model_sugar_typing() -> None:
    class SugarOwner(pgd.Table, schema="public"):
        sugar_owner_id: pgd.Col[int] = pgd.pk()
        handle: pgd.Col[Annotated[str, pgd.types.MaxLen(80)]] = pgd.col(unique=True, index=True)
        parent_id: pgd.Col[int | None] = pgd.self_fk(
            on_delete=pgd.enums.OnDelete.SET_NULL, default=None
        )
        bio: pgd.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Check(cls.handle != ""),)

    class SugarLedger(pgd.Table, schema="public"):
        sugar_ledger_id: pgd.Col[int] = pgd.pk()
        sugar_owner_id: pgd.Col[int] = pgd.fk(
            SugarOwner, on_delete=pgd.enums.OnDelete.CASCADE, unique=True
        )
        amount: pgd.Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.col(
            default=Decimal("0.00")
        )

    owner = SugarOwner(handle="kofi", bio="keeper")
    owner_explicit = SugarOwner(sugar_owner_id=10, handle="kofi", bio="keeper")
    assert_type(owner.handle, str)
    assert_type(owner_explicit.sugar_owner_id, int)
    assert_type(owner.parent_id, int | None)
    assert_type(owner.bio, str)

    ledger = SugarLedger(sugar_owner_id=1)
    assert_type(ledger.sugar_owner_id, int)
    assert_type(ledger.amount, Decimal)

    class ExtAuthUser(pgd.Table, schema="auth", read_only=True):
        id: pgd.Col[int] = pgd.pk()
        code: pgd.Col[str]

    class ClientIdOrder(pgd.Table, schema="public"):
        client_id_order_id: pgd.Col[int] = pgd.pk()
        order_uuid: pgd.Col[UUID] = pgd.public_id(server_managed=False, default=pgd.UNSET)
        explicit_uuid: pgd.Col[UUID] = pgd.public_id(4, server_managed=False)
        server_uuid: pgd.Col[UUID] = pgd.public_id(4, server_managed=True)
        ext_auth_user_id: pgd.Col[int] = pgd.logical_fk(ExtAuthUser, immutable=True)
        reviewer_ext_auth_user_code: pgd.Col[str | None] = pgd.logical_fk(
            ExtAuthUser.code, default=None
        )
        tenant_code: pgd.Col[str] = pgd.col(immutable=True)

    o_default = ClientIdOrder(explicit_uuid=uuid4(), ext_auth_user_id=7, tenant_code="eu")
    o_explicit = ClientIdOrder(
        order_uuid=uuid4(),
        explicit_uuid=uuid4(),
        ext_auth_user_id=7,
        reviewer_ext_auth_user_code="rev",
        tenant_code="eu",
    )
    assert_type(o_default.order_uuid, UUID)
    assert_type(o_explicit.order_uuid, UUID)
    assert_type(o_default.explicit_uuid, UUID)
    assert_type(o_default.server_uuid, UUID)
    assert_type(o_default.ext_auth_user_id, int)
    assert_type(o_default.reviewer_ext_auth_user_code, str | None)
    assert_type(
        pgd.Create(ClientIdOrder, ext_auth_user_id=7, tenant_code="eu"),
        pgd.Create[ClientIdOrder],
    )
    assert_type(
        pgd.Create(ClientIdOrder, order_uuid=uuid4(), ext_auth_user_id=7, tenant_code="eu"),
        pgd.Create[ClientIdOrder],
    )

    gp = Room.alias("gp")
    upd_alias = (
        pgd.update(Room).from_(gp).set(floor=gp.floor).where(Room.dormitory_id == gp.dormitory_id)
    )
    assert_type(upd_alias, pgt.Update[Room])
    del_alias = pgd.delete(Room).using(gp).where(Room.dormitory_id == gp.dormitory_id)
    assert_type(del_alias, pgt.Delete[Room])
    sp_alias = LoyaltyTierType.alias("lt")
    upd_tt = (
        pgd.update(Guest)
        .from_(sp_alias)
        .set(first_name="A")
        .where(Guest.loyalty_tier_type_id == sp_alias.pk)
    )
    assert_type(upd_tt, pgt.Update[Guest])
    del_tt = pgd.delete(Guest).using(sp_alias).where(Guest.loyalty_tier_type_id == sp_alias.pk)
    assert_type(del_tt, pgt.Delete[Guest])


def check_runtime_shortcuts_and_read_pipeline_typing(
    pool: pgd.Pool,
    read_pool: pgt.ReadPool,
    tx: pgd.Transaction,
    read_tx: pgt.ReadTransaction,
) -> None:
    # New pgdorm.typing exports
    _t_aliased: type[pgt.AliasedExpr[int]] = pgt.AliasedExpr
    _t_bound: type[pgt.BoundCol[Guest, str]] = pgt.BoundCol
    _t_named: type[pgt.NamedExpr[int]] = pgt.NamedExpr
    _t_policy: type[pgt.PolicyCmd] = pgt.PolicyCmd
    _t_rpipe: type[pgt.ReadPipeline] = pgt.ReadPipeline
    _t_setting: type[pgt.Setting[int]] = pgt.Setting
    _t_shape: type[pgt.Shape] = pgd.Shape
    _t_shape_alias: type[pgt.ShapeAlias] = pgt.ShapeAlias
    _t_shape_meta: type[pgt.ShapeMeta] = pgt.ShapeMeta
    _ = (
        _t_aliased,
        _t_bound,
        _t_named,
        _t_policy,
        _t_rpipe,
        _t_setting,
        _t_shape,
        _t_shape_alias,
        _t_shape_meta,
    )

    dorm_id_setting: pgt.Setting[int] = pgd.setting("app.dormitory_id", int)
    role_setting: pgt.Setting[str] = pgd.setting("app.role", str)

    async def _exercise() -> None:
        async with pool.transaction(
            pgd.TxOptions(
                local_settings={dorm_id_setting: 1, role_setting: "desk", "statement_timeout": "2s"}
            )
        ) as wtx:
            assert_type(wtx, pgd.Transaction)
        async with pool.read_transaction(
            pgd.TxOptions(local_settings={dorm_id_setting: 2})
        ) as rtx1:
            assert_type(rtx1, pgt.ReadTransaction)
        async with read_pool.read_transaction(
            pgd.TxOptions(local_settings={dorm_id_setting: 3})
        ) as rtx2:
            assert_type(rtx2, pgt.ReadTransaction)

        # ReadPool.explain accepts ReadQuery
        plan = await read_pool.explain(pgd.select(Guest))
        assert_type(plan, pgt.ExplainPlan)

        # Overloaded get / exists / scalar / scalar_or_none on ReadPool & Pool
        assert_type(await read_pool.get(Guest, 1), Guest | None)
        assert_type(await read_pool.get(Guest.email, "a@b.org"), Guest | None)
        assert_type(await read_pool.exists(pgd.select(Guest)), bool)
        assert_type(await read_pool.exists(Guest, 1), bool)
        assert_type(await read_pool.exists(Guest.email, "a@b.org"), bool)
        assert_type(await read_pool.scalar(pgd.fn.count()), int)
        assert_type(
            await read_pool.scalar_or_none(pgd.select(Guest).columns(Guest.email)),
            str | None,
        )
        assert_type(
            await pool.scalar(
                pgd.insert(Guest)
                .values(Guest(email="a@b.org", first_name="A", last_name="B"))
                .returning(Guest.guest_id)
            ),
            int,
        )

        # F1-full insert & single-row keyed update
        g_create = pgd.Create(Guest, email="a@b.org", first_name="A", last_name="B")
        g_ins = await pool.insert(g_create, tag="g.ins")
        assert_type(g_ins, Guest)
        g_card = await pool.insert(g_create, into=GuestCard, tag="g.ins_card")
        assert_type(g_card, GuestCard)

        g_patch = pgd.Patch(Guest, peanut_points=10)
        assert_type(await pool.update(1, g_patch), Guest)
        assert_type(await pool.update(1, g_patch, into=GuestCard), GuestCard)
        assert_type(await pool.update("a@b.org", g_patch, by=Guest.email), Guest)
        assert_type(
            await pool.update("a@b.org", g_patch, by=Guest.email, into=GuestCard, tag="g.upd"),
            GuestCard,
        )
        assert_type(await pool.update(g_ins, g_patch), Guest)
        assert_type(await pool.update(g_ins, g_patch, into=GuestCard, tag="g.upd_inst"), GuestCard)

        # ReadPipeline on ReadPool and ReadTransaction
        async with read_pool.pipeline() as rpipe:
            assert_type(rpipe, pgt.ReadPipeline)
            h_g = rpipe.get(Guest.email, "a@b.org")
            assert_type(h_g, pgt.PipeHandle[Guest])
            h_ex = rpipe.exists(Guest.email, "a@b.org")
            assert_type(h_ex, pgt.PipeHandle[bool])
            h_cnt = rpipe.scalar(pgd.fn.count())
            assert_type(h_cnt, pgt.PipeHandle[int])
            h_opt = rpipe.add(pgd.select(Guest).columns(Guest.email))
            assert_type(h_opt, pgt.PipeHandle[tuple[str]])
            h_col = rpipe.add(pgd.select(Guest).columns(Guest.guest_id))
            assert_type(h_col, pgt.PipeHandle[tuple[int]])
        assert_type(h_g.one_or_none(), Guest | None)
        assert_type(h_ex.scalar(), bool)
        assert_type(h_cnt.scalar(), int)
        assert_type(h_opt.scalar_or_none(), str | None)
        assert_type(h_col.scalar(), int)
        assert_type(h_col.scalar_or_none(), int | None)

        async with read_tx.pipeline() as rtpipe:
            assert_type(rtpipe, pgt.ReadPipeline)

        async with tx.pipeline() as wpipe:
            assert_type(wpipe, pgt.Pipeline)
            assert_type(wpipe.insert(g_create, into=GuestCard), pgt.PipeHandle[GuestCard])
            assert_type(
                wpipe.update("a@b.org", g_patch, by=Guest.email, into=GuestCard),
                pgt.PipeHandle[GuestCard],
            )
            assert_type(wpipe.update(g_ins, g_patch), pgt.PipeHandle[Guest])

        # currval in Update.set, on_conflict_do_update, and Merge
        _upd_cv = (
            pgd.update(Room)
            .set(dormitory_id=pgd.fn.currval(Dormitory.dormitory_id))
            .where(Room.room_id == 1)
        )
        assert_type(_upd_cv, pgt.Update[Room])
        _upd_cv_assign = (
            pgd.update(Room)
            .set(Room.dormitory_id.to(pgd.fn.currval(Dormitory.dormitory_id)))
            .where(Room.room_id == 1)
        )
        assert_type(_upd_cv_assign, pgt.Update[Room])
        _mrg_cv = (
            pgd.merge(Room)
            .using(Room)
            .on(Room.room_id)
            .when_matched_update(Room.dormitory_id.to(pgd.fn.currval(Dormitory.dormitory_id)))
        )
        assert_type(_mrg_cv, pgt.Merge[Room, Room])

        # Select.columns(...) + .include(...) + .into(Dto) and TypeTable tuple reveals
        @dataclass(frozen=True, slots=True)
        class _DormRoomsDto:
            dormitory_id: int
            name: str
            rooms: list[Room]

        _q_proj_inc = (
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id, Dormitory.name)
            .include(pgd.include(Room, alias="rooms"))
            .into(_DormRoomsDto)
        )
        assert_type(_q_proj_inc, pgt.Select[_DormRoomsDto])

        _q_tt_cols = pgd.select(Booking).columns(Booking.booking_id, Booking.booking_status_type_id)
        assert_type(_q_tt_cols, pgt.Select[tuple[int, BookingStatusType]])
        _q_tt_ret = (
            pgd.update(Booking)
            .set(reference_code="X")
            .where(Booking.booking_id == 1)
            .returning(
                pgd.old(Booking.booking_status_type_id),
                pgd.new(Booking.booking_status_type_id),
            )
        )
        assert_type(_q_tt_ret, pgt.Returning[tuple[BookingStatusType, BookingStatusType]])

        # Declarative RBAC & RLS model types
        _role = pgd.Role("app_user", required_settings=(dorm_id_setting,))
        _role_grants = (
            pgd.Grant.schema("dorm"),
            pgd.Grant.table(Guest, privileges=(pgd.enums.Privilege.SELECT,)),
            pgd.Grant.tables("dorm"),
            pgd.Grant.sequences("dorm"),
        )
        assert_type(_role, pgt.Role)
        _pol = pgd.Policy(
            "guest_read",
            cmd=pgd.enums.PolicyCmd.SELECT,
            roles=(_role, "PUBLIC"),
            using=Guest.marketing_opt_in,
        )
        assert_type(_pol, pgt.Policy)
        _rbac_reg = pgd.Registry(Guest, roles={_role: _role_grants})
        assert_type(_rbac_reg.roles, tuple[pgt.Role, ...])
        assert_type(_rbac_reg.freeze().roles, tuple[pgt.Role, ...])
        assert_type(pgd.enums.DefaultPrivilegeObject("TABLES"), pgt.DefaultPrivilegeObject)

        # Typed role= transactions and ScopedPool / ScopedReadPool views
        _t_scoped_rw: type[pgt.ScopedPool] = pgd.ScopedPool
        _t_scoped_ro: type[pgt.ScopedReadPool] = pgd.ScopedReadPool
        _ = (_t_scoped_rw, _t_scoped_ro)

        async with pool.transaction(
            pgd.TxOptions(local_settings={dorm_id_setting: 1}), role=_role
        ) as role_tx:
            assert_type(role_tx, pgd.Transaction)
        async with pool.transaction(role=_role, read_only=True) as role_rtx:
            assert_type(role_rtx, pgt.ReadTransaction)
        async with read_pool.read_transaction(role=_role) as ro_role_tx:
            assert_type(ro_role_tx, pgt.ReadTransaction)

        scoped_rw = pool.as_role(_role, local_settings={dorm_id_setting: 1})
        assert_type(scoped_rw, pgd.ScopedPool)
        scoped_ro = read_pool.as_role(_role, local_settings={dorm_id_setting: 1})
        assert_type(scoped_ro, pgt.ScopedReadPool)
        assert_type(scoped_rw.read_only(), pgd.ScopedReadPool)
        assert_type(await scoped_ro.all(pgd.select(Guest)), list[Guest])
        assert_type(await scoped_ro.json_one_or_none(pgd.select(Guest)), bytes | None)
        assert_type(await scoped_rw.json_one_or_none(pgd.select(Guest)), bytes | None)
        assert_type(await scoped_rw.insert(g_create), Guest)
        assert_type(await scoped_rw.execute(pgd.delete(Guest).where(Guest.guest_id == 1)), int)
        async with scoped_ro.read_transaction() as s_rtx:
            assert_type(s_rtx, pgt.ReadTransaction)
        async with scoped_rw.transaction() as s_tx:
            assert_type(s_tx, pgd.Transaction)
        async with scoped_rw.transaction(read_only=True) as s_tx_ro:
            assert_type(s_tx_ro, pgt.ReadTransaction)
        async with scoped_ro.pipeline() as s_rpipe:
            assert_type(s_rpipe, pgt.ReadPipeline)
        async with scoped_rw.pipeline() as s_wpipe:
            assert_type(s_wpipe, pgt.Pipeline)

    _ = _exercise
