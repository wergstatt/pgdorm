"""Thin JSON-lines RPC driver for the standalone Rust SeaORM benchmark binary."""

import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from bench.base import MergeDelta, OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    ScaleConfig,
    TenantItemInput,
)
from bench.pg_native_dataset import JobTaskInput, TariffQuoteInput
from bench.server_counters import ServerInstructionReader
from bench.stay_graph import StayGraphDataset

CRATE_DIR = Path(__file__).resolve().parent.parent / "rust_seaorm"
MANIFEST_PATH = CRATE_DIR / "Cargo.toml"
RELEASE_BIN = CRATE_DIR / "target" / "release" / "seaorm-bench"
_RUSTUP_BIN = "/opt/homebrew/opt/rustup/bin"


def ensure_seaorm_release_binary() -> Path:
    """Build `bench/rust_seaorm` in release mode when the binary is missing or stale."""
    needs_build = not RELEASE_BIN.is_file()
    if not needs_build:
        bin_mtime = RELEASE_BIN.stat().st_mtime
        src_files = [MANIFEST_PATH, *(CRATE_DIR / "src").rglob("*.rs")]
        needs_build = any(p.stat().st_mtime > bin_mtime for p in src_files if p.is_file())
    if not needs_build:
        return RELEASE_BIN

    env = os.environ.copy()
    if Path(_RUSTUP_BIN).is_dir():
        env["PATH"] = f"{_RUSTUP_BIN}:{env.get('PATH', '')}"
    cargo_exe = shutil.which("cargo", path=env.get("PATH"))
    if cargo_exe is None:
        raise RuntimeError(
            "cargo not found on PATH; install Rust or build bench/rust_seaorm manually."
        )
    env["CARGO_TARGET_DIR"] = str(CRATE_DIR / "target")
    subprocess.run(
        [cargo_exe, "build", "--release", "--manifest-path", str(MANIFEST_PATH)],
        env=env,
        check=True,
    )
    return RELEASE_BIN


def _server_pids_for_dsn(dsn: str) -> list[int]:
    reader = ServerInstructionReader(dsn)
    return list(reader._pids)


def _scale_to_dict(cfg: ScaleConfig) -> dict[str, Any]:
    return {
        "oltp_rows": cfg.oltp_rows,
        "json_rows": cfg.json_rows,
        "split_parents": cfg.split_parents,
        "split_children_per_parent": cfg.split_children_per_parent,
        "merge_initial": cfg.merge_initial,
        "merge_updates": cfg.merge_updates,
        "merge_inserts": cfg.merge_inserts,
        "rls_tenants": cfg.rls_tenants,
        "rls_rows_per_tenant": cfg.rls_rows_per_tenant,
        "stay_regions": cfg.stay_regions,
        "stay_dorms": cfg.stay_dorms,
        "stay_rooms": cfg.stay_rooms,
        "stay_guests": cfg.stay_guests,
        "stay_bookings": cfg.stay_bookings,
        "stay_charges_per_booking": cfg.stay_charges_per_booking,
        "stay_payments_per_booking": cfg.stay_payments_per_booking,
        "point_lookup_count": cfg.point_lookup_count,
        "copy_rows": cfg.copy_rows,
        "get_or_create_batch": cfg.get_or_create_batch,
        "queue_tasks": cfg.queue_tasks,
        "queue_claim_batch": cfg.queue_claim_batch,
        "distinct_sites": cfg.distinct_sites,
        "distinct_quotes_per_site": cfg.distinct_quotes_per_site,
        "warmup": cfg.warmup,
        "repeats": cfg.repeats,
    }


def _event_payload(r: EventInput) -> dict[str, Any]:
    return {
        "category": r.category,
        "code": r.code,
        "amount": str(r.amount),
        "active": r.active,
        "recorded_at": r.recorded_at.isoformat(),
    }


def _booking_payload(b: BookingInput) -> dict[str, Any]:
    return {
        "reference_code": b.reference_code,
        "guest_name": b.guest_name,
        "nights": b.nights,
        "total_eur": str(b.total_eur),
    }


def _charge_payload(c: ChargeInput) -> dict[str, Any]:
    return {
        "description": c.description,
        "quantity": c.quantity,
        "unit_price": str(c.unit_price),
    }


def _feed_payload(r: FeedItemInput) -> dict[str, Any]:
    return {
        "sku": r.sku,
        "label": r.label,
        "rate": str(r.rate),
        "active": r.active,
    }


def _tenant_payload(r: TenantItemInput) -> dict[str, Any]:
    return {
        "tenant_id": r.tenant_id,
        "code": r.code,
        "balance": str(r.balance),
    }


def _stay_dataset_payload(ds: StayGraphDataset) -> dict[str, Any]:
    return {
        "regions": [{"code": r.code, "name": r.name} for r in ds.regions],
        "dormitories": [{"region_idx": d.region_idx, "name": d.name} for d in ds.dormitories],
        "rooms": [
            {"dormitory_idx": r.dormitory_idx, "number": r.number, "floor": r.floor}
            for r in ds.rooms
        ],
        "guests": [
            {
                "first_name": g.first_name,
                "last_name": g.last_name,
                "loyalty_tier_id": g.loyalty_tier_id,
            }
            for g in ds.guests
        ],
        "assignments": [
            {
                "booking_idx": a.booking_idx,
                "room_idx": a.room_idx,
                "assigned_label": a.assigned_label,
            }
            for a in ds.assignments
        ],
        "bookings": [
            {
                "guest_idx": b.guest_idx,
                "reference_code": b.reference_code,
                "status_id": b.status_id,
                "nights": b.nights,
            }
            for b in ds.bookings
        ],
        "charges": [
            {"booking_idx": c.booking_idx, "description": c.description, "amount": str(c.amount)}
            for c in ds.charges
        ],
        "payments": [
            {
                "booking_idx": p.booking_idx,
                "payment_method_id": p.payment_method_id,
                "amount": str(p.amount),
            }
            for p in ds.payments
        ],
    }


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubAmount:
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubTariffQuote:
    site_num: int
    nightly_rate: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubRegion:
    code: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubDorm:
    name: str
    region: _StubRegion


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubRoom:
    number: str
    dormitory: _StubDorm


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubAssignment:
    room: _StubRoom


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubGuest:
    first_name: str
    last_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayDigestView:
    reference_code: str
    guest: _StubGuest
    room_assignment: _StubAssignment
    charges: list[_StubAmount]
    payments: list[_StubAmount]


def _digest_to_view(row: dict[str, Any]) -> _StayDigestView:
    first, _, last = str(row["guest_name"]).partition(" ")
    c_cnt = int(row["charge_count"])
    p_cnt = int(row["payment_count"])
    c_tot = Decimal(str(row["charge_total"]))
    p_tot = Decimal(str(row["payment_total"]))
    charges = (
        [_StubAmount(amount=c_tot)]
        + [_StubAmount(amount=Decimal("0.00")) for _ in range(c_cnt - 1)]
        if c_cnt > 0
        else []
    )
    payments = (
        [_StubAmount(amount=p_tot)]
        + [_StubAmount(amount=Decimal("0.00")) for _ in range(p_cnt - 1)]
        if p_cnt > 0
        else []
    )
    return _StayDigestView(
        reference_code=str(row["reference_code"]),
        guest=_StubGuest(first_name=first, last_name=last),
        room_assignment=_StubAssignment(
            room=_StubRoom(
                number=str(row["room_number"]),
                dormitory=_StubDorm(
                    name=str(row["dorm_name"]),
                    region=_StubRegion(code=str(row["region_code"])),
                ),
            )
        ),
        charges=charges,
        payments=payments,
    )


class SeaOrmAdapter(OrmAdapter):
    """Benchmark adapter backed by the standalone Rust `seaorm-bench` binary."""

    name = "seaorm"
    label = "SeaORM (Rust)"
    driver = "sqlx-postgres"

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._version = "1.1"
        self._dsn = ""

    def version(self) -> str:
        return self._version

    async def _ensure_proc(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        binary = ensure_seaorm_release_binary()
        proc = await asyncio.create_subprocess_exec(
            str(binary),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=64 * 1024 * 1024,
        )
        self._proc = proc
        return proc

    async def _rpc(self, payload: dict[str, Any]) -> Any:
        proc = await self._ensure_proc()
        assert proc.stdin is not None and proc.stdout is not None
        line = (json.dumps(payload) + "\n").encode("utf-8")
        proc.stdin.write(line)
        await proc.stdin.drain()
        raw = await proc.stdout.readline()
        if not raw:
            raise RuntimeError("seaorm-bench RPC process exited unexpectedly")
        resp = json.loads(raw)
        if not resp.get("ok"):
            raise RuntimeError(f"seaorm-bench error: {resp.get('error')}")
        return resp.get("result")

    async def connect(self, dsn: str, schema: str) -> None:
        if not self._dsn:
            self._dsn = dsn
        self._version = str(await self._rpc({"op": "version"}))
        await self._rpc({"op": "connect", "dsn": dsn, "schema": schema})

    async def setup_schema(self) -> None:
        await self._rpc({"op": "setup_schema"})

    async def close(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            await self._rpc({"op": "close"})

    async def shutdown(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except TimeoutError:
            proc.kill()
            await proc.wait()

    async def measure_native(self, scenario: str, cfg: ScaleConfig) -> dict[str, Any]:
        """Run warmup, repeats, and memory probes purely inside Rust with zero Python overhead."""
        server_pids = _server_pids_for_dsn(self._dsn)
        result = await self._rpc(
            {
                "op": "measure_scenario",
                "scenario": scenario,
                "scale": _scale_to_dict(cfg),
                "server_pids": server_pids,
            }
        )
        return dict(result)

    async def clear_events(self) -> None:
        await self._rpc({"op": "clear_events"})

    async def clear_bookings(self) -> None:
        await self._rpc({"op": "clear_bookings"})

    async def clear_feed_items(self) -> None:
        await self._rpc({"op": "clear_feed_items"})

    async def clear_tenant_items(self) -> None:
        await self._rpc({"op": "clear_tenant_items"})

    async def clear_stay_graph(self) -> None:
        await self._rpc({"op": "clear_stay_graph"})

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        bid, cnt = await self._rpc(
            {
                "op": "tx_checkout",
                "booking": _booking_payload(booking),
                "charges": [_charge_payload(c) for c in charges],
            }
        )
        return int(bid), int(cnt)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        return int(
            await self._rpc({"op": "bulk_insert_events", "rows": [_event_payload(r) for r in rows]})
        )

    async def in_lookup_events(self, codes: list[int]) -> int:
        return int(await self._rpc({"op": "in_lookup_events", "codes": codes}))

    async def bulk_read_events(self) -> Sequence[Any]:
        n = int(await self._rpc({"op": "bulk_read_events"}))
        return range(n)

    async def api_json_events(self, limit: int) -> bytes:
        text = await self._rpc({"op": "api_json_events", "limit": limit})
        return str(text).encode("utf-8")

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        await self._rpc(
            {
                "op": "seed_bookings_with_charges",
                "items": [
                    [_booking_payload(b), [_charge_payload(c) for c in chs]] for b, chs in items
                ],
            }
        )

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        rows = await self._rpc({"op": "load_bookings_with_charges"})
        return [(str(ref), int(cnt)) for ref, cnt in rows]

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        await self._rpc({"op": "seed_feed_items", "rows": [_feed_payload(r) for r in rows]})

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        rows = await self._rpc({"op": "merge_feed_items", "feed": [_feed_payload(r) for r in feed]})
        return [
            (
                str(r["action"]),
                str(r["sku"]),
                Decimal(str(r["old_rate"])) if r["old_rate"] is not None else None,
                Decimal(str(r["new_rate"])),
            )
            for r in rows
        ]

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        await self._rpc({"op": "seed_tenant_items", "rows": [_tenant_payload(r) for r in rows]})

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        cnt, bal = await self._rpc(
            {
                "op": "rls_tenant_request",
                "tenant_id": tenant_id,
                "target_code": target_code,
                "delta": str(delta),
            }
        )
        return int(cnt), Decimal(str(bal))

    async def nested_json_bookings(self) -> bytes:
        text = await self._rpc({"op": "nested_json_bookings"})
        return str(text).encode("utf-8")

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        await self._rpc({"op": "seed_stay_graph", "dataset": _stay_dataset_payload(dataset)})

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        rows = await self._rpc({"op": "load_deep_stay_graph", "region_codes": list(region_codes)})
        return [_digest_to_view(r) for r in rows]

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        rows = await self._rpc({"op": "list_stay_guest_ids", "limit": limit})
        return [int(x) for x in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        rows = await self._rpc({"op": "point_lookup_guests", "ids": ids})
        return [str(x) for x in rows]

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        gid, aid, bid = await self._rpc({"op": "list_stay_workflow_seeds"})
        return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        bid, total = await self._rpc(
            {
                "op": "workflow_checkin",
                "guest_id": guest_id,
                "assignment_id": assignment_id,
                "ref_code": ref_code,
                "nights": nights,
            }
        )
        return int(bid), Decimal(str(total))

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        cid, surcharge, status_id = await self._rpc(
            {"op": "workflow_escalation", "booking_id": booking_id}
        )
        return int(cid), Decimal(str(surcharge)), int(status_id)

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        rows = await self._rpc(
            {"op": "get_or_create_feed_items", "batch": [_feed_payload(r) for r in batch]}
        )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        await self._rpc({"op": "clear_job_tasks"})

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        await self._rpc(
            {
                "op": "seed_job_tasks",
                "tasks": [
                    {
                        "queue_name": t.queue_name,
                        "payload": t.payload,
                        "state_code": t.state_code,
                    }
                    for t in tasks
                ],
            }
        )

    async def reset_claimed_tasks(self) -> None:
        await self._rpc({"op": "reset_claimed_tasks"})

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        rows = await self._rpc(
            {
                "op": "claim_job_batch",
                "queue_name": queue_name,
                "worker_id": worker_id,
                "limit": limit,
            }
        )
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_booking_companions(self) -> None:
        await self._rpc({"op": "clear_booking_companions"})

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        await self._rpc(
            {"op": "seed_booking_companions", "companions_per_booking": companions_per_booking}
        )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        n = int(await self._rpc({"op": "load_nested_m2m_bookings"}))
        return range(n)

    async def clear_tariff_data(self) -> None:
        await self._rpc({"op": "clear_tariff_data"})

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        await self._rpc(
            {
                "op": "seed_tariff_quotes",
                "quotes": [
                    {
                        "site_num": q.site_num,
                        "effective_at": q.effective_at.isoformat(),
                        "nightly_rate": str(q.nightly_rate),
                    }
                    for q in quotes
                ],
            }
        )

    async def query_latest_tariffs(self) -> Sequence[Any]:
        rows = await self._rpc({"op": "query_latest_tariffs"})
        return [_StubTariffQuote(site_num=int(s), nightly_rate=Decimal(str(r))) for s, r in rows]
