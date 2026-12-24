from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import Booking, Guest


def verify_disambiguated_join_types() -> None:
    q_disambig = pgd.select(Booking).join(Guest, via=Booking.primary_guest_id)
    assert_type(q_disambig, pgt.Select[Booking])
