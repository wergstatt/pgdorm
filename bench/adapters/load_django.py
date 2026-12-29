"""Streaming export, 2-level top-N, contended lock, and dashboard mixin for Django ORM."""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from typing import Any

from django.db import connection, connections, models, transaction
from django.db.models import Count, F, Prefetch, Sum, Window
from django.db.models.functions import Coalesce, RowNumber

from bench.adapters.stay_django import build_django_stay_models
from bench.dataset import DashboardSeeds, DashboardSummary, StreamSummary, compute_stock_booking
from bench.stay_graph import BookingStatus


@cache
def build_django_load_models() -> tuple[Any, ...]:
    class DjRoomStock(models.Model):
        room_stock_id = models.BigAutoField(primary_key=True)
        sku = models.TextField(unique=True)
        free = models.IntegerField()
        price = models.DecimalField(max_digits=10, decimal_places=2)

        class Meta:
            app_label = "bench"
            db_table = "room_stock"

        def __str__(self) -> str:
            return str(self.sku)

    return (DjRoomStock,)


@dataclass(frozen=True, kw_only=True, slots=True)
class _DjTopBooking:
    booking_id: int
    reference_code: str
    nights: int
    charges: list[Any]


@dataclass(frozen=True, kw_only=True, slots=True)
class _DjTopGuest:
    guest_id: int
    first_name: str
    last_name: str
    bookings: list[_DjTopBooking]


_TABLE_SCAN_NODES = frozenset(
    {"Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan", "Tid Scan"}
)


def _sum_json_plan_scan_rows(node: dict[str, Any]) -> int:
    total = 0
    if str(node.get("Node Type", "")) in _TABLE_SCAN_NODES:
        rows = node.get("Actual Rows")
        loops = node.get("Actual Loops", 1) or 1
        if rows is not None:
            total += round(float(rows) * int(loops))
    for child in node.get("Plans", ()):
        total += _sum_json_plan_scan_rows(child)
    return total


class DjangoLoadMixin:
    _Event: Any
    _Booking: Any
    _Charge: Any
    _FeedItem: Any

    def thread_cleanup(self) -> None:
        connections.close_all()

    async def stream_events(self, batch_size: int) -> StreamSummary:
        assert self._Event is not None
        t0 = time.perf_counter_ns()
        first_batch_ms: float | None = None
        count = 0
        cats: set[str] = set()
        total = Decimal("0.00")
        with transaction.atomic():
            qs = self._Event.objects.order_by("door_event_id").iterator(chunk_size=batch_size)
            for row in qs:
                count += 1
                if first_batch_ms is None and count >= batch_size:
                    first_batch_ms = (time.perf_counter_ns() - t0) / 1e6
                cats.add(row.category)
                total += row.amount
        if first_batch_ms is None:
            first_batch_ms = (time.perf_counter_ns() - t0) / 1e6
        return StreamSummary(
            count=count,
            distinct_categories=len(cats),
            total_amount=total,
            first_batch_ms=first_batch_ms,
        )

    async def seed_top_n_dataset(
        self, n_guests: int, bookings_per_guest: int, charges_per_booking: int
    ) -> None:
        (
            dj_region,
            dj_dorm,
            dj_room,
            dj_guest,
            dj_booking,
            dj_assign,
            dj_charge,
            dj_payment,
        ) = build_django_stay_models()
        with transaction.atomic():
            for model in (
                dj_payment,
                dj_charge,
                dj_assign,
                dj_booking,
                dj_guest,
                dj_room,
                dj_dorm,
                dj_region,
            ):
                model.objects.all().delete()
            with connection.cursor() as cur:
                with cur.copy(
                    "COPY guest (first_name, last_name, loyalty_tier_id) FROM STDIN"
                ) as cp:
                    for g in range(n_guests):
                        cp.write_row((f"Guest{g}", f"Dorm{g}", (g % 4) + 1))
                g_ids = list(
                    dj_guest.objects.order_by("guest_id").values_list("guest_id", flat=True)
                )
                status_val = int(BookingStatus.CONFIRMED)
                with cur.copy(
                    "COPY booking (guest_id, reference_code, status_id, nights) FROM STDIN"
                ) as cp:
                    for g_idx, gid in enumerate(g_ids):
                        for b in range(bookings_per_guest):
                            cp.write_row((gid, f"TN-{g_idx:03d}-{b:04d}", status_val, (b % 7) + 1))
                b_ids = list(
                    dj_booking.objects.order_by("booking_id").values_list("booking_id", flat=True)
                )
                with cur.copy("COPY charge (booking_id, description, amount) FROM STDIN") as cp:
                    for bid in b_ids:
                        for c in range(charges_per_booking):
                            cp.write_row((bid, f"Charge #{c}", Decimal(f"{20 + (c * 5)}.00")))

    def _top_n_booking_ids_qs(self, limit: int) -> tuple[Any, int]:
        _, _, _, _, dj_booking, _, _, _ = build_django_stay_models()
        ranked = dj_booking.objects.annotate(
            rn=Window(
                expression=RowNumber(),
                partition_by=[F("guest_id")],
                order_by=F("booking_id").desc(),
            )
        )
        return ranked, limit

    async def query_nested_top_n(self, limit: int) -> Sequence[Any]:
        _, _, _, dj_guest, dj_booking, _, dj_charge, _ = build_django_stay_models()
        ranked, lim = self._top_n_booking_ids_qs(limit)
        sql, params = ranked.values("booking_id", "rn").query.sql_with_params()
        with connection.cursor() as cur:
            cur.execute(
                f"SELECT booking_id FROM ({sql}) AS ranked_b WHERE rn <= %s",  # noqa: S608
                (*params, lim),
            )
            top_ids = [int(r[0]) for r in cur.fetchall()]
        top_bks = (
            dj_booking.objects.filter(booking_id__in=top_ids)
            .order_by("-booking_id")
            .prefetch_related(
                Prefetch("charge_rows", queryset=dj_charge.objects.order_by("charge_id"))
            )
        )
        guests = list(
            dj_guest.objects.order_by("guest_id").prefetch_related(
                Prefetch("bookings", queryset=top_bks, to_attr="top_bookings")
            )
        )
        return [
            _DjTopGuest(
                guest_id=g.guest_id,
                first_name=g.first_name,
                last_name=g.last_name,
                bookings=[
                    _DjTopBooking(
                        booking_id=b.booking_id,
                        reference_code=b.reference_code,
                        nights=b.nights,
                        charges=list(b.charge_rows.all()),
                    )
                    for b in g.top_bookings
                ],
            )
            for g in guests
        ]

    async def explain_nested_top_n_rows(self, limit: int) -> int | None:
        ranked, lim = self._top_n_booking_ids_qs(limit)
        sql, params = ranked.values("booking_id", "rn").query.sql_with_params()
        with connection.cursor() as cur:
            cur.execute(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "  # noqa: S608
                f"SELECT booking_id FROM ({sql}) AS ranked_b WHERE rn <= %s",
                (*params, lim),
            )
            res = cur.fetchone()[0]
        plan = res[0]["Plan"] if isinstance(res, list) and res else {}
        return _sum_json_plan_scan_rows(plan) if plan else None

    async def seed_room_stock(self, initial_free: int, price: Decimal) -> int:
        (dj_stock,) = build_django_load_models()
        with transaction.atomic():
            self._Charge.objects.all().delete()
            self._Booking.objects.all().delete()
            dj_stock.objects.all().delete()
            row = dj_stock.objects.create(sku="SUITE-HOT-001", free=initial_free, price=price)
        return int(row.room_stock_id)

    async def read_room_stock_audit(self, stock_id: int) -> tuple[int, int, int]:
        (dj_stock,) = build_django_load_models()
        free_v = dj_stock.objects.values_list("free", flat=True).get(pk=stock_id)
        return int(free_v), int(self._Booking.objects.count()), int(self._Charge.objects.count())

    def contended_book_one_sync(self, stock_id: int, seq: int) -> int:
        (dj_stock,) = build_django_load_models()
        with transaction.atomic():
            stock = dj_stock.objects.select_for_update().get(pk=stock_id)
            booking, charges = compute_stock_booking(Decimal(stock.price), seq)
            dj_stock.objects.filter(pk=stock_id).update(free=F("free") - 1)
            bk = self._Booking.objects.create(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            self._Charge.objects.bulk_create(
                [
                    self._Charge(
                        checkout_booking_id=bk.checkout_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return int(bk.checkout_booking_id)

    async def get_dashboard_seeds(self) -> DashboardSeeds:
        _, dj_dorm, _, dj_guest, dj_booking, _, _, _ = build_django_stay_models()
        gid = dj_guest.objects.order_by("guest_id").values_list("guest_id", flat=True).first()
        bid = dj_booking.objects.order_by("booking_id").values_list("booking_id", flat=True).first()
        did = (
            dj_dorm.objects.order_by("dormitory_id").values_list("dormitory_id", flat=True).first()
        )
        sku = self._FeedItem.objects.order_by("sku").values_list("sku", flat=True).first()
        return DashboardSeeds(
            guest_id=int(gid), booking_id=int(bid), dormitory_id=int(did), feed_sku=str(sku)
        )

    def dashboard_queries_seq_sync(self, seeds: DashboardSeeds) -> DashboardSummary:
        _, dj_dorm, _, dj_guest, dj_booking, dj_assign, dj_charge, dj_payment = (
            build_django_stay_models()
        )
        guest = dj_guest.objects.get(pk=seeds.guest_id)
        bks = list(
            dj_booking.objects.filter(guest_id=seeds.guest_id)
            .order_by("-booking_id")
            .values_list("booking_id", "reference_code")[:5]
        )
        ch_agg = dj_charge.objects.filter(booking_id=seeds.booking_id).aggregate(
            cnt=Count("charge_id"), tot=Coalesce(Sum("amount"), Decimal("0.00"))
        )
        pms = list(
            dj_payment.objects.filter(booking_id=seeds.booking_id)
            .order_by("payment_id")
            .values_list("payment_id", "amount")
        )
        asn = dj_assign.objects.select_related("room").filter(booking_id=seeds.booking_id).first()
        dorm = dj_dorm.objects.select_related("region").get(pk=seeds.dormitory_id)
        evs = list(
            self._Event.objects.order_by("-recorded_at", "-door_event_id").values_list(
                "door_event_id", "category"
            )[:5]
        )
        fd_rate = self._FeedItem.objects.values_list("rate", flat=True).get(sku=seeds.feed_sku)
        return DashboardSummary(
            guest_name=f"{guest.first_name} {guest.last_name}",
            recent_bookings=len(bks),
            charge_count=int(ch_agg["cnt"]),
            charge_total=Decimal(ch_agg["tot"]),
            payment_count=len(pms),
            room_number=str(asn.room.number),
            dorm_region=str(dorm.region.code),
            recent_events=len(evs),
            feed_rate=Decimal(fd_rate),
        )
