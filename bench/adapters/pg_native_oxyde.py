"""PostgreSQL-native expansion benchmarks mixin for Oxyde."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID

from oxyde import Field, Index, Model, Q, atomic, execute_raw

from bench.adapters.pg_native_sa import (
    SaBookingM2mOut,
    _BookingCoreOut,
    _DormOut,
    _GuestOut,
    _PaymentOut,
    _RoomOut,
)
from bench.adapters.stay_oxyde import (
    OxBooking,
    OxDormitory,
    OxGuest,
    OxPayment,
    OxRoomAssignment,
)
from bench.dataset import AuditEnvelopeInput, EnvelopePayload, FeedItemInput, FeedUpdateInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus

_PG_MAX_PARAMS = 60_000


class OxJobTask(Model):
    job_task_id: int | None = Field(default=None, db_pk=True)
    queue_name: str = Field(db_type="TEXT")
    payload: str = Field(db_type="TEXT")
    claimed_by: str | None = Field(default=None, db_type="TEXT")
    state_code: int = 0

    class Meta:
        is_table = True
        table_name = "job_task"
        indexes: ClassVar[list[Index]] = [
            Index(("queue_name", "state_code", "job_task_id"), name="idx_ox_job_task_queue"),
        ]


class OxTariffQuote(Model):
    tariff_quote_id: int | None = Field(default=None, db_pk=True)
    site_num: int
    effective_at: datetime = Field(db_type="TIMESTAMPTZ")
    nightly_rate: Decimal = Field(max_digits=10, decimal_places=2)

    class Meta:
        is_table = True
        table_name = "tariff_quote"
        indexes: ClassVar[list[Index]] = [
            Index(("site_num", "effective_at"), name="idx_ox_tariff_quote_site_eff"),
        ]


class OxAuditEnvelope(Model):
    audit_envelope_id: int | None = Field(default=None, db_pk=True)
    trace_id: UUID
    source: str = Field(db_type="TEXT")
    severity: int
    tags: list[str]
    payload: Any = Field(db_type="JSONB")
    created_at: datetime = Field(db_type="TIMESTAMPTZ")

    class Meta:
        is_table = True
        table_name = "audit_envelope"
        indexes: ClassVar[list[Index]] = [
            Index(("source", "severity"), name="idx_ox_audit_envelope_src_sev"),
        ]


class OxBookingCompanion(Model):
    booking_companion_id: int | None = Field(default=None, db_pk=True)
    booking: OxBooking | None = Field(
        default=None,
        db_column="booking_id",
        db_on_delete="CASCADE",
        db_index=True,
        db_nullable=False,
    )
    guest: OxGuest | None = Field(
        default=None,
        db_column="guest_id",
        db_on_delete="CASCADE",
        db_index=True,
        db_nullable=False,
    )

    class Meta:
        is_table = True
        table_name = "booking_companion"


def _build_conflict_insert_sql(n_rows: int) -> str:
    placeholders = ", ".join(
        f"(${i * 4 + 1}, ${i * 4 + 2}, ${i * 4 + 3}::numeric, ${i * 4 + 4})" for i in range(n_rows)
    )
    return (
        f"INSERT INTO rate_feed (sku, label, rate, active) VALUES {placeholders} "  # noqa: S608
        "ON CONFLICT (sku) DO NOTHING"
    )


class OxNativeMixin:
    _feed_item_cls: Any

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        skus = [r.sku for r in batch]
        chunk_size = _PG_MAX_PARAMS // 4
        async with atomic():
            for i in range(0, len(batch), chunk_size):
                chunk = batch[i : i + chunk_size]
                params: list[Any] = []
                for r in chunk:
                    params.extend((r.sku, r.label, r.rate, r.active))
                await execute_raw(_build_conflict_insert_sql(len(chunk)), params)
            rows = await (
                self._feed_item_cls.objects.filter(sku__in=skus)
                .values_list("rate_feed_id", "sku")
                .all()
            )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        await OxJobTask.objects.query().delete()

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        async with atomic():
            await OxJobTask.objects.bulk_create(
                [
                    {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
                    for t in tasks
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )

    async def reset_claimed_tasks(self) -> None:
        await OxJobTask.objects.exclude(state_code=0).update(claimed_by=None, state_code=0)

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        async with atomic():
            id_rows = await execute_raw(
                "SELECT job_task_id FROM job_task "
                "WHERE queue_name = $1 AND state_code = 0 "
                "ORDER BY job_task_id LIMIT $2 FOR UPDATE SKIP LOCKED",
                [queue_name, limit],
            )
            if not id_rows:
                return []
            ids = [int(r["job_task_id"]) for r in id_rows]
            updated = await OxJobTask.objects.filter(job_task_id__in=ids).update(
                claimed_by=worker_id, state_code=1, returning=True
            )
        return [(int(t.job_task_id), str(t.payload)) for t in updated if t.job_task_id is not None]

    async def clear_booking_companions(self) -> None:
        await OxBookingCompanion.objects.query().delete()

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        bk_ids = [
            int(v)
            for v in await OxBooking.objects.order_by("booking_id")
            .values_list("booking_id", flat=True)
            .all()
        ]
        guest_ids = [
            int(v)
            for v in await OxGuest.objects.order_by("guest_id")
            .values_list("guest_id", flat=True)
            .all()
        ]
        pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
        async with atomic():
            await OxBookingCompanion.objects.bulk_create(
                [{"booking_id": bk_ids[b], "guest_id": guest_ids[g]} for b, g in pairs],
                batch_size=_PG_MAX_PARAMS // 2,
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        asns = await (
            OxRoomAssignment.objects.join("booking", "room")
            .filter(booking__status_id=int(BookingStatus.CONFIRMED))
            .order_by("booking_id")
            .all()
        )
        if not asns:
            return []
        bk_ids = [int(a.booking_id) for a in asns]
        guest_ids = list({int(a.booking.guest_id) for a in asns if a.booking is not None})
        dorm_ids = list({int(a.room.dormitory_id) for a in asns if a.room is not None})
        guests = {
            int(g.guest_id): g
            for g in await OxGuest.objects.filter(guest_id__in=guest_ids).all()
            if g.guest_id is not None
        }
        dorms = {
            int(d.dormitory_id): d
            for d in await OxDormitory.objects.filter(dormitory_id__in=dorm_ids).all()
            if d.dormitory_id is not None
        }
        payments = await (
            OxPayment.objects.filter(booking_id__in=bk_ids).order_by("payment_id").all()
        )
        comp_links = await (
            OxBookingCompanion.objects.join("guest")
            .filter(booking_id__in=bk_ids)
            .order_by("guest_id")
            .all()
        )
        pm_map: dict[int, list[OxPayment]] = {}
        for pm in payments:
            pm_map.setdefault(int(pm.booking_id), []).append(pm)
        comp_map: dict[int, list[OxGuest]] = {}
        for link in comp_links:
            if link.guest is not None:
                comp_map.setdefault(int(link.booking_id), []).append(link.guest)
        out: list[SaBookingM2mOut] = []
        for asn in asns:
            assert asn.booking is not None and asn.room is not None
            bid = int(asn.booking_id)
            out.append(
                SaBookingM2mOut(
                    booking=_BookingCoreOut.model_validate(asn.booking),
                    lead=_GuestOut.model_validate(guests[int(asn.booking.guest_id)]),
                    room=_RoomOut.model_validate(asn.room),
                    dormitory=_DormOut.model_validate(dorms[int(asn.room.dormitory_id)]),
                    companions=[_GuestOut.model_validate(g) for g in comp_map.get(bid, [])],
                    payments=[_PaymentOut.model_validate(p) for p in pm_map.get(bid, [])],
                )
            )
        return out

    async def clear_tariff_data(self) -> None:
        await OxTariffQuote.objects.query().delete()

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        async with atomic():
            await OxTariffQuote.objects.bulk_create(
                [
                    {
                        "site_num": q.site_num,
                        "effective_at": q.effective_at,
                        "nightly_rate": q.nightly_rate,
                    }
                    for q in quotes
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )

    async def query_latest_tariffs(self) -> Sequence[Any]:
        rows = await execute_raw(
            "SELECT DISTINCT ON (site_num) tariff_quote_id, site_num, effective_at, nightly_rate "
            "FROM tariff_quote ORDER BY site_num, effective_at DESC"
        )
        return [OxTariffQuote.model_validate(r) for r in rows]

    async def list_feed_item_ids(self) -> list[int]:
        rows = await self._feed_item_cls.objects.order_by("rate_feed_id").all()
        return [int(r.rate_feed_id) for r in rows]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        objs = [
            self._feed_item_cls(
                rate_feed_id=u.rate_feed_id,
                sku="",
                label=u.label,
                rate=u.rate,
                active=u.active,
            )
            for u in updates
        ]
        async with atomic():
            await self._feed_item_cls.objects.bulk_update(objs, ["label", "rate", "active"])
        return len(updates)

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        from bench.adapters.oxyde_adapter import OxEvent

        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        for _ in range(pages):
            qs = OxEvent.objects.query()
            if cursor is not None:
                qs = qs.filter(
                    Q(recorded_at__lt=cursor[0])
                    | (Q(recorded_at=cursor[0]) & Q(door_event_id__lt=cursor[1]))
                )
            batch = await qs.order_by("-recorded_at", "-door_event_id").limit(page_size).all()
            if not batch:
                break
            out.extend(int(r.door_event_id) for r in batch if r.door_event_id is not None)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id or 0))
        return out

    async def clear_audit_envelopes(self) -> None:
        await OxAuditEnvelope.objects.query().delete()

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
        objs = [
            OxAuditEnvelope(
                trace_id=r.trace_id,
                source=r.source,
                severity=r.severity,
                tags=r.tags,
                payload=r.payload,
                created_at=r.created_at,
            )
            for r in rows
        ]
        async with atomic():
            await OxAuditEnvelope.objects.bulk_create(objs, batch_size=_PG_MAX_PARAMS // 6)
        out = await (
            OxAuditEnvelope.objects.filter(source="desk", severity__gte=3)
            .order_by("audit_envelope_id")
            .all()
        )
        for row in out:
            if not isinstance(row.payload, EnvelopePayload):
                row.payload = EnvelopePayload.model_validate(row.payload)
        return out
