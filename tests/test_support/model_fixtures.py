"""Reusable model fixtures for typed JSONB, extensions, PG 18 constraints, and policies."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum
from ipaddress import IPv4Address, IPv4Network
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

import pgdorm as pgd
from pgdorm.enums import GeneratedMode, IndexMethod, OnDelete, PartitionStrategy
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
from tests.test_support.dorm import Guest, LowerEmail, Payment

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


class MemberProfile(pgd.Table, schema="ext"):
    member_profile_id: pgd.Col[int] = pgd.pk()
    prefs: pgd.Col[ProfilePrefs] = jsonb()
    opt_prefs: pgd.Col[ProfilePrefs | None] = jsonb(default=None)
    audit: pgd.Col[AuditTag] = jsonb(default_factory=lambda: AuditTag(source="cli"))
    opt_audit: pgd.Col[AuditTag | None] = jsonb(default=None)
    payload: pgd.Col[EventPayload] = jsonb()
    plain_union: pgd.Col[PlainUnionPayload | None] = jsonb(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(pgd.Index.col(cls.prefs, opclass="jsonb_path_ops"), using=IndexMethod.GIN),
        )


class MemberProfileNote(pgd.Table, schema="ext"):
    member_profile_note_id: pgd.Col[int] = pgd.pk()
    member_profile_id: pgd.Col[int] = pgd.fk(MemberProfile, on_delete=OnDelete.CASCADE)
    body: pgd.Col[str]


class VectorDoc(pgd.Table, schema="ext"):
    vector_doc_id: pgd.Col[int] = pgd.pk()
    embedding: pgd.Col[Vec8] = pgd.col()
    bounds: pgd.Col[Polygon4326] = pgd.col()
    is_active: pgd.Col[bool] = pgd.col(default=True)

    @classmethod
    def __default_filter__(cls) -> BoolPredicate | None:
        return cls.is_active

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(
                pgd.Index.col(cls.embedding, opclass="vector_l2_ops"),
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
            pgd.Check(cls.is_active),
        )


class ScheduleSlot(pgd.Table, schema="ext"):
    schedule_slot_id: pgd.Col[int] = pgd.pk()
    resource_id: pgd.Col[int] = pgd.col()
    during: pgd.Col[pgd.types.Range[date]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.resource_id, cls.during),)


class ScheduleBooking(pgd.Table, schema="ext"):
    schedule_booking_id: pgd.Col[int] = pgd.pk()
    resource_id: pgd.Col[int] = pgd.col()
    during: pgd.Col[pgd.types.Range[date]] = pgd.col()
    confirmed: pgd.Col[bool] = pgd.col(default=True)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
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


class RangeOnlySlot(pgd.Table, schema="ext"):
    range_only_slot_id: pgd.Col[int] = pgd.pk()
    span: pgd.Col[pgd.types.Range[date]] = pgd.col()
    during: pgd.Col[pgd.types.Range[date]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.span, cls.during),)


class RangeOnlyBooking(pgd.Table, schema="ext"):
    range_only_booking_id: pgd.Col[int] = pgd.pk()
    span: pgd.Col[pgd.types.Range[date]] = pgd.col()
    during: pgd.Col[pgd.types.Range[date]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            TemporalForeignKey(
                (cls.span, cls.during),
                (RangeOnlySlot.span, RangeOnlySlot.during),
                on_delete=OnDelete.NO_ACTION,
            ),
            Exclude((cls.during, "&&"), using=IndexMethod.GIST),
        )


class GeoRegion(pgd.Table, schema="ext"):
    geo_region_id: pgd.Col[int] = pgd.pk()
    bounds: pgd.Col[Polygon4326] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (Exclude((cls.bounds, GEO_OVERLAP), using=CUSTOM_GIST),)


class MetricSample(pgd.Table, schema="ext"):
    metric_sample_id: pgd.Col[int] = pgd.pk()
    recorded_at: pgd.Col[datetime] = pgd.partition_key()
    temp_c: pgd.Col[float] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (ExternalPartition(TIMESCALEDB, cls.recorded_at),)


class MetricSampleByName(pgd.Table, schema="ext"):
    metric_sample_by_name_id: pgd.Col[int] = pgd.pk()
    recorded_at: pgd.Col[datetime] = pgd.partition_key()
    temp_c: pgd.Col[float] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (ExternalPartition(TIMESCALEDB, "recorded_at"),)


class InheritedPolicyBase(pgd.Table, abstract=True, schema="ext", rls=True):
    tenant_id: pgd.Col[int] = pgd.col(index=True)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (pgd.Policy("base_tenant_iso", using=cls.tenant_id == 1),)


class InheritedPolicyChild(InheritedPolicyBase):
    inherited_policy_child_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()


class InheritedPolicyOptOut(InheritedPolicyBase, rls=False):
    inherited_policy_opt_out_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()


class TrigramDoc(pgd.Table, schema="ext"):
    trigram_doc_id: pgd.Col[int] = pgd.pk()
    title: pgd.Col[str] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(pgd.Index.col(cls.title, opclass="gin_trgm_ops"), using=IndexMethod.GIN),)


PGVECTOR_ALT = Extension("vector", schema="public", version="0.9.0")
type Vec4Alt = Annotated[str, CustomType("vector(4)", extension=PGVECTOR_ALT)]


class AltVectorDoc(pgd.Table, schema="ext"):
    alt_vector_doc_id: pgd.Col[int] = pgd.pk()
    embedding: pgd.Col[Vec4Alt] = pgd.col()


class BadAbstractPolicyBase(pgd.Table, abstract=True, schema="ext"):
    __policies__ = staticmethod(lambda: ())


class ExtItemKindType(pgd.TypeTable, schema="ext"):
    PRIMARY = 1


class ExtItemBase(pgd.Table, schema="ext"):
    ext_item_base_id: pgd.Col[int] = pgd.pk()
    ext_item_kind_type_id: pgd.Col[ExtItemKindType] = pgd.discriminator(ExtItemKindType)


type ClickAlias = ClickPayload
type AnnotatedUnionPayload = Annotated[ClickAlias, "meta"] | ViewPayload


class AliasedJsonbDoc(pgd.Table, schema="ext"):
    aliased_jsonb_doc_id: pgd.Col[int] = pgd.pk()
    payload: pgd.Col[AnnotatedUnionPayload] = jsonb()
    bare_prefs: ProfilePrefs = jsonb(default_factory=ProfilePrefs)


class CollatedEntry(pgd.Table, schema="public"):
    collated_entry_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[Annotated[str, pgd.types.Collate("C")]]
    icu_label: pgd.Col[Annotated[str, pgd.types.MaxLen(32), pgd.types.Collate('"en-US-x-icu"')]]
    alt_label: pgd.Col[Annotated[str, pgd.types.Collate("pg_catalog.C")]]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(
                pgd.Index.col(pgd.func("lower", cls.label), opclass="gin_trgm_ops"),
                using=pgd.enums.IndexMethod.GIN,
            ),
        )


class ExcludeEventA(pgd.Table, schema="sch_a"):
    exclude_event_a_id: pgd.Col[int] = pgd.pk()
    room_code: pgd.Col[str]
    span: pgd.Col[pgd.types.Range[int]]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Exclude((cls.room_code, "="), (cls.span, "&&")),)


class SameNameA:
    class SharedRow(pgd.Table, schema="sch_a"):
        shared_row_id: pgd.Col[int] = pgd.pk()
        code: pgd.Col[str] = pgd.col(unique=True)


class SameNameB:
    class SharedRow(pgd.Table, schema="sch_b"):
        shared_row_id: pgd.Col[int] = pgd.pk()
        code: pgd.Col[str] = pgd.col(unique=True)


class SlotHold(pgd.Table, schema="booking_s"):
    slot_hold_id: pgd.Col[int] = pgd.pk()
    room_code: pgd.Col[str] = pgd.col(unique=True)
    span: pgd.Col[pgd.types.Range[int]]


class ExplicitNoneFilterTable(pgd.Table, schema="public"):
    explicit_none_filter_table_id: pgd.Col[int] = pgd.pk()
    __default_filter__ = None


class DormBulletin(pgd.Table, schema="ext"):
    dorm_bulletin_id: pgd.Col[int] = pgd.pk()
    slug: pgd.Col[str] = pgd.col(unique=True)
    title: pgd.Col[str]
    view_count: pgd.Col[int] = pgd.col(default=0)
    heartbeat_seq: pgd.Col[int] = pgd.col(default=0)
    updated_at: pgd.Col[datetime] = pgd.updated_at(ignore=("view_count", "heartbeat_seq"))


# --- doc:soft_delete_default_filter ---
class SoftDeleteMixin(pgd.Table, abstract=True):
    deleted_at: pgd.Col[datetime | None] = pgd.col(default=None)

    @classmethod
    def __default_filter__(cls) -> pgd.Expr[bool]:
        return cls.deleted_at.is_null()


class SoftDeleteNote(SoftDeleteMixin, schema="app"):
    soft_delete_note_id: pgd.Col[int] = pgd.pk()
    body: pgd.Col[str]


async def manage_soft_deleted_notes(
    pool: pgd.Pool, note_id: int
) -> tuple[list[SoftDeleteNote], list[SoftDeleteNote]]:
    # Automatically applied on SELECT, JOIN, UPDATE, DELETE, and FROM/USING sources:
    active = await pool.all(pgd.select(SoftDeleteNote))

    # Soft-delete via explicit UPDATE (zero hidden DELETE interception):
    await pool.execute(
        pgd.update(SoftDeleteNote)
        .where(SoftDeleteNote.soft_delete_note_id == note_id)
        .set(deleted_at=pgd.fn.now())
    )

    # Explicit, auditable bypass (never bypasses STI discriminator scopes):
    all_notes = await pool.all(pgd.select(SoftDeleteNote).unfiltered(reason="admin_audit"))
    return active, all_notes


# --- /doc:soft_delete_default_filter ---


class ScalarTypeFixture(pgd.Table, schema="ext"):
    scalar_type_fixture_id: pgd.Col[int] = pgd.pk()
    raw_bytes: pgd.Col[bytes]
    external_uuid: pgd.Col[UUID]
    starts_at: pgd.Col[time]
    naive_ts: pgd.Col[Timestamp]
    elapsed: pgd.Col[timedelta]
    calendar_span: pgd.Col[Interval]
    naive_window: pgd.Col[pgd.types.Range[Timestamp]]
    utc_window: pgd.Col[pgd.types.Range[datetime]]
    amount_band: pgd.Col[pgd.types.Range[Decimal]]
    labels: pgd.Col[list[str]]
    client_ip: pgd.Col[IPv4Address]
    subnet: pgd.Col[IPv4Network]
    location: pgd.Col[Point]
    bounds: pgd.Col[Box]
    one_char: pgd.Col[Annotated[str, pgd.types.MaxLen(1)]]
    short_email: pgd.Col[Annotated[str, pgd.types.MaxLen(10)]]
    tiny_email: pgd.Col[Annotated[str, pgd.types.MaxLen(4)]]
    uniq_num: pgd.Col[int] = pgd.col(unique=True)
    uniq_ratio: pgd.Col[float] = pgd.col(unique=True)
    plain_dec: pgd.Col[Decimal]
    opt_note: pgd.Col[str | None]


class PaymentNote(pgd.Table, schema="ext"):
    payment_note_id: pgd.Col[int] = pgd.pk()
    payment_id: pgd.Col[int] = pgd.fk(Payment, on_delete=OnDelete.CASCADE)
    body: pgd.Col[str]


class InlineGeneratedItem(pgd.Table, schema="ext"):
    inline_generated_item_id: pgd.Col[int] = pgd.pk()
    first_name: pgd.Col[str]
    last_name: pgd.Col[str]
    qty: pgd.Col[int]
    unit_cents: pgd.Col[int]
    label_virtual: pgd.Col[str] = pgd.generated(
        lambda t: t.first_name.concat(" ").concat(t.last_name)
    )
    total_stored: pgd.Col[int] = pgd.generated(
        lambda t: t.qty * t.unit_cents, mode=GeneratedMode.STORED
    )


class InlineRangePartLog(pgd.Table, schema="ext"):
    inline_range_part_log_id: pgd.Col[int] = pgd.pk()
    occurred_at: pgd.Col[datetime] = pgd.partition_key(PartitionStrategy.RANGE)
    message: pgd.Col[str]


class InlineListPartNote(pgd.Table, schema="ext"):
    inline_list_part_note_id: pgd.Col[int] = pgd.pk()
    region_code: pgd.Col[str] = pgd.partition_key(strategy=PartitionStrategy.LIST)
    body: pgd.Col[str]


class InlineHashFkPartEvent(pgd.Table, schema="ext"):
    inline_hash_fk_part_event_id: pgd.Col[int] = pgd.pk()
    guest_id: pgd.Col[int] = pgd.partition_key(
        Guest, on_delete=OnDelete.CASCADE, strategy=PartitionStrategy.HASH
    )
    tag: pgd.Col[str]


class ReadParityKindType(pgd.TypeTable, schema="ext"):
    CARD = 1
    BANK = 2


class ReadParityParent(pgd.Table, schema="ext"):
    read_parity_parent_id: pgd.Col[int] = pgd.pk()
    code: pgd.Col[Annotated[str, LowerEmail()]]
    prefs: pgd.Col[ProfilePrefs] = jsonb()
    price: pgd.Col[Decimal]
    stay: pgd.Col[timedelta]
    calendar_span: pgd.Col[Interval]
    tags: pgd.Col[list[str]]
    read_parity_kind_type_id: pgd.Col[ReadParityKindType] = pgd.fk(
        ReadParityKindType, on_delete=OnDelete.RESTRICT
    )
    maybe: pgd.Col[Annotated[str, LowerEmail()] | None] = pgd.col(default=None)


class ReadParityChild(pgd.Table, schema="ext"):
    read_parity_child_id: pgd.Col[int] = pgd.pk()
    read_parity_parent_id: pgd.Col[int] = pgd.fk(ReadParityParent, on_delete=OnDelete.CASCADE)
    label: pgd.Col[Annotated[str, LowerEmail()]]
    price: pgd.Col[Decimal]
    stay: pgd.Col[timedelta]
    calendar_span: pgd.Col[Interval]
    prefs: pgd.Col[ProfilePrefs] = jsonb()
    read_parity_kind_type_id: pgd.Col[ReadParityKindType] = pgd.fk(
        ReadParityKindType, on_delete=OnDelete.RESTRICT
    )


class ReadParityPay(pgd.Table, schema="ext"):
    read_parity_pay_id: pgd.Col[int] = pgd.pk()
    read_parity_kind_type_id: pgd.Col[ReadParityKindType] = pgd.discriminator(ReadParityKindType)
    ref: pgd.Col[Annotated[str, LowerEmail()]]
    prefs: pgd.Col[ProfilePrefs] = jsonb()
    stay: pgd.Col[timedelta]
    calendar_span: pgd.Col[Interval]


class ReadParityCardPay(ReadParityPay, variant=ReadParityKindType.CARD):
    last4: pgd.Col[str]
    pin: pgd.Col[str] = pgd.col(secret=True)


class ReadParityBankPay(ReadParityPay, variant=ReadParityKindType.BANK):
    iban: pgd.Col[Annotated[str, LowerEmail()]]


class IncludeParityParent(pgd.Table, schema="ext"):
    include_parity_parent_id: pgd.Col[int] = pgd.pk()
    name: pgd.Col[str]


class IncludeParityItem(pgd.Table, schema="ext"):
    include_parity_item_id: pgd.Col[int] = pgd.pk()
    include_parity_parent_id: pgd.Col[int] = pgd.fk(IncludeParityParent, on_delete=OnDelete.CASCADE)
    code: pgd.Col[Annotated[str, LowerEmail()]]
    prefs: pgd.Col[ProfilePrefs] = jsonb()
    amount: pgd.Col[Decimal]
    ratio: pgd.Col[float]
    stay: pgd.Col[timedelta]
    cal_span: pgd.Col[Interval]
    raw_bytes: pgd.Col[bytes]
    uid: pgd.Col[UUID]
    host_ip: pgd.Col[IPv4Address]
    net_cidr: pgd.Col[IPv4Network]
    on_date: pgd.Col[date]
    at_time: pgd.Col[time]
    read_parity_kind_type_id: pgd.Col[ReadParityKindType] = pgd.fk(
        ReadParityKindType, on_delete=OnDelete.RESTRICT
    )
    tags: pgd.Col[list[str]]
    opt_ints: pgd.Col[list[int] | None] = pgd.col(default=None)
    fees: pgd.Col[list[Decimal]]
    stamps: pgd.Col[list[datetime]]
    uids: pgd.Col[list[UUID]]
    blobs: pgd.Col[list[bytes]]
    spans: pgd.Col[list[pgd.types.Range[int]]]
    pts: pgd.Col[list[Point]]
    bxs: pgd.Col[list[Box]]


class IncludeParityLink(pgd.Table, schema="ext"):
    include_parity_link_id: pgd.Col[int] = pgd.pk()
    include_parity_parent_id: pgd.Col[int] = pgd.fk(IncludeParityParent, on_delete=OnDelete.CASCADE)
    include_parity_item_id: pgd.Col[int] = pgd.fk(IncludeParityItem, on_delete=OnDelete.CASCADE)


class IncludeDistinctItem(pgd.Table, schema="ext"):
    include_distinct_item_id: pgd.Col[int] = pgd.pk()
    include_parity_parent_id: pgd.Col[int] = pgd.fk(IncludeParityParent, on_delete=OnDelete.CASCADE)
    amount: pgd.Col[Decimal]
    tags: pgd.Col[list[str]]
    opt_ints: pgd.Col[list[int] | None] = pgd.col(default=None)


class IndexOrderEdgeItem(pgd.Table, schema="ext"):
    index_order_edge_item_id: pgd.Col[int] = pgd.pk()
    description: pgd.Col[str]
    desc_note: pgd.Col[str]
    nulls_first: pgd.Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.Index, ...]:
        return (
            pgd.Index(cls.description),
            pgd.Index(cls.desc_note),
            pgd.Index(cls.nulls_first),
            pgd.Index(
                pgd.Index.asc(cls.description, nulls_first=True),
                pgd.Index.desc(cls.desc_note),
                pgd.Index.desc(cls.nulls_first, nulls_last=True),
                name="ix_edge_all_orders",
            ),
            pgd.Index(pgd.func("lower", cls.description), name="ix_edge_expr_asc"),
            pgd.Index(
                pgd.Index.desc(pgd.func("lower", cls.desc_note)),
                pgd.Index.desc(pgd.func("lower", cls.nulls_first), nulls_last=True),
                pgd.Index.asc(pgd.func("lower", cls.description), nulls_first=True),
                name="ix_edge_expr_orders",
            ),
        )


class PgStatActivity(pgd.Table, schema="pg_catalog", read_only=True):
    pid: pgd.Col[int] = pgd.pk()
    datname: pgd.Col[str | None] = pgd.col(default=None)
    state: pgd.Col[str | None] = pgd.col(default=None)


# --- doc:timescaledb_hypertable_fk ---
class TsSensor(pgd.Table, schema="ts"):
    ts_sensor_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]


class TsMetric(pgd.Table, schema="ts"):
    ts_metric_id: pgd.Col[int] = pgd.pk()
    ts_sensor_id: pgd.Col[int] = pgd.fk(TsSensor, on_delete=OnDelete.CASCADE)
    recorded_at: pgd.Col[datetime] = pgd.partition_key()
    celsius: pgd.Col[float]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.ExternalPartition(TIMESCALEDB, cls.recorded_at),
            pgd.Index(pgd.Index.desc(cls.recorded_at)),
        )


async def convert_metric_hypertable(tx: pgd.Transaction) -> None:
    await tx.execute(
        pgd.select_expr(
            pgd.func(
                "create_hypertable",
                pgd.lit("ts.ts_metric").cast("regclass", returns=int),
                pgd.lit("recorded_at"),
                named={"create_default_indexes": False, "if_not_exists": True},
            )
        )
    )


# --- /doc:timescaledb_hypertable_fk ---


class PartIntRangeTable(pgd.Table, schema="ext"):
    part_int_range_table_id: pgd.Col[int] = pgd.pk()
    bucket: pgd.Col[int] = pgd.partition_key(PartitionStrategy.RANGE)


class PartIntListTable(pgd.Table, schema="ext"):
    part_int_list_table_id: pgd.Col[int] = pgd.pk()
    shard: pgd.Col[int] = pgd.partition_key(PartitionStrategy.LIST)


class PartDecimalRangeTable(pgd.Table, schema="ext"):
    part_decimal_range_table_id: pgd.Col[int] = pgd.pk()
    amount: pgd.Col[Decimal] = pgd.partition_key(PartitionStrategy.RANGE)


class PartTimestampRangeTable(pgd.Table, schema="ext"):
    part_timestamp_range_table_id: pgd.Col[int] = pgd.pk()
    recorded_at: pgd.Col[Timestamp] = pgd.partition_key(PartitionStrategy.RANGE)


class PartDateRangeTable(pgd.Table, schema="ext"):
    part_date_range_table_id: pgd.Col[int] = pgd.pk()
    day: pgd.Col[date] = pgd.partition_key(PartitionStrategy.RANGE)


class PartUuidListTable(pgd.Table, schema="ext"):
    part_uuid_list_table_id: pgd.Col[int] = pgd.pk()
    tenant_uid: pgd.Col[UUID] = pgd.partition_key(PartitionStrategy.LIST)


class PartBoolListTable(pgd.Table, schema="ext"):
    part_bool_list_table_id: pgd.Col[int] = pgd.pk()
    active: pgd.Col[bool] = pgd.partition_key(PartitionStrategy.LIST)


@dataclass(frozen=True, kw_only=True, slots=True)
class Money:
    cents: int


class MoneyType(pgd.types.TypeDecorator[Money, int]):
    impl = "int8"

    def process_bind_param(self, value: Money) -> int:
        return value.cents

    def process_result_value(self, value: int) -> Money:
        return Money(cents=value)


class LevelEnum(IntEnum):
    LOW = 1
    MED = 2
    HIGH = 3


class DecoratedArrayItem(pgd.Table, schema="ext"):
    decorated_array_item_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[Annotated[str, LowerEmail()]]
    price: pgd.Col[Annotated[Money, MoneyType()]]
    parts: pgd.Col[list[Annotated[Money, MoneyType()]]]
    levels: pgd.Col[list[LevelEnum]]
    opt_email: pgd.Col[Annotated[str, LowerEmail()] | None] = pgd.col(default=None)


class SoftDeletePay(SoftDeleteMixin, schema="ext"):
    soft_delete_pay_id: pgd.Col[int] = pgd.pk()
    read_parity_kind_type_id: pgd.Col[ReadParityKindType] = pgd.discriminator(ReadParityKindType)
    ref: pgd.Col[str] = pgd.col(unique=True)
    status: pgd.Col[str] = pgd.col(default="active")


class SoftDeleteCardPay(SoftDeletePay, variant=ReadParityKindType.CARD):
    last4: pgd.Col[str] = pgd.col(default="0000")


class SoftDeleteBankPay(SoftDeletePay, variant=ReadParityKindType.BANK):
    iban: pgd.Col[str] = pgd.col(default="DE00")
