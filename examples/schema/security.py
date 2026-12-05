from datetime import datetime

from examples.schema._types import Code, Money, SecurityTable, Species
from examples.schema.core import Dormitory
from examples.schema.front_desk import Guest
from examples.schema.housekeeping import Room

import pgdorm as pg
from pgdorm import Col


class DoorEvent(SecurityTable):
    door_event_id: Col[int] = pg.pk(default=pg.identity())
    scanned_at: Col[datetime] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pg.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.scanned_at),)


class SecurityDeskLog(SecurityTable, abstract=True):
    """Columns every security-desk table shares (an abstract mixin, never a table itself)."""

    logged_by: Col[str]
    shift_code: Col[Code]


class SecurityAlert(SecurityDeskLog):
    security_alert_id: Col[int] = pg.pk(default=pg.identity())
    wing: Col[Code] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.list(cls.wing),)


class KeycardIssue(SecurityDeskLog):
    keycard_issue_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.pk()
    badge_code: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.PartitionBy.hash(cls.guest_id),
            pg.ForeignKey(
                local_refs=(cls.guest_id,),
                ref_cols=(Guest.guest_id,),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )


class DoorEventDefault(SecurityTable, read_only=True):
    """The night auditor's read-only view of DoorEvent's catch-all partition (late scans)."""

    door_event_id: Col[int]
    scanned_at: Col[datetime]
    room_id: Col[int]
    badge_code: Col[str]
