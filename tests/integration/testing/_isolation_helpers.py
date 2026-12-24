"""Shared helpers for SQL coverage isolation, savepoint, and observability tests."""

from datetime import date
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, SqlCoverageReport
from tests.test_support.dorm import Dormitory, Guest, Species


class _RecordingHook:
    def __init__(self) -> None:
        self.events: list[pgt.WireFlushInfo] = []

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        self.events.append(event)


def _guest(email: str, *, points: int = 10, country: str = "KE") -> Guest:
    return Guest(
        email=email,
        first_name="Ada",
        last_name="Tusk",
        species_type_id=Species.SAVANNA,
        country=country,
        peanut_points=points,
    )


def _dorm(code: str, name: str, *, country: str = "DE") -> Dormitory:
    return Dormitory(
        code=code,
        name=name,
        city="Berlin",
        country=country,
        timezone="Europe/Berlin",
        opened_on=date(2025, 1, 1),
    )


def _pool_mode_cases() -> list[Any]:
    return [
        pytest.param(pgd.enums.PoolMode.DIRECT, True, id="direct-prep"),
        pytest.param(pgd.enums.PoolMode.TRANSACTION, True, id="tx-prep"),
        pytest.param(pgd.enums.PoolMode.TRANSACTION, False, id="tx-unnamed"),
    ]


def _query_by_tag(report: SqlCoverageReport, tag: str) -> Any:
    matches = [q for q in report.queries if q.op_tag == tag]
    assert matches, (
        f"Expected query tagged {tag!r} in report; got {[q.op_tag for q in report.queries]}"
    )
    return matches[0]


def _skip_direct_under_pgbouncer(pg_info: PgContainerInfo, pool_mode: pgd.enums.PoolMode) -> None:
    if pg_info.pgbouncer and pool_mode is pgd.enums.PoolMode.DIRECT:
        pytest.skip("direct PoolMode requires direct PostgreSQL (not PgBouncer)")
