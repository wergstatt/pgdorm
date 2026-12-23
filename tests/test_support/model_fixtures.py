"""Reusable model fixtures for typed JSONB, extensions, PG 18 constraints, and policies."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

import pgdorm as pg
from pgdorm.enums import IndexMethod, OnDelete
from pgdorm.model import (
    BoolPredicate,
    Box,
    CustomType,
    Exclude,
    Extension,
    ExternalPartition,
    IndexAccessMethod,
    InfixOp,
    Interval,
    Point,
    TemporalForeignKey,
    Timestamp,
    jsonb,
)
from tests.test_support.dorm import Payment

PGVECTOR = Extension("vector", schema="public", version="0.8.0")
POSTGIS = Extension("postgis")
TIMESCALEDB = Extension("timescaledb")
CUSTOM_GIST = IndexAccessMethod("custom_gist", extension=POSTGIS)
HNSW = IndexAccessMethod("hnsw", extension=PGVECTOR)
L2_DIST = InfixOp("<->", returns=float, extension=PGVECTOR)
GEO_OVERLAP = InfixOp("&&", returns=bool, extension=POSTGIS)

type Vec8 = Annotated[str, CustomType("vector(8)", extension=PGVECTOR)]
type Polygon4326 = Annotated[str, CustomType("geometry(Polygon, 4326)", extension=POSTGIS)]


class ProfilePrefs(BaseModel):
    theme: str = "light"
    alerts: bool = True
    tags: list[str] = Field(default_factory=list)


@dataclass(frozen=True, kw_only=True, slots=True)
class AuditTag:
    source: str
    score: int = 1


class ClickPayload(BaseModel):
    kind: Literal["click"] = "click"
    target: str


class ViewPayload(BaseModel):
    kind: Literal["view"] = "view"
    seconds: int


type EventPayload = Annotated[ClickPayload | ViewPayload, Field(discriminator="kind")]
type PlainUnionPayload = ClickPayload | ViewPayload


class MemberProfile(pg.Table, schema="ext"):
    member_profile_id: pg.Col[int] = pg.pk()
    prefs: pg.Col[ProfilePrefs] = jsonb(index=True)
    opt_prefs: pg.Col[ProfilePrefs | None] = jsonb(default=None)
    audit: pg.Col[AuditTag] = jsonb(default_factory=lambda: AuditTag(source="cli"))
    opt_audit: pg.Col[AuditTag | None] = jsonb(default=None)
    payload: pg.Col[EventPayload] = jsonb()
    plain_union: pg.Col[PlainUnionPayload | None] = jsonb(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(pg.Index.col(cls.prefs, opclass="jsonb_path_ops"), using=IndexMethod.GIN),)


class MemberProfileNote(pg.Table, schema="ext"):
    member_profile_note_id: pg.Col[int] = pg.pk()
    member_profile_id: pg.Col[int] = pg.fk(MemberProfile, on_delete=OnDelete.CASCADE)
    body: pg.Col[str]


class VectorDoc(pg.Table, schema="ext"):
    vector_doc_id: pg.Col[int] = pg.pk()
    embedding: pg.Col[Vec8] = pg.col()
    bounds: pg.Col[Polygon4326] = pg.col()
    is_active: pg.Col[bool] = pg.col(default=True)

    @classmethod
    def __default_filter__(cls) -> BoolPredicate | None:
        return cls.is_active

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(
                pg.Index.col(cls.embedding, opclass="vector_l2_ops"),
                using=HNSW,
                where=cls.is_active,
                with_={
                    "m": 16,
                    "ef_construction": 64,
                    "fastupdate": False,
                    "enable_fast": True,
                    "ratio": 0.5,
                    "mode": "exact",
                    "label": "'v1'",
                },
            ),
            pg.Check(cls.is_active),
        )


class ScheduleSlot(pg.Table, schema="ext"):
    schedule_slot_id: pg.Col[int] = pg.pk()
    resource_id: pg.Col[int] = pg.col()
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.resource_id, cls.during),)


class ScheduleBooking(pg.Table, schema="ext"):
    schedule_booking_id: pg.Col[int] = pg.pk()
    resource_id: pg.Col[int] = pg.col()
    during: pg.Col[pg.Range[date]] = pg.col()
    confirmed: pg.Col[bool] = pg.col(default=True)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            TemporalForeignKey(
                (cls.resource_id, cls.during),
                (ScheduleSlot.resource_id, ScheduleSlot.during),
                on_delete=OnDelete.NO_ACTION,
            ),
            Exclude(
                (cls.resource_id, "="),
                (cls.during, "&&"),
                using=IndexMethod.GIST,
                where=cls.confirmed,
            ),
        )


class RangeOnlySlot(pg.Table, schema="ext"):
    range_only_slot_id: pg.Col[int] = pg.pk()
    span: pg.Col[pg.Range[date]] = pg.col()
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.span, cls.during),)


class RangeOnlyBooking(pg.Table, schema="ext"):
    range_only_booking_id: pg.Col[int] = pg.pk()
    span: pg.Col[pg.Range[date]] = pg.col()
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            TemporalForeignKey(
                (cls.span, cls.during),
                (RangeOnlySlot.span, RangeOnlySlot.during),
                on_delete=OnDelete.NO_ACTION,
            ),
            Exclude((cls.during, "&&"), using=IndexMethod.GIST),
        )


class GeoRegion(pg.Table, schema="ext"):
    geo_region_id: pg.Col[int] = pg.pk()
    bounds: pg.Col[Polygon4326] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (Exclude((cls.bounds, GEO_OVERLAP), using=CUSTOM_GIST),)


class MetricSample(pg.Table, schema="ext"):
    metric_sample_id: pg.Col[int] = pg.pk()
    recorded_at: pg.Col[datetime] = pg.partition_key()
    temp_c: pg.Col[float] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (ExternalPartition(TIMESCALEDB, cls.recorded_at),)


class MetricSampleByName(pg.Table, schema="ext"):
    metric_sample_by_name_id: pg.Col[int] = pg.pk()
    recorded_at: pg.Col[datetime] = pg.partition_key()
    temp_c: pg.Col[float] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (ExternalPartition(TIMESCALEDB, "recorded_at"),)


class InheritedPolicyBase(pg.Table, abstract=True, schema="ext", rls=True):
    tenant_id: pg.Col[int] = pg.col(index=True)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (pg.Policy("base_tenant_iso", using=cls.tenant_id == 1),)


class InheritedPolicyChild(InheritedPolicyBase):
    inherited_policy_child_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()


class InheritedPolicyOptOut(InheritedPolicyBase, rls=False):
    inherited_policy_opt_out_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()


class TrigramDoc(pg.Table, schema="ext"):
    trigram_doc_id: pg.Col[int] = pg.pk()
    title: pg.Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(pg.Index.col(cls.title, opclass="gin_trgm_ops"), using=IndexMethod.GIN),)


PGVECTOR_ALT = Extension("vector", schema="public", version="0.9.0")
type Vec4Alt = Annotated[str, CustomType("vector(4)", extension=PGVECTOR_ALT)]


class AltVectorDoc(pg.Table, schema="ext"):
    alt_vector_doc_id: pg.Col[int] = pg.pk()
    embedding: pg.Col[Vec4Alt] = pg.col()


class BadAbstractPolicyBase(pg.Table, abstract=True, schema="ext"):
    __policies__ = staticmethod(lambda: ())


class ExtItemKindType(pg.TypeTable, schema="ext"):
    PRIMARY = 1


class ExtItemBase(pg.Table, schema="ext"):
    ext_item_base_id: pg.Col[int] = pg.pk()
    ext_item_kind_type_id: pg.Col[ExtItemKindType] = pg.discriminator(ExtItemKindType)


type ClickAlias = ClickPayload
type AnnotatedUnionPayload = Annotated[ClickAlias, "meta"] | ViewPayload


class AliasedJsonbDoc(pg.Table, schema="ext"):
    aliased_jsonb_doc_id: pg.Col[int] = pg.pk()
    payload: pg.Col[AnnotatedUnionPayload] = jsonb()
    bare_prefs: ProfilePrefs = jsonb(default_factory=ProfilePrefs)


class CollatedEntry(pg.Table, schema="public"):
    collated_entry_id: pg.Col[int] = pg.pk()
    label: pg.Col[Annotated[str, pg.Collate("C")]]
    icu_label: pg.Col[Annotated[str, pg.MaxLen(32), pg.Collate('"en-US-x-icu"')]]
    alt_label: pg.Col[Annotated[str, pg.Collate("pg_catalog.C")]]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(
                pg.Index.col(pg.func("lower", cls.label), opclass="gin_trgm_ops"),
                using=pg.enums.IndexMethod.GIN,
            ),
        )


class ExcludeEventA(pg.Table, schema="sch_a"):
    exclude_event_a_id: pg.Col[int] = pg.pk()
    room_code: pg.Col[str]
    span: pg.Col[pg.Range[int]]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Exclude((cls.room_code, "="), (cls.span, "&&")),)


class SameNameA:
    class SharedRow(pg.Table, schema="sch_a"):
        shared_row_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col(unique=True)


class SameNameB:
    class SharedRow(pg.Table, schema="sch_b"):
        shared_row_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col(unique=True)


class SlotHold(pg.Table, schema="booking_s"):
    slot_hold_id: pg.Col[int] = pg.pk()
    room_code: pg.Col[str] = pg.col(unique=True)
    span: pg.Col[pg.Range[int]]


class ExplicitNoneFilterTable(pg.Table, schema="public"):
    explicit_none_filter_table_id: pg.Col[int] = pg.pk()
    __default_filter__ = None


class DormBulletin(pg.Table, schema="ext"):
    dorm_bulletin_id: pg.Col[int] = pg.pk()
    slug: pg.Col[str] = pg.col(unique=True)
    title: pg.Col[str]
    view_count: pg.Col[int] = pg.col(default=0)
    heartbeat_seq: pg.Col[int] = pg.col(default=0)
    updated_at: pg.Col[datetime] = pg.updated_at(ignore=("view_count", "heartbeat_seq"))


# --- doc:soft_delete_default_filter ---
class SoftDeleteMixin(pg.Table, abstract=True):
    deleted_at: pg.Col[datetime | None] = pg.col(default=None)

    @classmethod
    def __default_filter__(cls) -> pg.Expr[bool]:
        return cls.deleted_at.is_null()


class SoftDeleteNote(SoftDeleteMixin, schema="app"):
    soft_delete_note_id: pg.Col[int] = pg.pk()
    body: pg.Col[str]


async def manage_soft_deleted_notes(
    pool: pg.Pool, note_id: int
) -> tuple[list[SoftDeleteNote], list[SoftDeleteNote]]:
    # Automatically applied on SELECT, JOIN, UPDATE, DELETE, and FROM/USING sources:
    active = await pool.all(pg.select(SoftDeleteNote))

    # Soft-delete via explicit UPDATE (zero hidden DELETE interception):
    await pool.execute(
        pg.update(SoftDeleteNote)
        .where(SoftDeleteNote.soft_delete_note_id == note_id)
        .set(deleted_at=pg.now())
    )

    # Explicit, auditable bypass (never bypasses STI discriminator scopes):
    all_notes = await pool.all(pg.select(SoftDeleteNote).unfiltered(reason="admin_audit"))
    return active, all_notes


# --- /doc:soft_delete_default_filter ---


class ScalarTypeFixture(pg.Table, schema="ext"):
    scalar_type_fixture_id: pg.Col[int] = pg.pk()
    raw_bytes: pg.Col[bytes]
    external_uuid: pg.Col[UUID]
    starts_at: pg.Col[time]
    naive_ts: pg.Col[Timestamp]
    elapsed: pg.Col[timedelta]
    calendar_span: pg.Col[Interval]
    naive_window: pg.Col[pg.Range[Timestamp]]
    utc_window: pg.Col[pg.Range[datetime]]
    amount_band: pg.Col[pg.Range[Decimal]]
    labels: pg.Col[list[str]]
    client_ip: pg.Col[IPv4Address]
    subnet: pg.Col[IPv4Network]
    location: pg.Col[Point]
    bounds: pg.Col[Box]
    one_char: pg.Col[Annotated[str, pg.MaxLen(1)]]
    short_email: pg.Col[Annotated[str, pg.MaxLen(10)]]
    tiny_email: pg.Col[Annotated[str, pg.MaxLen(4)]]
    uniq_num: pg.Col[int] = pg.col(unique=True)
    uniq_ratio: pg.Col[float] = pg.col(unique=True)
    plain_dec: pg.Col[Decimal]
    opt_note: pg.Col[str | None]


class PaymentNote(pg.Table, schema="ext"):
    payment_note_id: pg.Col[int] = pg.pk()
    payment_id: pg.Col[int] = pg.fk(Payment, on_delete=OnDelete.CASCADE)
    body: pg.Col[str]
