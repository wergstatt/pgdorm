"""Type-checker matrix smoke test verified under `ty`, `basedpyright`, and `mypy --strict`."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, NewType, assert_type
from uuid import UUID, uuid4

from pydantic import BaseModel

import pgdorm as pgd
from pgdorm import Col
from pgdorm import typing as pgt
from pgdorm.enums import FrameBoundKind, FrameOffsetDir, OnDelete, PoolMode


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
    tier: Col[Annotated[MemberTier, pgd.CustomType("member_tier")]] = pgd.col(
        default=MemberTier.FREE
    )
    billing_cycle: Col[pgd.Interval] = pgd.col(default=pgd.Interval(months=1))
    expires_at: Col[datetime | pgd.enums.PgInfinity] = pgd.col(
        default=pgd.enums.PgInfinity.POSITIVE
    )
    joined_at: Col[datetime] = pgd.created_at()


@dataclass(frozen=True, slots=True)
class OrgSummary:
    organization_id: int
    name: str
    members: list[Member]


@dataclass(frozen=True, slots=True)
class MemberWithOrg:
    member: Member
    organization: Organization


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
        .include(Member, alias="members")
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
    win_td = pgd.sum(Member.points).over(
        partition_by=Member.organization_id,
        order_by=Member.joined_at.asc(),
        frame=pgd.range_between(
            (timedelta(minutes=5), FrameOffsetDir.PRECEDING),
            FrameBoundKind.CURRENT_ROW,
        ),
    )
    assert_type(win_td, pgd.Expr[int | Decimal | None])

    win_dec = pgd.sum(Organization.balance).over(
        order_by=Organization.balance.asc(),
        frame=pgd.range_between(
            (Decimal("10.00"), FrameOffsetDir.PRECEDING),
            (Decimal("5.00"), FrameOffsetDir.FOLLOWING),
        ),
    )
    assert_type(win_dec, pgd.Expr[Decimal | None])

    win_flt = pgd.sum(Member.score).over(
        order_by=Member.score.asc(),
        frame=pgd.range_between(
            (1.5, FrameOffsetDir.PRECEDING),
            (2.5, FrameOffsetDir.FOLLOWING),
        ),
    )
    assert_type(win_flt, pgd.Expr[float | None])
    assert_type(pgd.sum(Member.bonus), pgd.Expr[int | Decimal | None])

    # Distribution window functions: percent_rank() and cume_dist()
    pr = pgd.percent_rank().over(
        partition_by=Member.organization_id,
        order_by=Member.points.desc(),
    )
    cd = pgd.cume_dist().over(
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
    assert_type(pgd.escape_like("100%_ok"), str)
    assert_type(Member.display_name.startswith("Al"), pgd.Expr[bool])
    assert_type(Member.display_name.endswith("ce"), pgd.Expr[bool])
    assert_type(Member.display_name.contains("lic", case_sensitive=False), pgd.Expr[bool])
    assert_type(pgd.Interval.from_timedelta(timedelta(days=2)), pgd.Interval)
    assert_type(Member.points % 3, pgd.Expr[int])
    assert_type(10 % Member.points, pgd.Expr[int])

    cte = pgd.cte("top_members", pgd.select(Member).columns(Member.member_id, Member.points))
    assert_type(cte.col("points", int), pgt.NamedExpr[int])

    def _min_points(q: pgt.Select[Member], floor: int) -> pgt.Select[Member]:
        return q.where(Member.points > floor)

    folded = pgd.select(Member).fold((0, 10), _min_points)
    assert_type(folded, pgt.Select[Member])

    # Setting.current() & Role.require_settings() + PoolMode.SESSION + error hierarchy
    tenant_setting = pgd.setting("app.tenant_id", int)
    assert_type(tenant_setting.current(), pgd.Expr[int | None])
    strict_role = pgd.Role("app_user").require_settings(tenant_setting)
    assert_type(strict_role, pgd.Role)
    assert PoolMode.SESSION.value == "session"
    assert issubclass(pgd.OnCommitError, (pgd.PgdormError, ExceptionGroup))
    assert issubclass(pgd.OutcomeUnknownError, pgd.PgdormError)
    assert issubclass(pgd.WireTimeoutError, pgd.PgdormError)
    assert issubclass(pgd.InFailedSqlTransactionError, pgd.PostgresError)


async def check_pyright_runtime_surface(pool: pgd.Pool, dual: pgd.DualPool, role: pgd.Role) -> None:
    rep_pool = await pgd.doctor(pool)
    rep_dual = await pgd.doctor(dual, write_probe=True)
    assert_type(rep_pool, pgt.DoctorReport)
    assert_type(rep_dual, pgt.DoctorReport)

    scoped = pool.as_role(role)
    ro_count = await scoped.retry_transaction(lambda rtx: rtx.scalar(pgd.count()), read_only=True)
    rw_count = await scoped.retry_transaction(lambda tx: tx.scalar(pgd.count()))
    assert_type(ro_count, int)
    assert_type(rw_count, int)
    assert_type(await pool.get(Organization, 1), Organization | None)
    assert_type(await dual.get(Organization, 1), Organization | None)
    assert_type(await dual.exists(Organization, 1), bool)
    session_pool = await pgd.Pool.connect("postgresql://localhost/db", pool_mode=PoolMode.SESSION)
    assert_type(session_pool, pgd.Pool)


def test_pyright_surface_compiles_cleanly() -> None:
    check_pyright_surface()
    q_div = pgd.compile(
        pgd.select(Member).columns(
            (Member.points + 1500) // 2,
            Member.score // 2.5,
            pgd.percent_rank().over(order_by=Member.points.desc()),
            pgd.cume_dist().over(order_by=Member.points.desc()),
            pgd.sum(Member.points).over(
                order_by=Member.joined_at.asc(),
                frame=pgd.range_between(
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
