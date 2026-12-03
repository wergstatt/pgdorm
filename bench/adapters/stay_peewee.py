"""Workload 11 (7-table Stay Graph) models and prefetch() loader for Peewee."""

from collections.abc import Sequence
from typing import Any

import peewee as pw

from bench.adapters.workflow_peewee import PeeweeWorkflowMixin
from bench.stay_graph import StayGraphDataset


def build_peewee_stay_models(db_proxy: pw.DatabaseProxy) -> tuple[Any, ...]:
    class _Base(pw.Model):
        class Meta:
            database = db_proxy

    class PwStayRegion(_Base):
        stay_region_id = pw.BigAutoField()
        code = pw.TextField(unique=True)
        name = pw.TextField()

        class Meta:
            table_name = "stay_region"

    class PwStayDormitory(_Base):
        stay_dormitory_id = pw.BigAutoField()
        region = pw.ForeignKeyField(
            PwStayRegion, column_name="stay_region_id", on_delete="CASCADE", index=True
        )
        name = pw.TextField()

        class Meta:
            table_name = "stay_dormitory"

    class PwStayRoom(_Base):
        stay_room_id = pw.BigAutoField()
        dormitory = pw.ForeignKeyField(
            PwStayDormitory, column_name="stay_dormitory_id", on_delete="CASCADE", index=True
        )
        room_number = pw.TextField()
        floor = pw.IntegerField()

        class Meta:
            table_name = "stay_room"

    class PwStayRoomAssignment(_Base):
        stay_room_assignment_id = pw.BigAutoField()
        room = pw.ForeignKeyField(
            PwStayRoom, column_name="stay_room_id", on_delete="CASCADE", index=True
        )
        assigned_label = pw.TextField()

        class Meta:
            table_name = "stay_room_assignment"

    class PwStayGuest(_Base):
        stay_guest_id = pw.BigAutoField()
        name = pw.TextField()
        tier = pw.TextField()

        class Meta:
            table_name = "stay_guest"

    class PwStayBooking(_Base):
        stay_booking_id = pw.BigAutoField()
        guest = pw.ForeignKeyField(
            PwStayGuest, column_name="stay_guest_id", on_delete="CASCADE", index=True
        )
        room_assignment = pw.ForeignKeyField(
            PwStayRoomAssignment,
            column_name="stay_room_assignment_id",
            on_delete="CASCADE",
            index=True,
        )
        reference_code = pw.TextField(unique=True)
        status = pw.TextField()
        nights = pw.IntegerField()

        class Meta:
            table_name = "stay_booking"

    class PwStayCharge(_Base):
        stay_charge_id = pw.BigAutoField()
        booking = pw.ForeignKeyField(
            PwStayBooking,
            column_name="stay_booking_id",
            backref="charges",
            on_delete="CASCADE",
            index=True,
        )
        description = pw.TextField()
        amount_eur = pw.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            table_name = "stay_charge"

    class PwStayPayment(_Base):
        stay_payment_id = pw.BigAutoField()
        booking = pw.ForeignKeyField(
            PwStayBooking,
            column_name="stay_booking_id",
            backref="payments",
            on_delete="CASCADE",
            index=True,
        )
        method = pw.TextField()
        paid_eur = pw.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            table_name = "stay_payment"

    return (
        PwStayRegion,
        PwStayDormitory,
        PwStayRoom,
        PwStayRoomAssignment,
        PwStayGuest,
        PwStayBooking,
        PwStayCharge,
        PwStayPayment,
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
        reg_m, dorm_m, room_m, asn_m, guest_m, bk_m, ch_m, pm_m = self._stay_models
        with self._db.atomic():
            reg_ids = [
                r[0]
                for r in reg_m.insert_many(
                    [{"code": r.code, "name": r.name} for r in dataset.regions]
                )
                .returning(reg_m.stay_region_id)
                .tuples()
                .execute()
            ]
            dorm_ids = [
                r[0]
                for r in dorm_m.insert_many(
                    [{"region": reg_ids[d.region_idx], "name": d.name} for d in dataset.dormitories]
                )
                .returning(dorm_m.stay_dormitory_id)
                .tuples()
                .execute()
            ]
            room_ids = [
                r[0]
                for r in room_m.insert_many(
                    [
                        {
                            "dormitory": dorm_ids[r.dormitory_idx],
                            "room_number": r.room_number,
                            "floor": r.floor,
                        }
                        for r in dataset.rooms
                    ]
                )
                .returning(room_m.stay_room_id)
                .tuples()
                .execute()
            ]
            guest_ids = [
                r[0]
                for r in guest_m.insert_many(
                    [{"name": g.name, "tier": g.tier} for g in dataset.guests]
                )
                .returning(guest_m.stay_guest_id)
                .tuples()
                .execute()
            ]
            asn_ids = [
                r[0]
                for r in asn_m.insert_many(
                    [
                        {"room": room_ids[a.room_idx], "assigned_label": a.assigned_label}
                        for a in dataset.assignments
                    ]
                )
                .returning(asn_m.stay_room_assignment_id)
                .tuples()
                .execute()
            ]
            bk_ids = [
                r[0]
                for r in bk_m.insert_many(
                    [
                        {
                            "guest": guest_ids[b.guest_idx],
                            "room_assignment": asn_ids[b.assignment_idx],
                            "reference_code": b.reference_code,
                            "status": b.status,
                            "nights": b.nights,
                        }
                        for b in dataset.bookings
                    ]
                )
                .returning(bk_m.stay_booking_id)
                .tuples()
                .execute()
            ]
            ch_m.insert_many(
                [
                    {
                        "booking": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount_eur": c.amount_eur,
                    }
                    for c in dataset.charges
                ]
            ).execute()
            pm_m.insert_many(
                [
                    {
                        "booking": bk_ids[p.booking_idx],
                        "method": p.method,
                        "paid_eur": p.paid_eur,
                    }
                    for p in dataset.payments
                ]
            ).execute()

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        reg_m, dorm_m, room_m, asn_m, guest_m, bk_m, ch_m, pm_m = self._stay_models
        query = (
            bk_m.select(bk_m, guest_m, asn_m, room_m, dorm_m, reg_m)
            .join(guest_m)
            .switch(bk_m)
            .join(asn_m)
            .join(room_m)
            .join(dorm_m)
            .join(reg_m)
            .where((bk_m.status == "active") & (reg_m.code.in_(list(region_codes))))
            .order_by(bk_m.stay_booking_id)
        )
        return list(pw.prefetch(query, ch_m, pm_m))

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        _, _, _, _, guest_m, _, _, _ = self._stay_models
        rows = guest_m.select(guest_m.stay_guest_id).order_by(guest_m.stay_guest_id).limit(limit)
        return [int(r.stay_guest_id) for r in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        _, _, _, _, guest_m, _, _, _ = self._stay_models
        return [str(guest_m.get_by_id(gid).name) for gid in ids]

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._db is not None
        _, _, _, _, guest_m, _, _, _ = self._stay_models
        out: list[str] = []
        with self._db.atomic():
            for _layer in range(3):
                for gid in ids:
                    out.append(str(guest_m.get_by_id(gid).name))
        return out
