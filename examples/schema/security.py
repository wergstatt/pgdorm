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


class SecurityShift(SecurityTable):
    """A security-desk shift; once `closed_at` is set, desk logs cannot cite its `shift_code`."""

    security_shift_id: Col[int] = pg.pk(default=pg.identity())
    shift_code: Col[Code] = pg.col(unique=True)
    closed_at: Col[datetime | None] = pg.col(default=None)


@pg.trigger_function(schema="security")
def closed_shift_guard(tg: pg.TriggerContext[SecurityDeskLog]) -> pg.plpgsql.Body:
    closed_shift = pg.select(SecurityShift).where(
        (SecurityShift.shift_code == tg.new.shift_code) & SecurityShift.closed_at.is_not_null()
    )
    return pg.plpgsql.block(
        pg.plpgsql.if_(
            pg.exists(closed_shift),
            pg.plpgsql.raise_exception(
                "cannot log against a closed security shift",
                errcode="restrict_violation",
            ),
        ),
        pg.plpgsql.return_(tg.new),
    )


class SecurityDeskLog(SecurityTable, abstract=True):
    """Columns every security-desk table shares (an abstract mixin, never a table itself)."""

    logged_by: Col[str]
    shift_code: Col[Code]

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.Trigger(
                fn=closed_shift_guard,
                timing=pg.enums.TriggerTiming.BEFORE,
                events=(pg.enums.TriggerEvent.INSERT, pg.enums.TriggerEvent.UPDATE),
                for_each=pg.enums.TriggerLevel.ROW,
            ),
        )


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
