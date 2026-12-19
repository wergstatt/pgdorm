"""Shared builders and assertions for live SQL branch-semantics integration tests."""

from datetime import date

from pgdorm.testing import SqlBranchKind, SqlCoverageRecorder, SqlQueryCoverage
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTier,
    Room,
    RoomCategory,
    Species,
)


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


def _room(dormitory_id: int, number: str, *, floor: int = 1) -> Room:
    return Room(
        dormitory_id=dormitory_id,
        number=number,
        floor=floor,
        room_category_type_id=RoomCategory.BUNK,
        max_guests=2,
    )
