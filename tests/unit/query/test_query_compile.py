from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.testing import assert_compiles
from tests.test_support.dorm import (
    Booking,
    BookingStatusType,
    CardPayment,
    Charge,
    ChargeKindType,
    Dormitory,
    Guest,
    Region,
    Room,
    TaskKindType,
)


class JoinCovSample(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    region_id: pgd.Col[int] = pgd.fk(
        Region.region_id,
        options=pgd.FkOptions(auto_index=False),
        on_delete=pgd.enums.OnDelete.NO_ACTION,
    )
    dormitory_id: pgd.Col[int] = pgd.fk(
        Dormitory.dormitory_id,
        options=pgd.FkOptions(auto_index=False),
        on_delete=pgd.enums.OnDelete.NO_ACTION,
    )
    room_id: pgd.Col[int] = pgd.fk(
        Room.room_id,
        options=pgd.FkOptions(auto_index=False),
        on_delete=pgd.enums.OnDelete.NO_ACTION,
    )
    extra_id: pgd.Col[int] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(cls.region_id),
            pgd.Unique(cls.extra_id),
            pgd.Unique(cls.dormitory_id, cls.extra_id),
            pgd.Index(cls.extra_id),
            pgd.Index(cls.room_id),
        )


_CTE_REGION = pgd.cte("c_region", pgd.select(Region))
_CTE_REGION_2 = pgd.cte("c_region_2", pgd.select(Region))
_REG_ALIAS = Region.alias("rg")


_CARD_SCOPE = "payment_method_type_id = $"


@pytest.mark.parametrize(
    ("stmt", "expected_sql"),
    [
        pytest.param(
            pgd.select(Region),
            "SELECT region_id, code, name, parent_region_id\nFROM core.region",
            id="simple-select",
        ),
        pytest.param(
            pgd.select_expr(pgd.lit(TaskKindType.CLEANING)),
            "SELECT $1",
            id="select-expr-enum-lit",
        ),
        pytest.param(
            pgd.select(Region).columns(Region.name),
            "SELECT name\nFROM core.region",
            id="select-single-col",
        ),
        pytest.param(
            pgd.select(Region).columns(pgd.fn.lead(Region.name)),
            "SELECT lead(name)\nFROM core.region",
            id="lead-no-offset",
        ),
        pytest.param(
            pgd.select(Region).columns(pgd.fn.lead(Region.name, offset=2)),
            "SELECT lead(name, $1)\nFROM core.region",
            id="lead-int4-offset",
        ),
        pytest.param(
            pgd.insert_many(
                Charge,
                [
                    Charge(
                        booking_id=1,
                        charge_kind_type_id=ChargeKindType.NIGHTLY_RATE,
                        description="Night",
                        unit_price=Decimal("50.00"),
                    )
                ],
            ),
            "INSERT INTO desk.charge "
            "(booking_id, charge_kind_type_id, description, quantity, unit_price)\n"
            "SELECT u.c0, u.c1, u.c2, u.c3, u.c4\n"
            "FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)\n"
            "ORDER BY u.ord",
            id="insert-many-skips-generated",
        ),
        pytest.param(
            pgd.select(Region).join(JoinCovSample),
            "SELECT region.region_id, region.code, region.name, region.parent_region_id\n"
            "FROM core.region\n"
            "JOIN pg_temp.join_cov_sample USING (region_id)",
            id="join-pk-covered-fk",
        ),
        pytest.param(
            pgd.select(Dormitory).join(JoinCovSample),
            "SELECT dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, "
            "dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, "
            "dormitory.check_out, dormitory.city_tax, dormitory.opened_on\n"
            "FROM core.dormitory\n"
            "JOIN pg_temp.join_cov_sample USING (dormitory_id)",
            id="join-unique-covered-fk",
        ),
        pytest.param(
            pgd.select(Dormitory).join(_REG_ALIAS, via=Dormitory.region_id),
            "SELECT dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, "
            "dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, "
            "dormitory.check_out, dormitory.city_tax, dormitory.opened_on\n"
            "FROM core.dormitory\n"
            "JOIN core.region AS rg ON dormitory.region_id = rg.region_id",
            id="join-aliased-via-fk",
        ),
        pytest.param(
            pgd.select(Region).join_cte(
                _CTE_REGION, _CTE_REGION[Region.region_id], Region.region_id
            ),
            "WITH c_region AS (\n"
            "  SELECT region_id, code, name, parent_region_id\n"
            "  FROM core.region\n"
            ")\n"
            "SELECT region.region_id, region.code, region.name, region.parent_region_id\n"
            "FROM core.region\n"
            "JOIN c_region ON c_region.region_id = region.region_id",
            id="join-cte-from-table",
        ),
        pytest.param(
            pgd.select(_CTE_REGION)
            .columns(_CTE_REGION[Region.region_id])
            .join_cte(
                _CTE_REGION_2,
                _CTE_REGION[Region.region_id],
                _CTE_REGION_2[Region.region_id],
            ),
            "WITH c_region AS (\n"
            "  SELECT region_id, code, name, parent_region_id\n"
            "  FROM core.region\n"
            "),\n"
            "c_region_2 AS (\n"
            "  SELECT region_id, code, name, parent_region_id\n"
            "  FROM core.region\n"
            ")\n"
            "SELECT c_region.region_id\n"
            "FROM c_region\n"
            "JOIN c_region_2 ON c_region.region_id = c_region_2.region_id",
            id="join-cte-from-cte",
        ),
    ],
)
def test_canonical_query_compilation(stmt: Any, expected_sql: str) -> None:
    assert_compiles(stmt, expected_sql)


def test_sti_variant_select_is_scoped_to_its_discriminator() -> None:
    assert _CARD_SCOPE in pgd.compile(pgd.select(CardPayment).where(CardPayment.amount > 1)).sql


def test_sti_variant_delete_is_scoped_to_its_discriminator() -> None:
    compiled = pgd.compile(pgd.delete(CardPayment).where(CardPayment.amount > 1))
    assert _CARD_SCOPE in compiled.sql, compiled.sql
    full = pgd.compile(pgd.delete(CardPayment).allow_full_table(reason="wipe cards only"))
    assert _CARD_SCOPE in full.sql, full.sql


def test_sti_variant_update_is_scoped_to_its_discriminator() -> None:
    compiled = pgd.compile(pgd.update(CardPayment).set(amount=5).where(CardPayment.amount > 1))
    assert _CARD_SCOPE in compiled.sql, compiled.sql
    full = pgd.compile(
        pgd.update(CardPayment).set(amount=5).allow_full_table(reason="reprice cards")
    )
    assert _CARD_SCOPE in full.sql, full.sql


def test_sti_variant_join_and_alias_are_scoped_to_discriminator() -> None:
    joined = pgd.compile(pgd.select(Booking).join(CardPayment, kind=pgd.enums.JoinKind.LEFT))
    assert "LEFT JOIN desk.payment ON" in joined.sql
    assert "payment.payment_method_type_id = $1" in joined.sql
    cp_alias = CardPayment.alias("cp")
    aliased = pgd.compile(pgd.select(cp_alias).where(cp_alias.amount > 0))
    assert "cp.payment_method_type_id = $1" in aliased.sql


def test_join_lint_accepts_fk_covered_by_explicit_index() -> None:
    compiled = pgd.compile(pgd.select(Room).join(JoinCovSample))
    assert "USING (room_id)" in compiled.sql


def test_join_resolution_respects_referenced_schema() -> None:
    class _OtherSchema:
        class Dormitory(pgd.Table, schema="unit_other"):
            dormitory_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.errors.JoinLintError):
        pgd.compile(pgd.select(Room).join(_OtherSchema.Dormitory))


def test_insert_default_values_without_values_call() -> None:
    class IdentityNode(pgd.Table, schema="public"):
        identity_node_id: pgd.Col[int] = pgd.pk()

    class OptionalNode(pgd.Table, schema="public"):
        optional_node_id: pgd.Col[int] = pgd.pk()
        label: pgd.Col[str | None] = pgd.col(default=None)

    c1 = pgd.compile(pgd.insert(IdentityNode).returning(IdentityNode))
    assert c1.sql == "INSERT INTO public.identity_node\nDEFAULT VALUES\nRETURNING identity_node_id"

    c2 = pgd.compile(pgd.insert(OptionalNode).returning(OptionalNode))
    assert c2.sql == (
        "INSERT INTO public.optional_node (label)\nVALUES ($1)\nRETURNING optional_node_id, label"
    )

    with pytest.raises(ValueError, match="Insert statement has no \\.values"):
        pgd.compile(pgd.insert(Region).returning(Region))

    class GuestbookEntry(pgd.Table, schema="public"):
        guestbook_entry_id: pgd.Col[int] = pgd.pk()
        doodle: pgd.Col[str | None]

    # A nullable column without a default is a required constructor field yet still optional SQL.
    c3 = pgd.compile(pgd.insert(GuestbookEntry).returning(GuestbookEntry))
    assert c3.sql == (
        "INSERT INTO public.guestbook_entry (doodle)\n"
        "VALUES ($1)\n"
        "RETURNING guestbook_entry_id, doodle"
    )


def test_updated_at_is_touched_on_every_update_and_stamps_are_never_written() -> None:
    # UPDATE re-stamps Booking.updated_at at a fixed, final SET position (constant SQL shape).
    upd = pgd.compile(pgd.update(Booking).set(reference_code="BK-2").where(Booking.booking_id == 1))
    assert upd.sql.endswith("  reference_code = $1,\n  updated_at = now()\nWHERE booking_id = $2")
    # Guest opts into created_at only, so its updates stay untouched.
    guest_upd = pgd.update(Guest).set(last_name="Tusk").where(Guest.guest_id == 1)
    assert "updated_at" not in pgd.compile(guest_upd).sql

    for stamp in ("created_at", "updated_at"):
        with pytest.raises(
            pgd.errors.QueryBuildError, match="maintains created_at/updated_at stamps"
        ):
            pgd.update(Booking).set(**{stamp: datetime(2026, 1, 1, tzinfo=UTC)})

    with pytest.raises(pgd.errors.SchemaLintError, match=r"requires `Col\[datetime\]`"):

        class NaiveStamp(pgd.Table, schema="public"):
            naive_stamp_id: pgd.Col[int] = pgd.pk()
            updated_at: pgd.Col[datetime | None] = pgd.updated_at()


def test_upsert_and_merge_update_arms_touch_updated_at_unless_mapped() -> None:
    stay = pgd.types.Range(lower=date(2026, 5, 1), upper=date(2026, 5, 3))
    upsert = (
        pgd.insert(Booking)
        .values(Booking(dormitory_id=1, primary_guest_id=1, stay=stay, reference_code="BK-1"))
        .on_conflict_do_update(
            Booking.reference_code,
            booking_status_type_id=pgd.excluded(Booking.booking_status_type_id),
        )
    )
    assert pgd.compile(upsert).sql.endswith(
        "  booking_status_type_id = EXCLUDED.booking_status_type_id,\n  updated_at = now()"
    )
    merge = pgd.merge(Booking).using(Booking).on(Booking.reference_code)
    touched = merge.when_matched_update(booking_status_type_id=Booking.booking_status_type_id)
    assert "    booking_status_type_id = s.booking_status_type_id,\n    updated_at = now()" in (
        pgd.compile(touched).sql
    )
    mapped = merge.when_matched_update(updated_at=Booking.created_at)
    assert "updated_at = now()" not in pgd.compile(mapped).sql
    _ = BookingStatusType


def test_updated_at_ignore_skips_noisy_only_updates_and_validates_names() -> None:
    from tests.test_support.model_fixtures import DormBulletin

    # Updating only ignored columns skips auto-stamping updated_at
    noisy_upd = pgd.compile(
        pgd.update(DormBulletin)
        .set(view_count=DormBulletin.view_count + 1)
        .where(DormBulletin.dorm_bulletin_id == 1)
    )
    assert "updated_at = now()" not in noisy_upd.sql

    # Updating a non-ignored column (even alongside an ignored one) re-stamps updated_at
    mixed_upd = pgd.compile(
        pgd.update(DormBulletin)
        .set(title="Updated", view_count=DormBulletin.view_count + 1)
        .where(DormBulletin.dorm_bulletin_id == 1)
    )
    assert "updated_at = now()" in mixed_upd.sql

    # ON CONFLICT DO UPDATE & MERGE obey ignore= identically
    noisy_upsert = pgd.compile(
        pgd.insert(DormBulletin)
        .values(DormBulletin(slug="b1", title="Hi"))
        .on_conflict_do_update(DormBulletin.slug, view_count=pgd.excluded(DormBulletin.view_count))
    )
    assert "updated_at = now()" not in noisy_upsert.sql

    noisy_merge = pgd.compile(
        pgd.merge(DormBulletin)
        .using(DormBulletin)
        .on(DormBulletin.slug)
        .when_matched_update(heartbeat_seq=DormBulletin.heartbeat_seq)
    )
    assert "updated_at = now()" not in noisy_merge.sql

    # Validation guardrails on ignore=
    with pytest.raises(pgd.errors.SchemaLintError, match="not a bare str"):
        pgd.updated_at(ignore="view_count")
    with pytest.raises(pgd.errors.SchemaLintError, match="non-empty column names"):
        pgd.updated_at(ignore=("",))
    with pytest.raises(pgd.errors.SchemaLintError, match="unknown column"):

        class BadUnknownIgnore(pgd.Table, schema="ext"):
            bad_unknown_ignore_id: pgd.Col[int] = pgd.pk()
            updated_at: pgd.Col[datetime] = pgd.updated_at(ignore=("nope",))

    with pytest.raises(pgd.errors.SchemaLintError, match="cannot ignore itself"):

        class BadSelfIgnore(pgd.Table, schema="ext"):
            bad_self_ignore_id: pgd.Col[int] = pgd.pk()
            updated_at: pgd.Col[datetime] = pgd.updated_at(ignore=("updated_at",))

    # Deduplicates repeated ignore entries cleanly
    spec = pgd.updated_at(ignore=("a", "a", "b"))
    assert spec.stamp_ignore == ("a", "b")
