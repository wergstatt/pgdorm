"""Shared builders and assertions for live SQL branch-semantics integration tests."""

import os
import subprocess
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from pgdorm.testing import (
    SqlBranchKind,
    SqlCoverageRecorder,
    SqlQueryCoverage,
    TestDB,
    sql_coverage,
)
from tests.test_support.dorm import (
    Booking,
    BookingChannel,
    BookingStatus,
    Dormitory,
    Guest,
    LoyaltyTier,
    Room,
    RoomCategory,
    Species,
    StageGuestFeed,
)

_UNSET: Any = object()


def _single_query(cov: SqlCoverageRecorder) -> SqlQueryCoverage:
    report = cov.report()
    non_rollup = [q for q in report.queries if not q.sql.startswith("-- ")]
    assert len(non_rollup) == 1, f"expected 1 query, got {len(non_rollup)}: {non_rollup}"
    return non_rollup[0]


def _hits_by_outcome(
    q: SqlQueryCoverage,
    kind: SqlBranchKind,
    *,
    fragment_contains: str | None = None,
    fragment_exact: str | None = None,
) -> dict[str, bool]:
    covered_ids = {b.branch_id for b in q.covered_branches}
    out: dict[str, bool] = {}
    for b in q.branches:
        if b.kind != kind:
            continue
        if fragment_exact is not None and b.sql_fragment != fragment_exact:
            continue
        if fragment_contains is not None and fragment_contains not in b.sql_fragment:
            continue
        assert b.outcome not in out, (
            f"ambiguous outcome {b.outcome!r} for {kind.value} "
            f"(fragment_contains={fragment_contains!r}, fragment_exact={fragment_exact!r}): {b}"
        )
        out[b.outcome] = b.branch_id in covered_ids
    return out


async def _run_cov(
    db: TestDB,
    stmt: Any,
    *,
    rows: Any = _UNSET,
    count: int | None = None,
    hits: tuple[tuple[SqlBranchKind, dict[str, bool]], ...] = (),
) -> SqlQueryCoverage:
    with sql_coverage() as cov:
        got = await db.all(stmt)
    if rows is not _UNSET:
        assert got == rows
    if count is not None:
        assert len(got) == count
    q = _single_query(cov)
    assert q.probe_errors == ()
    for kind, expected in hits:
        assert _hits_by_outcome(q, kind) == expected
    return q


def _guest(
    email: str,
    *,
    first_name: str = "Jumbo",
    last_name: str = "Savanna",
    phone: str | None = None,
    country: str | None = "KE",
    peanut_points: int = 0,
    species: Species = Species.SAVANNA,
    tier: LoyaltyTier = LoyaltyTier.CALF,
) -> Guest:
    return Guest(
        email=email,
        first_name=first_name,
        last_name=last_name,
        species_type_id=species,
        phone=phone,
        country=country,
        loyalty_tier_type_id=tier,
        peanut_points=peanut_points,
    )


def _stage_guest(
    email: str,
    *,
    first_name: str = "A",
    last_name: str = "B",
    species: Species = Species.SAVANNA,
    peanut_points: int = 0,
) -> StageGuestFeed:
    return StageGuestFeed(
        email=email,
        first_name=first_name,
        last_name=last_name,
        species_type_id=species,
        peanut_points=peanut_points,
    )


def _dorm(code: str, *, region_id: int | None = None) -> Dormitory:
    return Dormitory(
        code=code,
        name=f"Dorm {code}",
        city="Lisbon",
        country="PT",
        timezone="Europe/Lisbon",
        opened_on=date(2024, 1, 1),
        region_id=region_id,
    )


def _room(
    dormitory_id: int,
    number: str,
    *,
    floor: int = 1,
    category: RoomCategory = RoomCategory.BUNK,
    max_guests: int = 2,
) -> Room:
    return Room(
        dormitory_id=dormitory_id,
        number=number,
        floor=floor,
        room_category_type_id=category,
        max_guests=max_guests,
    )


def _booking(dormitory_id: int, guest_id: int, ref: str, *, stay: Any) -> Booking:
    return Booking(
        dormitory_id=dormitory_id,
        primary_guest_id=guest_id,
        booking_status_type_id=BookingStatus.CONFIRMED,
        booking_channel_type_id=BookingChannel.DIRECT,
        stay=stay,
        reference_code=ref,
    )


def _run_pytest_subproc(
    tmp_path: Path,
    files: Sequence[Path],
    extra_args: Sequence[str],
    *,
    extra_pythonpath: Sequence[Path] = (),
) -> subprocess.CompletedProcess[str]:
    py_path = " ".join(str(p) for p in (*extra_pythonpath, Path.cwd(), Path.cwd() / "examples"))
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--no-header",
            "-o",
            "addopts=-q",
            "-o",
            "asyncio_mode=auto",
            "-o",
            f"pythonpath={py_path}",
            *extra_args,
            *(str(f) for f in files),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
    )
