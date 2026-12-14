from datetime import datetime

import pgdorm as pg
from pgdorm import Col
from schema._types import Code, Money, SecurityTable, Species
from schema.core import Dormitory
from schema.desk import Guest
from schema.ops import Room


class DoorEvent(SecurityTable):
    door_event_id: Col[int] = pg.pk()
    scanned_at: Col[datetime] = pg.partition_key()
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


class SecurityShift(SecurityTable):
    """A security-desk shift; once `closed_at` is set, desk logs should not cite its code."""

    security_shift_id: Col[int] = pg.pk()
    shift_code: Col[Code] = pg.col(unique=True)
    closed_at: Col[datetime | None] = pg.col(default=None)


class SecurityDeskLog(SecurityTable, abstract=True):
    """Columns every security-desk table shares (an abstract mixin, never a table itself)."""

    logged_by: Col[str]
    shift_code: Col[Code]


class SecurityAlert(SecurityDeskLog):
    security_alert_id: Col[int] = pg.pk()
    wing: Col[Code] = pg.partition_key()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.list(cls.wing),)


class KeycardIssue(SecurityDeskLog):
    keycard_issue_id: Col[int] = pg.pk()
    guest_id: Col[int] = pg.partition_key(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    badge_code: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.hash(cls.guest_id),)


class DoorEventDefault(SecurityTable, read_only=True):
    """The night auditor's read-only view of DoorEvent's catch-all partition (late scans)."""

    door_event_id: Col[int]
    scanned_at: Col[datetime]
    room_id: Col[int]
    badge_code: Col[str]
