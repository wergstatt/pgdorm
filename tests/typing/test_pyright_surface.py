"""Type-checker matrix smoke test verified under `ty`, `basedpyright`, and `mypy --strict`."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network
from typing import Annotated, NewType, assert_type
from uuid import UUID, uuid4

from pydantic import BaseModel

import pgdorm as pgd
from pgdorm import Col
from pgdorm import typing as pgt
from pgdorm.enums import FrameBoundKind, FrameOffsetDir, OnDelete, PoolMode
from pgdorm.testing import RollbackTestDB


class MemberTier(StrEnum):
    FREE = "free"
    PRO = "pro"


MemberHandle = NewType("MemberHandle", str)


class ProfileMeta(BaseModel):
    bio: str
    score: int = 0


@dataclass(frozen=True, slots=True)
class AuditMeta:
    actor: str
    seq: int


class ExternalAccount(pgd.Table, schema="auth", read_only=True):
    external_account_id: Col[int] = pgd.pk()
    email: Col[str]


class Organization(pgd.Table, schema="app"):
    organization_id: Col[int] = pgd.pk()
    public_id: Col[UUID] = pgd.public_id(version=7)
    client_uuid: Col[UUID] = pgd.public_id(version=7, server_managed=False, default=pgd.UNSET)
    required_uuid: Col[UUID] = pgd.public_id(version=7, server_managed=False)
    owner_external_account_id: Col[int] = pgd.logical_fk(ExternalAccount.external_account_id)
    name: Col[str] = pgd.col()
    balance: Col[Decimal] = pgd.col(default=Decimal(0))
    profile: Col[ProfileMeta] = pgd.jsonb()
    audit: Col[AuditMeta] = pgd.jsonb()
    created_at: Col[datetime] = pgd.created_at()
    updated_at: Col[datetime] = pgd.updated_at()


class Member(pgd.Table, schema="app"):
    member_id: Col[int] = pgd.pk()
    organization_id: Col[int] = pgd.fk(Organization, on_delete=OnDelete.CASCADE)
    display_name: Col[str] = pgd.col()
    points: Col[int] = pgd.col(default=0)
    score: Col[float] = pgd.col(default=0.0)
    bonus: Col[int | None] = pgd.col(default=None)
    handle: Col[MemberHandle] = pgd.col(default=MemberHandle("member"))
    tier: Col[Annotated[MemberTier, pgd.types.CustomType("member_tier")]] = pgd.col(
        default=MemberTier.FREE
    )
    billing_cycle: Col[pgd.types.Interval] = pgd.col(default=pgd.types.Interval(months=1))
    expires_at: Col[datetime | pgd.enums.PgInfinity] = pgd.col(
        default=pgd.enums.PgInfinity.POSITIVE
    )
    joined_at: Col[datetime] = pgd.created_at()
    shift_start: Col[time] = pgd.col(default=time(9, 0))
    active: Col[bool] = pgd.col(default=True)
    tags: Col[list[str]] = pgd.col(default=())
    stay: Col[pgd.types.Range[date]] = pgd.col(
        default=pgd.types.Range(date(2026, 1, 1), date(2026, 1, 2))
    )
    time_slot: Col[pgd.types.Range[datetime]] = pgd.col(
        default=pgd.types.Range(datetime(2026, 1, 1), datetime(2026, 1, 2))
    )
    span: Col[pgd.types.Range[int]] = pgd.col(default=pgd.types.Range(1, 10))
    seat: Col[pgd.types.Point] = pgd.col(default=pgd.types.Point(0.0, 0.0))
    zone: Col[pgd.types.Box] = pgd.col(
        default=pgd.types.Box(pgd.types.Point(1.0, 1.0), pgd.types.Point(0.0, 0.0))
    )
    tree_path: Col[Annotated[str, pgd.types.CustomType("ltree")]] = pgd.col(default="root")
    client_ip: Col[IPv4Address] = pgd.col(default=IPv4Address("10.0.0.1"))
    subnet: Col[IPv4Network] = pgd.col(default=IPv4Network("10.0.0.0/24"))


@dataclass(frozen=True, slots=True)
class OrgSummary:
    organization_id: int
    name: str
    members: list[Member]


@dataclass(frozen=True, slots=True)
class MemberWithOrg:
    member: Member
    organization: Organization


class MemberResponse(BaseModel):
    member_id: int
    display_name: str
    points: int


class PerGroup(pgd.Shape):
    grp: Col[str]
    n: Col[int]
    top: Col[int | None]


class SeriesVal(pgd.Shape):
    val: Col[int]
    ord: Col[int]


class DeletedMemberShape(pgd.Shape):
    member_id: Col[int]
    bonus: Col[int | None]


def check_pyright_surface() -> None:
    req_uid = uuid4()
    opt_uid = uuid4()

    # PEP 681 @dataclass_transform: pk/created_at/updated_at/server_managed public_id omitted;
    # server_managed=False + default=pg.UNSET is optional (both omitted and supplied);
    # server_managed=False without default= is caller-required.
    org_omitted = Organization(
        required_uuid=req_uid,
        owner_external_account_id=1,
        name="Acme",
        profile=ProfileMeta(bio="hi"),
        audit=AuditMeta(actor="alice", seq=1),
    )
    org_supplied = Organization(
        client_uuid=opt_uid,
        required_uuid=req_uid,
        owner_external_account_id=1,
        name="Beta",
        balance=Decimal("10.50"),
        profile=ProfileMeta(bio="yo", score=5),
        audit=AuditMeta(actor="bob", seq=2),
    )
    assert_type(org_omitted, Organization)
    assert_type(org_supplied, Organization)

    # Select.include().into() and nested composite DTO .into()
    q_inc = (
        pgd.select(Organization)
        .columns(Organization.organization_id, Organization.name)
        .include(pgd.include(Member, alias="members"))
        .into(OrgSummary)
    )
    assert_type(q_inc, pgt.Select[OrgSummary])

    q_nested = pgd.select(Member).join(Organization).into(MemberWithOrg)
    assert_type(q_nested, pgt.Select[MemberWithOrg])

    # Create / Patch DTOs
    c_org = pgd.Create(
        Organization,
        required_uuid=req_uid,
        owner_external_account_id=1,
        name="Acme",
        profile=ProfileMeta(bio="hi"),
        audit=AuditMeta(actor="alice", seq=1),
    )
    assert_type(c_org, pgd.Create[Organization])

    p_org = pgd.Patch(Organization).set(Organization.name, "Acme II")
    assert_type(p_org, pgd.Patch[Organization])

    # Unary negation
    assert_type(-Member.points, pgd.Expr[int])
    assert_type(-Member.score, pgd.Expr[float])
    assert_type(-Organization.balance, pgd.Expr[Decimal])
    assert_type(-Member.bonus, pgd.Expr[int | None])

    # Floor division (// and reversed //) with int, Decimal, float, and nullable propagation
    assert_type(Member.points // 2, pgd.Expr[int])
    assert_type((Member.points + 1500) // 2, pgd.Expr[int])
    assert_type(100 // Member.points, pgd.Expr[int])
    assert_type(Member.bonus // 2, pgd.Expr[int | None])
    assert_type(Member.points // Member.bonus, pgd.Expr[int | None])
    assert_type(100 // Member.bonus, pgd.Expr[int | None])
    assert_type(Organization.balance // 2, pgd.Expr[Decimal])
    assert_type(Organization.balance // Decimal("2.5"), pgd.Expr[Decimal])
    assert_type(Decimal(10) // Member.points, pgd.Expr[Decimal])
    assert_type(Member.points // Decimal(2), pgd.Expr[Decimal])
    assert_type(Member.score // 2, pgd.Expr[float])
    assert_type(Member.score // 2.5, pgd.Expr[float])
    assert_type(10.0 // Member.points, pgd.Expr[float])
    assert_type(Member.points // 2.0, pgd.Expr[float])

    # RANGE BETWEEN timedelta / Decimal / float window frame bounds
    win_td = pgd.fn.sum(Member.points).over(
        partition_by=Member.organization_id,
        order_by=Member.joined_at.asc(),
        frame=pgd.fn.range_between(
            (timedelta(minutes=5), FrameOffsetDir.PRECEDING),
            FrameBoundKind.CURRENT_ROW,
        ),
    )
    assert_type(win_td, pgd.Expr[int | Decimal | None])

    win_dec = pgd.fn.sum(Organization.balance).over(
        order_by=Organization.balance.asc(),
        frame=pgd.fn.range_between(
            (Decimal("10.00"), FrameOffsetDir.PRECEDING),
            (Decimal("5.00"), FrameOffsetDir.FOLLOWING),
        ),
    )
    assert_type(win_dec, pgd.Expr[Decimal | None])

    win_flt = pgd.fn.sum(Member.score).over(
        order_by=Member.score.asc(),
        frame=pgd.fn.range_between(
            (1.5, FrameOffsetDir.PRECEDING),
            (2.5, FrameOffsetDir.FOLLOWING),
        ),
    )
    assert_type(win_flt, pgd.Expr[float | None])
    assert_type(pgd.fn.sum(Member.bonus), pgd.Expr[int | Decimal | None])

    # Distribution window functions: percent_rank() and cume_dist()
    pr = pgd.fn.percent_rank().over(
        partition_by=Member.organization_id,
        order_by=Member.points.desc(),
    )
    cd = pgd.fn.cume_dist().over(
        partition_by=Member.organization_id,
        order_by=Member.points.desc(),
    )
    assert_type(pr, pgd.Expr[float])
    assert_type(cd, pgd.Expr[float])

    # Merge.on_never() with inline source rows and RETURNING target + source columns
    src_rows = [
        Member(organization_id=1, display_name="Alice", points=10),
    ]
    m_never = (
        pgd.merge(Member)
        .using_rows(src_rows)
        .on_never()
        .when_not_matched_insert(
            organization_id=Member.organization_id,
            display_name=Member.display_name,
            points=Member.points,
        )
        .returning(Member.member_id, Member.display_name)
    )
    assert_type(m_never, pgt.Returning[tuple[int, str]])

    # String prefix/suffix/substring matching, escape_like, Interval, Cte.col, and Select.fold
    assert_type(pgd.fn.escape_like("100%_ok"), str)
    assert_type(Member.display_name.startswith("Al"), pgd.Expr[bool])
    assert_type(Member.display_name.endswith("ce"), pgd.Expr[bool])
    assert_type(Member.display_name.contains("lic", case_sensitive=False), pgd.Expr[bool])
    assert_type(Member.display_name.like("A%"), pgd.Expr[bool])
    assert_type(Member.display_name.not_like("B%"), pgd.Expr[bool])
    assert_type(Member.display_name.ilike("a%"), pgd.Expr[bool])
    assert_type(Member.display_name.not_ilike("b%"), pgd.Expr[bool])
    assert_type(Member.display_name.regex("^A"), pgd.Expr[bool])
    assert_type(Member.display_name.not_regex("^B"), pgd.Expr[bool])
    assert_type(Member.display_name.iregex("^a"), pgd.Expr[bool])
    assert_type(Member.display_name.not_iregex("^b"), pgd.Expr[bool])
    assert_type(Member.display_name.like_template(t"A%"), pgd.Expr[bool])
    assert_type(Member.display_name.ilike_template(t"a%"), pgd.Expr[bool])
    assert_type(Member.display_name.concat(" Jr."), pgd.Expr[str])
    assert_type(Member.display_name.collate("C"), pgd.Expr[str])
    assert_type(Member.active.is_true(), pgd.Expr[bool])
    assert_type(Member.active.is_not_true(), pgd.Expr[bool])
    assert_type(Member.active.is_false(), pgd.Expr[bool])
    assert_type(Member.active.is_not_false(), pgd.Expr[bool])
    assert_type(Member.joined_at.at_time_zone("UTC"), pgd.Expr[datetime])
    assert_type(Member.shift_start.at_time_zone("UTC"), pgd.Expr[time])
    assert_type(Member.tags.contains(["vip"]), pgd.Expr[bool])
    assert_type(Member.tags.contained_by(["vip", "pro"]), pgd.Expr[bool])
    assert_type(Member.tags.overlaps(["vip"]), pgd.Expr[bool])
    assert_type(Member.stay.contains(date(2026, 1, 1)), pgd.Expr[bool])
    assert_type(Member.stay.contains(Member.stay), pgd.Expr[bool])
    assert_type(Member.stay.contained_by(Member.stay), pgd.Expr[bool])
    assert_type(Member.stay.overlaps(Member.stay), pgd.Expr[bool])
    assert_type(Member.stay.lower_bound(), pgd.Expr[date | None])
    assert_type(Member.stay.upper_bound(), pgd.Expr[date | None])
    assert_type(Member.time_slot.lower_bound(), pgd.Expr[datetime | None])
    assert_type(Member.time_slot.upper_bound(), pgd.Expr[datetime | None])
    assert_type(Member.span.lower_bound(), pgd.Expr[int | None])
    assert_type(Member.span.upper_bound(), pgd.Expr[int | None])
    mr_diff = pgd.InfixOp("-", returns=list[pgd.types.Range[datetime]])
    assert_type(
        Member.time_slot.op(mr_diff, Member.time_slot), pgd.Expr[list[pgd.types.Range[datetime]]]
    )
    opt_add = pgd.InfixOp("+", returns=int | None)
    assert_type(Member.points.op(opt_add, 1), pgd.Expr[int | None])

    # Typed Table.alias() / pgd.alias() self-joins and case() literal overloads
    other = Member.alias("other")
    other_top = pgd.alias(Member, "other_top")
    assert_type(other, type[Member])
    assert_type(other_top, type[Member])
    assert_type(other.display_name, pgt.BoundCol[Member, str])
    assert_type(pgd.select(other), pgt.Select[Member])
    q_self_join = (
        pgd.select(Member)
        .join(other, on=Member.organization_id == other.organization_id)
        .columns(Member.member_id, other.display_name, other.bonus)
    )
    assert_type(q_self_join, pgt.Select[tuple[int, str, int | None]])
    assert_type(pgd.merge(Member).using(other), pgt.Merge[Member, Member])
    assert_type(pgd.case((Member.points > 50, "busy"), else_="free"), pgd.Expr[str])
    assert_type(
        pgd.case((Member.points > 50, "busy"), (Member.points > 10, "ok"), else_="free"),
        pgd.Expr[str],
    )
    assert_type(pgd.case((Member.points > 50, 1), else_=0), pgd.Expr[int])
    assert_type(pgd.case((Member.points > 50, True), else_=False), pgd.Expr[bool])
    assert_type(pgd.case((Member.points > 50, "busy")), pgd.Expr[str | None])
    assert_type(
        pgd.select_expr(pgd.fn.current_date(), pgd.uuidv4(), pgd.uuidv7()),
        pgt.Select[tuple[date, UUID, UUID]],
    )
    assert_type(Member.zone.contains(Member.seat), pgd.Expr[bool])
    assert_type(Member.zone.contains(Member.zone), pgd.Expr[bool])
    assert_type(Member.seat.contained_by(Member.zone), pgd.Expr[bool])
    assert_type(Member.zone.overlaps(Member.zone), pgd.Expr[bool])
    assert_type(pgd.fn.to_tsvector(Member.display_name).ts_match("alice"), pgd.Expr[bool])
    assert_type(Member.tree_path.ltree_ancestor_of("root.sub"), pgd.Expr[bool])
    assert_type(Member.tree_path.ltree_descendant_of("root"), pgd.Expr[bool])
    assert_type(Member.tree_path.ltree_match("root.*"), pgd.Expr[bool])
    assert_type(Member.tree_path.ltree_concat("leaf"), pgd.Expr[str])
    assert_type(Member.client_ip.inet_contained_by("10.0.0.0/8"), pgd.Expr[bool])
    assert_type(Member.client_ip.inet_contained_by_or_eq("10.0.0.0/8"), pgd.Expr[bool])
    assert_type(Member.subnet.inet_contains("10.0.0.1"), pgd.Expr[bool])
    assert_type(Member.subnet.inet_contains_or_eq("10.0.0.1"), pgd.Expr[bool])
    assert_type(pgd.types.Interval.from_timedelta(timedelta(days=2)), pgd.types.Interval)
    assert_type(Member.points % 3, pgd.Expr[int])
    assert_type(10 % Member.points, pgd.Expr[int])

    cte = pgd.cte("top_members", pgd.select(Member).columns(Member.member_id, Member.points))
    assert_type(cte.col("points", int), pgt.NamedExpr[int])

    # Typed pgd.Shape across CTEs, lateral subqueries, and select_from_func
    per_group_q = (
        pgd.select(Member)
        .columns(
            Member.display_name.alias("grp"),
            pgd.fn.count().alias("n"),
            pgd.fn.max(Member.points).alias("top"),
        )
        .group_by(Member.display_name)
    )
    per_group = pgd.cte(PerGroup, per_group_q)
    assert_type(per_group, pgt.Cte)
    q_shape_cte = (
        pgd.select(per_group).columns(PerGroup.grp, PerGroup.n, PerGroup.top).where(PerGroup.n > 1)
    )
    assert_type(q_shape_cte, pgt.Select[tuple[str, int, int | None]])

    other_pg = PerGroup.alias("other_group")
    assert_type(other_pg, pgt.ShapeAlias)
    c_other_pg = pgd.cte(other_pg, per_group_q)
    assert_type(c_other_pg[PerGroup.top], pgt.NamedExpr[int | None])

    w_shape_cte = pgd.cte(
        DeletedMemberShape,
        pgd.delete(Member).where(Member.member_id == 1).returning(Member.member_id, Member.bonus),
    )
    assert_type(w_shape_cte, pgt.WriteCte)

    lat_pg = pgd.lateral(
        per_group_q.where(Member.organization_id == Organization.organization_id),
        PerGroup,
    )
    assert_type(lat_pg, pgt.LateralSubquery)
    q_shape_lat = (
        pgd.select(Organization)
        .join_lateral(lat_pg)
        .columns(PerGroup.grp, PerGroup.n, PerGroup.top)
    )
    assert_type(q_shape_lat, pgt.Select[tuple[str, int, int | None]])

    fn_shape = pgd.select_from_func(
        pgd.func("generate_series", 1, 5, returns=int),
        SeriesVal,
        with_ordinality=True,
    )
    assert_type(fn_shape, pgt.FuncSelect[pgt.ResultRow])
    assert_type(fn_shape.columns(SeriesVal.val, SeriesVal.ord), pgt.Select[tuple[int, int]])

    def _min_points(q: pgt.Select[Member], floor: int) -> pgt.Select[Member]:
        return q.where(Member.points > floor)

    folded = pgd.select(Member).fold((0, 10), _min_points)
    assert_type(folded, pgt.Select[Member])

    # Setting.current() & Role(required_settings=...) + PoolMode.SESSION + error hierarchy
    tenant_setting = pgd.setting("app.tenant_id", int)
    assert_type(tenant_setting.current(), pgd.Expr[int | None])
    strict_role = pgd.Role("app_user", required_settings=(tenant_setting,))
    assert_type(strict_role, pgd.Role)
    assert PoolMode.SESSION.value == "session"
    assert issubclass(pgd.errors.OnCommitError, (pgd.errors.PgdormError, ExceptionGroup))
    assert issubclass(pgd.errors.OutcomeUnknownError, pgd.errors.PgdormError)
    assert issubclass(pgd.errors.WireTimeoutError, pgd.errors.PgdormError)
    assert issubclass(pgd.errors.InFailedSqlTransactionError, pgd.errors.PostgresError)


async def check_pyright_runtime_surface(pool: pgd.Pool, dual: pgd.DualPool, role: pgd.Role) -> None:
    rep_pool = await pgd.doctor(pool)
    rep_dual = await pgd.doctor(dual, write_probe=True)
    assert_type(rep_pool, pgt.DoctorReport)
    assert_type(rep_dual, pgt.DoctorReport)

    scoped = pool.as_role(role)
    ro_count = await scoped.retry_transaction(
        lambda rtx: rtx.scalar(pgd.fn.count()), read_only=True
    )
    rw_count = await scoped.retry_transaction(lambda tx: tx.scalar(pgd.fn.count()))
    assert_type(ro_count, int)
    assert_type(rw_count, int)
    assert_type(await pool.get(Organization, 1), Organization | None)
    assert_type(await dual.get(Organization, 1), Organization | None)
    assert_type(await dual.exists(Organization, 1), bool)
    session_pool = await pgd.Pool.connect("postgresql://localhost/db", pool_mode=PoolMode.SESSION)
    assert_type(session_pool, pgd.Pool)

    ch_profile = pgd.Channel("profile_events", ProfileMeta)
    ch_audit = pgd.Channel("audit_events", AuditMeta)
    ch_ping = pgd.Channel("pings")
    await pool.notify(ch_ping)
    await pool.notify(ch_ping, "ok")
    await pool.notify(ch_profile, ProfileMeta(bio="hi"))
    async with pool.listen(ch_profile, ch_audit) as multi_listener:
        note = await multi_listener.recv(timeout=1.0)
        assert_type(note, pgt.Notification[ProfileMeta | AuditMeta] | pgt.ListenGap | None)
    async with dual.listen(ch_ping) as ping_listener:
        ping_note = await ping_listener.recv()
        assert_type(ping_note, pgt.Notification[str] | pgt.ListenGap | None)


async def check_end_to_end_table_to_endpoint(
    pool: pgd.Pool,
    rb: RollbackTestDB,
) -> list[OrgSummary]:
    """End-to-end static proof from `Table` through query/pipeline/CRUD to response DTOs."""
    req_uid = uuid4()
    org_new = Organization(
        required_uuid=req_uid,
        owner_external_account_id=1,
        name="Acme",
        profile=ProfileMeta(bio="hi"),
        audit=AuditMeta(actor="alice", seq=1),
    )
    org_patch = pgd.Patch(Organization).set(Organization.name, "Acme Prime")

    # 1. Select + include + DTO hydration -> endpoint return value
    inc_members: pgt.IncludeBuilder = pgd.include(
        Member, alias="members", order_by=Member.member_id.asc()
    )
    inc_nested: pgt.IncludeBuilder = pgd.include(Organization).include(inc_members)
    assert_type(inc_nested, pgt.IncludeBuilder)
    q_org_summaries = (
        pgd.select(Organization)
        .columns(Organization.organization_id, Organization.name)
        .include(inc_members)
        .into(OrgSummary)
    )
    summaries = await pool.all(q_org_summaries)
    assert_type(summaries, list[OrgSummary])

    # 2. Join + typed expressions (coalesce, case, like) -> exact tuple projection + BaseModel DTO
    q_member_tuples = (
        pgd.select(Member)
        .join(Organization)
        .where((Member.points >= 10) & Member.display_name.like("A%"))
        .columns(
            Member.member_id,
            Member.display_name,
            pgd.fn.coalesce(Member.bonus, 0),
            pgd.case((Member.points > 50, pgd.lit("vip")), else_=pgd.lit("std")),
        )
    )
    assert_type(await pool.all(q_member_tuples), list[tuple[int, str, int, str]])

    per_group_live = pgd.cte(
        PerGroup,
        pgd.select(Member)
        .columns(
            Member.display_name.alias("grp"),
            pgd.fn.count().alias("n"),
            pgd.fn.max(Member.points).alias("top"),
        )
        .group_by(Member.display_name),
    )
    assert_type(
        await pool.all(pgd.select(per_group_live).columns(PerGroup.grp, PerGroup.n, PerGroup.top)),
        list[tuple[str, int, int | None]],
    )

    q_member_dto = (
        pgd.select(Member)
        .columns(Member.member_id, Member.display_name, Member.points)
        .into(MemberResponse)
    )
    assert_type(await pool.one(q_member_dto), MemberResponse)

    # 3. Wide 14-column Select.columns projection (C1..C14)
    q_wide = pgd.select(Member).columns(
        Member.member_id,
        Member.organization_id,
        Member.display_name,
        Member.points,
        Member.score,
        Member.bonus,
        Member.handle,
        Member.joined_at,
        pgd.fn.coalesce(Member.bonus, 0),
        pgd.case((Member.points > 0, pgd.lit("pos")), else_=pgd.lit("zero")),
        Member.points + 1,
        Member.score * 2.0,
        Member.display_name.startswith("A"),
        Member.points.between(0, 100),
    )
    assert_type(
        q_wide,
        pgt.Select[
            tuple[
                int,
                int,
                str,
                int,
                float,
                int | None,
                MemberHandle,
                datetime,
                int,
                str,
                int,
                float,
                bool,
                bool,
            ]
        ],
    )

    # 4. Scalar, scalars, JSON, DML, and Merge typing
    assert_type(await pool.scalar(pgd.fn.count()), int)
    assert_type(await pool.scalar_or_none(pgd.select(Member).columns(Member.points)), int | None)
    assert_type(await pool.scalars(pgd.select(Member).columns(Member.display_name)), list[str])
    assert_type(await pool.json(q_org_summaries), bytes)
    assert_type(await pool.json_one_or_none(q_member_dto), bytes | None)

    upd_row = await pool.one(
        pgd.update(Member)
        .set(Member.points.to(Member.points + 1))
        .where(Member.member_id == 1)
        .returning(Member)
    )
    assert_type(upd_row, Member)

    mrg_rows = await pool.all(
        pgd.merge(Member)
        .using(Member)
        .on(Member.member_id)
        .when_matched_update(Member.points.to(10))
        .returning(Member.member_id, Member.display_name)
    )
    assert_type(mrg_rows, list[tuple[int, str]])

    # 5. 1-RTT transactional pipeline with PipeHandle scalar/scalars/into unpacking
    async with pool.transaction() as tx:
        async with tx.pipeline(commit=True) as pipe:
            h_org = pipe.insert(org_new, into=OrgSummary)
            h_cnt = pipe.scalar(pgd.fn.count())
            h_ids = pipe.add(pgd.select(Member).columns(Member.member_id))
        assert_type(h_org.one(), OrgSummary)
        assert_type(h_cnt.scalar(), int)
        assert_type(h_ids.scalar(), int)
        assert_type(h_ids.scalar_or_none(), int | None)
        assert_type(h_ids.scalars(), list[int])

    # 6. RollbackTestDB parity with Pool / Transaction
    assert_type(rb.dsn, str)
    assert_type(await rb.all(q_org_summaries), list[OrgSummary])
    assert_type(await rb.scalar(pgd.fn.count()), int)
    assert_type(await rb.scalars(pgd.select(Member).columns(Member.display_name)), list[str])
    assert_type(await rb.get(Organization, 1), Organization | None)
    assert_type(await rb.insert(org_new), Organization)
    assert_type(await rb.update(org_new, org_patch), Organization)
    assert_type(await rb.update(1, org_patch, version=42), Organization)
    assert_type(await rb.update(1, org_patch, version=None), Organization)
    assert_type(await rb.delete(org_new), bool)
    assert_type(await rb.delete(Organization, 1, version=42), bool)
    assert_type(await rb.delete(Organization, 1, version=None), bool)

    # 7. Array subscripting, ctid, aggregate default=, tx.set_local(), and Describe typing
    assert_type(pgd.fn.round(Organization.balance, 2), pgd.Expr[Decimal])
    assert_type(pgd.fn.round(Organization.balance), pgd.Expr[Decimal])
    assert_type(pgd.fn.round(Member.score), pgd.Expr[float])
    assert_type(pgd.fn.lower(Member.display_name), pgd.Expr[str])
    assert_type(pgd.fn.upper(Member.display_name), pgd.Expr[str])
    assert_type(pgd.fn.ntile(4), pgd.Expr[int])
    assert_type(pgd.fn.nth_value(Member.display_name, 2), pgd.Expr[str | None])
    assert_type(pgd.has(Organization, Member, where=Member.active.is_true()), pgd.Expr[bool])
    assert_type(~pgd.has(Organization, Member), pgd.Expr[bool])
    q_extra = pgd.select(Member).columns(
        pgd.ctid(Member),
        pgd.fn.array_agg(Member.display_name, default=[]),
        pgd.fn.string_agg(Member.display_name, ",", default=""),
    )
    assert_type(
        await pool.all(q_extra),
        list[tuple[pgd.types.Tid, list[str], str]],
    )
    async with pool.transaction(pgd.TxOptions(timeout=timedelta(seconds=2))) as tx_local:
        await tx_local.set_local("app.request_id", "req-1")
    desc = await pool.describe(q_extra)
    assert_type(desc.sql, str)
    prep_rep = await pool.verify_prepared([q_extra])
    assert_type(prep_rep.ok, bool)
    reg_cfg = pgd.PoolConfig(registry=pgd.Registry(Organization), verify_schema_on_connect=True)
    assert_type(reg_cfg.registry, pgd.Registry | pgt.FrozenRegistry | None)
    schema_rep = await pool.verify_schema()
    assert_type(schema_rep.ok, bool)
    return summaries


def test_pyright_surface_compiles_cleanly() -> None:
    check_pyright_surface()
    q_div = pgd.compile(
        pgd.select(Member).columns(
            (Member.points + 1500) // 2,
            Member.score // 2.5,
            pgd.fn.percent_rank().over(order_by=Member.points.desc()),
            pgd.fn.cume_dist().over(order_by=Member.points.desc()),
            pgd.fn.sum(Member.points).over(
                order_by=Member.joined_at.asc(),
                frame=pgd.fn.range_between(
                    (timedelta(minutes=5), FrameOffsetDir.PRECEDING),
                    FrameBoundKind.CURRENT_ROW,
                ),
            ),
        )
    )
    assert "cast(floor(cast(" in q_div.sql
    assert "AS BIGINT)" in q_div.sql
    assert "percent_rank()" in q_div.sql
    assert "cume_dist()" in q_div.sql
    assert "RANGE BETWEEN" in q_div.sql
    assert "PRECEDING AND CURRENT ROW" in q_div.sql
