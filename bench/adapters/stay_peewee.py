"""Workload 11 (8-table Dormitory Stay Graph) models and prefetch() loader for Peewee."""

from collections.abc import Sequence
from typing import Any

import peewee as pw

from bench.adapters.workflow_peewee import PeeweeWorkflowMixin
from bench.stay_graph import BookingStatus, StayGraphDataset


def build_peewee_stay_models(db_proxy: pw.DatabaseProxy) -> tuple[Any, ...]:
    class _Base(pw.Model):
        class Meta:
            database = db_proxy

    class PwRegion(_Base):
        region_id = pw.BigAutoField()
        code = pw.TextField(unique=True)
        name = pw.TextField()

        class Meta:
            table_name = "region"

    class PwDormitory(_Base):
        dormitory_id = pw.BigAutoField()
        region = pw.ForeignKeyField(
            PwRegion, column_name="region_id", on_delete="CASCADE", index=True
        )
        name = pw.TextField()

        class Meta:
            table_name = "dormitory"

    class PwRoom(_Base):
        room_id = pw.BigAutoField()
        dormitory = pw.ForeignKeyField(
            PwDormitory, column_name="dormitory_id", on_delete="CASCADE", index=True
        )
        number = pw.TextField()
        floor = pw.IntegerField()

        class Meta:
            table_name = "room"

    class PwGuest(_Base):
        guest_id = pw.BigAutoField()
        first_name = pw.TextField()
        last_name = pw.TextField()
        loyalty_tier_id = pw.IntegerField()

        class Meta:
            table_name = "guest"

    class PwBooking(_Base):
        booking_id = pw.BigAutoField()
        guest = pw.ForeignKeyField(PwGuest, column_name="guest_id", on_delete="CASCADE", index=True)
        reference_code = pw.TextField(unique=True)
        status_id = pw.IntegerField()
        nights = pw.IntegerField()

        class Meta:
            table_name = "booking"

    class PwRoomAssignment(_Base):
        room_assignment_id = pw.BigAutoField()
        booking = pw.ForeignKeyField(
            PwBooking, column_name="booking_id", on_delete="CASCADE", index=True
        )
        room = pw.ForeignKeyField(PwRoom, column_name="room_id", on_delete="CASCADE", index=True)
        assigned_label = pw.TextField()

        class Meta:
            table_name = "room_assignment"

    class PwCharge(_Base):
        charge_id = pw.BigAutoField()
        booking = pw.ForeignKeyField(
            PwBooking,
            column_name="booking_id",
            backref="charges",
            on_delete="CASCADE",
            index=True,
        )
        description = pw.TextField()
        amount = pw.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            table_name = "charge"

    class PwPayment(_Base):
        payment_id = pw.BigAutoField()
        booking = pw.ForeignKeyField(
            PwBooking,
            column_name="booking_id",
            backref="payments",
            on_delete="CASCADE",
            index=True,
        )
        payment_method_id = pw.IntegerField()
        amount = pw.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            table_name = "payment"

    return (
        PwRegion,
        PwDormitory,
        PwRoom,
        PwGuest,
        PwBooking,
        PwRoomAssignment,
        PwCharge,
        PwPayment,
    )


class PeeweeStayMixin(PeeweeWorkflowMixin):
    _db: pw.PostgresqlDatabase | None
    _stay_models: tuple[Any, ...]

    async def clear_stay_graph(self) -> None:
        assert self._db is not None
        with self._db.atomic():
            for model in reversed(self._stay_models):
                model.delete().execute()

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._db is not None
        reg_m, dorm_m, room_m, guest_m, bk_m, asn_m, ch_m, pm_m = self._stay_models
        with self._db.atomic():
            reg_ids = [
                r[0]
                for r in reg_m.insert_many(
                    [{"code": r.code, "name": r.name} for r in dataset.regions]
                )
                .returning(reg_m.region_id)
                .tuples()
                .execute()
            ]
            dorm_ids = [
                r[0]
                for r in dorm_m.insert_many(
                    [{"region": reg_ids[d.region_idx], "name": d.name} for d in dataset.dormitories]
                )
                .returning(dorm_m.dormitory_id)
                .tuples()
                .execute()
            ]
            room_ids = [
                r[0]
                for r in room_m.insert_many(
                    [
                        {
                            "dormitory": dorm_ids[r.dormitory_idx],
                            "number": r.number,
                            "floor": r.floor,
                        }
                        for r in dataset.rooms
                    ]
                )
                .returning(room_m.room_id)
                .tuples()
                .execute()
            ]
            guest_ids = [
                r[0]
                for r in guest_m.insert_many(
                    [
                        {
                            "first_name": g.first_name,
                            "last_name": g.last_name,
                            "loyalty_tier_id": g.loyalty_tier_id,
                        }
                        for g in dataset.guests
                    ]
                )
                .returning(guest_m.guest_id)
                .tuples()
                .execute()
            ]
            bk_ids = [
                r[0]
                for r in bk_m.insert_many(
                    [
                        {
                            "guest": guest_ids[b.guest_idx],
                            "reference_code": b.reference_code,
                            "status_id": b.status_id,
                            "nights": b.nights,
                        }
                        for b in dataset.bookings
                    ]
                )
                .returning(bk_m.booking_id)
                .tuples()
                .execute()
            ]
            asn_m.insert_many(
                [
                    {
                        "booking": bk_ids[a.booking_idx],
                        "room": room_ids[a.room_idx],
                        "assigned_label": a.assigned_label,
                    }
                    for a in dataset.assignments
                ]
            ).execute()
            ch_m.insert_many(
                [
                    {
                        "booking": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount": c.amount,
                    }
                    for c in dataset.charges
                ]
            ).execute()
            pm_m.insert_many(
                [
                    {
                        "booking": bk_ids[p.booking_idx],
                        "payment_method_id": p.payment_method_id,
                        "amount": p.amount,
                    }
                    for p in dataset.payments
                ]
            ).execute()

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        reg_m, dorm_m, room_m, guest_m, bk_m, asn_m, ch_m, pm_m = self._stay_models
        query = (
            bk_m.select(bk_m, guest_m, asn_m, room_m, dorm_m, reg_m)
            .join(guest_m)
            .switch(bk_m)
            .join(asn_m, attr="room_assignment")
            .join(room_m)
            .join(dorm_m)
            .join(reg_m)
            .where(
                (bk_m.status_id == int(BookingStatus.CONFIRMED))
                & (reg_m.code.in_(list(region_codes)))
            )
            .order_by(bk_m.booking_id)
        )
        return list(pw.prefetch(query, ch_m, pm_m))

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        _, _, _, guest_m, _, _, _, _ = self._stay_models
        rows = guest_m.select(guest_m.guest_id).order_by(guest_m.guest_id).limit(limit)
        return [int(r.guest_id) for r in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        _, _, _, guest_m, _, _, _, _ = self._stay_models
        out: list[str] = []
        for gid in ids:
            g = guest_m.get_by_id(gid)
            out.append(f"{g.first_name} {g.last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._db is not None
        _, _, _, guest_m, _, _, _, _ = self._stay_models
        out: list[str] = []
        with self._db.atomic():
            for _layer in range(3):
                for gid in ids:
                    g = guest_m.get_by_id(gid)
                    out.append(f"{g.first_name} {g.last_name}")
        return out
