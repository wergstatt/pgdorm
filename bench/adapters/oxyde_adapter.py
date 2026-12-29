"""Oxyde (Rust core + Pydantic v2 + Tokio/sqlx) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import oxyde
from oxyde import (
    AsyncDatabase,
    F,
    Field,
    Index,
    Model,
    PoolSettings,
    atomic,
    create_tables,
    disconnect_all,
    execute_raw,
)
from pydantic import BaseModel, ConfigDict, TypeAdapter

from bench.adapters._common import (
    booking_dicts,
    charge_dicts,
    event_dicts,
    feed_item_dicts,
    rls_setup_ddl,
    tenant_item_dicts,
)
from bench.adapters.load_oxyde import OxLoadMixin, OxRoomStock
from bench.adapters.pg_native_oxyde import OxNativeMixin
from bench.adapters.stay_oxyde import OxStayMixin
from bench.adapters.workflow_oxyde import OxWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    TenantItemInput,
)

_PG_MAX_PARAMS = 60_000
_BULK_UPDATE_CHUNK = 2_000


class OxEvent(Model):
    door_event_id: int | None = Field(default=None, db_pk=True)
    category: str = Field(db_type="TEXT")
    code: int
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    active: bool
    recorded_at: datetime = Field(db_type="TIMESTAMPTZ")

    class Meta:
        is_table = True
        table_name = "door_event"
        indexes: ClassVar[list[Index]] = [
            Index(("recorded_at", "door_event_id"), name="idx_ox_door_event_keyset"),
        ]


class OxCheckoutBooking(Model):
    checkout_booking_id: int | None = Field(default=None, db_pk=True)
    reference_code: str = Field(db_type="TEXT")
    guest_name: str = Field(db_type="TEXT")
    nights: int
    total_eur: Decimal = Field(max_digits=12, decimal_places=2)
    charges: list[OxCheckoutCharge] = Field(db_reverse_fk="booking")

    class Meta:
        is_table = True
        table_name = "checkout_booking"


class OxCheckoutCharge(Model):
    checkout_charge_id: int | None = Field(default=None, db_pk=True)
    booking: OxCheckoutBooking | None = Field(
        default=None,
        db_column="checkout_booking_id",
        db_on_delete="CASCADE",
        db_index=True,
        db_nullable=False,
    )
    description: str = Field(db_type="TEXT")
    quantity: int
    unit_price: Decimal = Field(max_digits=12, decimal_places=2)

    class Meta:
        is_table = True
        table_name = "checkout_charge"


class OxFeedItem(Model):
    rate_feed_id: int | None = Field(default=None, db_pk=True)
    sku: str = Field(db_unique=True, db_type="TEXT")
    label: str = Field(db_type="TEXT")
    rate: Decimal = Field(max_digits=10, decimal_places=2)
    active: bool

    class Meta:
        is_table = True
        table_name = "rate_feed"


class OxTenantItem(Model):
    front_desk_note_id: int | None = Field(default=None, db_pk=True)
    tenant_id: str = Field(db_type="TEXT")
    code: str = Field(db_unique=True, db_type="TEXT")
    balance: Decimal = Field(max_digits=12, decimal_places=2)

    class Meta:
        is_table = True
        table_name = "front_desk_note"
        indexes: ClassVar[list[Index]] = [
            Index(("tenant_id", "code"), name="idx_front_desk_note_tenant_code"),
        ]


class _ChargeJsonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    checkout_charge_id: int
    description: str
    quantity: int
    unit_price: Decimal


class _BookingJsonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    checkout_booking_id: int
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal
    charges: list[_ChargeJsonOut]


_TA_OX_BOOKINGS = TypeAdapter(list[_BookingJsonOut])


def _dsn_with_search_path(dsn: str, schema: str) -> str:
    parts = urlsplit(dsn)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "options"]
    params.append(("options", f"-c search_path={schema}"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


_ = OxRoomStock


class OxydeAdapter(OxLoadMixin, OxNativeMixin, OxWorkflowMixin, OxStayMixin, OrmAdapter):
    name = "oxyde"
    label = "Oxyde"
    driver = "oxyde-core (sqlx)"
    _feed_item_cls = OxFeedItem

    def __init__(self) -> None:
        self._db: AsyncDatabase | None = None
        self._schema = ""

    def version(self) -> str:
        return oxyde.__version__

    async def connect(self, dsn: str, schema: str, *, max_size: int = 4) -> None:
        self._schema = schema
        self._db = AsyncDatabase(
            _dsn_with_search_path(dsn, schema),
            name="default",
            settings=PoolSettings(max_connections=max_size),
            overwrite=True,
        )
        await self._db.connect()

    async def setup_schema(self) -> None:
        assert self._db is not None
        await execute_raw(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE', client=self._db)
        await execute_raw(f'CREATE SCHEMA "{self._schema}"', client=self._db)
        await create_tables(self._db)
        for stmt in rls_setup_ddl(self._schema):
            await execute_raw(stmt, client=self._db)

    async def close(self) -> None:
        await disconnect_all()
        self._db = None

    async def clear_events(self) -> None:
        await OxEvent.objects.query().delete()

    async def clear_bookings(self) -> None:
        async with atomic():
            await OxCheckoutCharge.objects.query().delete()
            await OxCheckoutBooking.objects.query().delete()

    async def clear_feed_items(self) -> None:
        await OxFeedItem.objects.query().delete()

    async def clear_tenant_items(self) -> None:
        await OxTenantItem.objects.query().delete()

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        async with atomic():
            bks = await OxCheckoutBooking.objects.bulk_create(
                booking_dicts(items),
                batch_size=_PG_MAX_PARAMS // 4,
            )
            ids = [int(b.checkout_booking_id) for b in bks if b.checkout_booking_id is not None]
            await OxCheckoutCharge.objects.bulk_create(
                charge_dicts(ids, items),
                batch_size=_PG_MAX_PARAMS // 4,
            )

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        async with atomic():
            await OxFeedItem.objects.bulk_create(
                feed_item_dicts(rows),
                batch_size=_PG_MAX_PARAMS // 4,
            )

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        async with atomic():
            await OxTenantItem.objects.bulk_create(
                tenant_item_dicts(rows),
                batch_size=_PG_MAX_PARAMS // 3,
            )

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        async with atomic():
            bk = await OxCheckoutBooking.objects.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            assert bk.checkout_booking_id is not None
            await OxCheckoutCharge.objects.bulk_create(
                [
                    {
                        "checkout_booking_id": bk.checkout_booking_id,
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": c.unit_price,
                    }
                    for c in charges
                ]
            )
        return int(bk.checkout_booking_id), len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        async with atomic():
            await OxEvent.objects.bulk_create(
                event_dicts(rows),
                batch_size=_PG_MAX_PARAMS // 5,
            )
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        rows = await OxEvent.objects.filter(code__in=codes).all()
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        return await OxEvent.objects.order_by("door_event_id").all()

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[OxFeedItem] = []
        to_insert: list[dict[str, Any]] = []
        async with atomic():
            existing = {
                item.sku: item for item in await OxFeedItem.objects.filter(sku__in=skus).all()
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                    prev.label = row.label
                    prev.rate = row.rate
                    prev.active = row.active
                    to_update.append(prev)
                else:
                    deltas.append(("INSERT", row.sku, None, row.rate))
                    to_insert.append(
                        {
                            "sku": row.sku,
                            "label": row.label,
                            "rate": row.rate,
                            "active": row.active,
                        }
                    )
            for i in range(0, len(to_update), _BULK_UPDATE_CHUNK):
                await OxFeedItem.objects.bulk_update(
                    to_update[i : i + _BULK_UPDATE_CHUNK], ["label", "rate", "active"]
                )
            if to_insert:
                await OxFeedItem.objects.bulk_create(to_insert, batch_size=_PG_MAX_PARAMS // 4)
        return deltas

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        async with atomic():
            await execute_raw(
                "SELECT set_config('role', $1, true), set_config('app.tenant_id', $2, true)",
                [RLS_ROLE, tenant_id],
            )
            rows = await OxTenantItem.objects.order_by("front_desk_note_id").all()
            updated = await OxTenantItem.objects.filter(code=target_code).update(
                balance=F("balance") + delta, returning=True
            )
        return len(rows), Decimal(updated[0].balance)

    async def nested_json_bookings(self) -> bytes:
        bookings = await (
            OxCheckoutBooking.objects.prefetch("charges").order_by("checkout_booking_id").all()
        )
        return _TA_OX_BOOKINGS.dump_json(bookings)
