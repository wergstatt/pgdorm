from datetime import UTC, datetime
from decimal import Decimal
from typing import assert_type

from tests.test_support.dorm import DoorEvent, Species


def verify_partitioning_types() -> None:
    ev = DoorEvent(
        scanned_at=datetime.now(UTC),
        dormitory_id=1,
        room_id=1,
        badge_code="B-1",
        species_type_id=Species.SAVANNA,
        granted=True,
        weight_kg=5400.0,
        tariff_eur=Decimal("0.00"),
    )
    assert_type(ev.scanned_at, datetime)
