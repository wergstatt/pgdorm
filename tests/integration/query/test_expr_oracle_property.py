"""Live-PG 18 Hypothesis differential oracle for compositional query expressions."""

from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Guest, Species

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_EPOCH_DATE = date(2026, 1, 1)


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestOracleRow:
    email: str
    country: str
    owner: str
    score: int | None
    species: Species
    birth_date: date


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryCase:
    min_score: int
    negate_exists: bool
    only_past: bool
    states: tuple[Species, ...]
    use_or_branch: bool
    multiplier: int


_QUERY_CASE_ST = st.builds(
    QueryCase,
    min_score=st.integers(min_value=0, max_value=25),
    negate_exists=st.booleans(),
    only_past=st.booleans(),
    states=st.lists(
        st.sampled_from([Species.SAVANNA, Species.FOREST, Species.PYGMY]),
        min_size=1,
        max_size=3,
        unique=True,
    ).map(tuple),
    use_or_branch=st.booleans(),
    multiplier=st.integers(min_value=1, max_value=20),
)

_SEEDED_BY_SCHEMA: dict[str, tuple[datetime, set[str], list[GuestOracleRow]]] = {}


def _seed_rows() -> tuple[set[str], list[GuestOracleRow]]:
    countries = {"PT", "ES"}
    rows = [
        GuestOracleRow(
            email="ada1@oracle.test",
            country="PT",
            owner="ada",
            score=10,
            species=Species.SAVANNA,
            birth_date=date(2026, 1, 5),
        ),
        GuestOracleRow(
            email="ada2@oracle.test",
            country="PT",
            owner="ada",
            score=20,
            species=Species.FOREST,
            birth_date=date(2026, 1, 8),
        ),
        GuestOracleRow(
            email="grace@oracle.test",
            country="ES",
            owner="grace",
            score=None,
            species=Species.PYGMY,
            birth_date=date(2026, 1, 4),
        ),
        GuestOracleRow(
            email="linus@oracle.test",
            country="XX",
            owner="linus",
            score=15,
            species=Species.FOREST,
            birth_date=date(2030, 1, 10),
        ),
    ]
    return countries, rows


async def _ensure_seeded(
    dorm_db: TestDB,
) -> tuple[datetime, set[str], list[GuestOracleRow]]:
    existing = await dorm_db.all(pgd.select(Guest).columns(Guest.guest_id))
    cached = _SEEDED_BY_SCHEMA.get(dorm_db.schema)
    if cached is not None and existing:
        return cached
    now_utc = datetime.now(UTC)
    countries, rows = _seed_rows()
    await dorm_db.execute(
        pgd.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="LIS",
                    name="Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2025, 1, 1),
                ),
                Dormitory(
                    code="MAD",
                    name="Madrid",
                    city="Madrid",
                    country="ES",
                    timezone="Europe/Madrid",
                    opened_on=date(2025, 1, 1),
                ),
            ],
        )
    )
    await dorm_db.execute(
        pgd.insert_many(
            Guest,
            [
                Guest(
                    email=r.email,
                    first_name=r.owner,
                    last_name=r.country,
                    country=r.country,
                    species_type_id=r.species,
                    peanut_points=-1 if r.score is None else r.score,
                    birth_date=r.birth_date,
                )
                for r in rows
            ],
        )
    )
    assert dorm_db.schema is not None
    state = (now_utc, countries, rows)
    _SEEDED_BY_SCHEMA[dorm_db.schema] = state
    return state


def _eval_predicate(
    row: GuestOracleRow, countries: set[str], case: QueryCase, now_utc: datetime
) -> bool:
    has_dorm = row.country in countries
    exists_ok = (not has_dorm) if case.negate_exists else has_dorm
    state_ok = row.species in case.states
    row_ts = datetime(row.birth_date.year, row.birth_date.month, row.birth_date.day, tzinfo=UTC)
    time_ok = (row_ts <= now_utc) if case.only_past else (row_ts > now_utc)
    score_ok = row.score is not None and row.score >= case.min_score
    if case.use_or_branch:
        return (exists_ok and state_ok) or (score_ok and time_ok)
    return exists_ok and state_ok and time_ok


def _reference_group_rank(
    rows: list[GuestOracleRow], states: tuple[Species, ...]
) -> list[tuple[str, int | None, int]]:
    buckets: dict[str, int | None] = {}
    for r in rows:
        if r.species not in states:
            continue
        key = f"{r.owner}:{r.country}"
        if r.score is not None:
            buckets[key] = (buckets.get(key) or 0) + r.score
        else:
            buckets.setdefault(key, None)

    ordered = sorted(
        buckets.items(),
        key=lambda kv: (kv[1] is not None, -(kv[1] or 0), kv[0]),
    )
    result: list[tuple[str, int | None, int]] = []
    for idx, (k, val) in enumerate(ordered):
        rank = result[-1][2] if idx > 0 and ordered[idx - 1][1] == val else idx + 1
        result.append((k, val, rank))
    return result


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(case=_QUERY_CASE_ST)
async def test_expr_oracle_property_suite(dorm_db: TestDB, case: QueryCase) -> None:
    now_utc, countries, rows = await _ensure_seeded(dorm_db)

    sub = pgd.select(Dormitory).where(Dormitory.country == Guest.country)
    exists_expr = ~pgd.exists(sub) if case.negate_exists else pgd.exists(sub)
    state_expr = Guest.species_type_id.in_any(list(case.states))
    birth_ts = pgd.cast(Guest.birth_date, "timestamptz", returns=datetime)
    time_expr = birth_ts <= pgd.fn.now() if case.only_past else birth_ts > pgd.fn.now()
    score_col = pgd.func("nullif", Guest.peanut_points, -1, returns=int)
    score_expr = score_col >= case.min_score
    pred = (
        (exists_expr & state_expr) | (score_expr & time_expr)
        if case.use_or_branch
        else (exists_expr & state_expr & time_expr)
    )

    # 1. Predicate + date arithmetic oracle
    actual_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            Guest.first_name.alias("owner"),
            ((Guest.birth_date - pgd.lit(_EPOCH_DATE)) * case.multiplier).alias("weighted"),
        )
        .where(pred)
        .order_by(Guest.guest_id.asc())
    )
    expected_rows = [
        (r.owner, (r.birth_date - _EPOCH_DATE).days * case.multiplier)
        for r in rows
        if _eval_predicate(r, countries, case, now_utc)
    ]
    assert actual_rows == expected_rows

    # 2. GROUP BY literal-bearing expr + window ORDER BY over aggregate
    label = Guest.first_name.concat(":").concat(Guest.last_name).alias("lbl")
    total = pgd.fn.sum(score_col).alias("total")
    rk = pgd.fn.rank().over(order_by=[total.desc(nulls_first=True)]).alias("rk")
    grouped = await dorm_db.all(
        pgd.select(Guest)
        .columns(label, total, rk)
        .where(state_expr)
        .group_by(label)
        .order_by(total.desc(nulls_first=True), label.asc())
    )
    assert grouped == _reference_group_rank(rows, case.states)
