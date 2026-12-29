from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm import typing as pgt
from pgdorm.runtime import min_postgres_version
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import (
    Guest,
    GuestReview,
    LoyaltyTier,
    LoyaltyTierType,
    Species,
    SpeciesType,
    StageGuestFeed,
)

# The guest corner of the Elephant Dormitory, created fresh per test so ids stay deterministic.
GUEST_TABLES: tuple[pgd.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest, GuestReview)


async def test_insert_and_select_binary_roundtrip(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(*GUEST_TABLES)
    assert pg_db.server_version_num >= 180_000

    jumbo = await pg_db.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Savanna",
                peanut_points=1234,
                phone=None,
            )
        )
        .returning(Guest)
    )
    assert jumbo == pg_snapshot
    # Verify true C-level __slots__ (zero per-instance __dict__) and hashable Col descriptors
    assert not hasattr(jumbo, "__dict__")
    assert len({Guest.guest_id, Guest.email}) == 2

    fetched = await pg_db.one_or_none(
        pgd.select(Guest).where((Guest.email == "jumbo@savanna.org") & Guest.phone.is_null())
    )
    assert fetched == jumbo

    # Single-shape null-safe comparisons (`IS [NOT] DISTINCT FROM`) + 3-state `pg.UNSET` patch
    pip = await pg_db.one(
        pgd.insert(Guest)
        .values(Guest(email="pip@borneo.org", first_name="Pip", last_name="Borneo", phone="+60-1"))
        .returning(Guest)
    )
    assert (await pg_db.all(pgd.select(Guest).where(Guest.phone.is_not_distinct_from(None)))) == [
        jumbo
    ]
    assert (
        await pg_db.all(pgd.select(Guest).where(Guest.phone.is_not_distinct_from("+60-1")))
    ) == [pip]
    assert (await pg_db.all(pgd.select(Guest).where(Guest.phone.is_distinct_from(None)))) == [pip]

    # Pool-scoped dry-run compile emits the table's explicit schema
    compiled = pg_db.compile(pgd.select(Guest).where(Guest.phone.is_not_distinct_from(None)))
    assert "desk.guest" in compiled.sql
    assert compiled.cacheable is True

    patched = await pg_db.one(
        pgd.update(Guest)
        .set(first_name=pgd.UNSET, phone=None, peanut_points=0)
        .where(Guest.guest_id == pip.guest_id)
        .returning(Guest)
    )
    assert patched.first_name == "Pip"  # UNSET left untouched
    assert patched.phone is None  # None explicitly cleared to SQL NULL
    assert patched.peanut_points == 0  # falsy zero explicitly written

    # Explicit full-table DML opt-in works end-to-end
    deleted_all = await pg_db.execute(
        pgd.delete(Guest).allow_full_table(reason="clear isolated test schema")
    )
    assert deleted_all == 2


def _review(guest_id: int, title: str, *, featured: bool, score: str) -> GuestReview:
    return GuestReview(
        guest_id=guest_id,
        title=title,
        body=f"{title} at the Elephant Dormitory",
        score=Decimal(score),
        featured=featured,
    )


async def test_bulk_unnest_insert_in_any_update_and_delete(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(*GUEST_TABLES)

    jumbo = await pg_db.one(
        pgd.insert(Guest)
        .values(Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Savanna"))
        .returning(Guest)
    )

    # Bulk insert via PostgreSQL `UNNEST(...) WITH ORDINALITY` (1 fixed SQL & ordered RETURNING!)
    created = await pg_db.all(
        pgd.insert(GuestReview)
        .values(
            [
                _review(jumbo.guest_id, "Mud Spa", featured=True, score="91.00"),
                _review(jumbo.guest_id, "Noisy Pipes", featured=False, score="40.00"),
                _review(jumbo.guest_id, "Peanut Buffet", featured=True, score="97.50"),
                _review(jumbo.guest_id, "Reinforced Floor", featured=True, score="88.00"),
            ],
        )
        .returning(GuestReview)
        .tag("quickstart.bulk_insert_reviews")
    )
    assert created == pg_snapshot(name="created_reviews")

    # Filter with `= ANY($1::int8[])` (never variable-length `IN (...)`)
    selected = await pg_db.all(
        pgd.select(GuestReview)
        .where(
            GuestReview.guest_review_id.in_any(
                [created[0].guest_review_id, created[2].guest_review_id]
            )
        )
        .order_by(GuestReview.score.desc())
        .tag("quickstart.reviews_by_ids")
    )
    assert selected == pg_snapshot(name="selected_reviews")

    # UPDATE ... RETURNING
    updated = await pg_db.one(
        pgd.update(GuestReview)
        .set(featured=True, score=Decimal("75.00"))
        .where(GuestReview.guest_review_id == created[1].guest_review_id)
        .returning(GuestReview)
        .tag("quickstart.feature_review")
    )
    assert updated == pg_snapshot(name="updated_review")

    # DELETE ... RETURNING
    deleted = await pg_db.one(
        pgd.delete(GuestReview)
        .where(GuestReview.guest_review_id == created[0].guest_review_id)
        .returning(GuestReview)
        .tag("quickstart.delete_review")
    )
    assert deleted == pg_snapshot(name="deleted_review")
    remaining = await pg_db.all(pgd.select(GuestReview).order_by(GuestReview.guest_review_id.asc()))
    assert [r.guest_review_id for r in remaining] == [2, 3, 4]


@pytest.mark.pool_mode("direct")
async def test_single_rtt_pipeline_and_warm_prepared_cache(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(*GUEST_TABLES)

    pip = await pg_db.one(
        pgd.insert(Guest)
        .values(Guest(email="pip@borneo.org", first_name="Pip", last_name="Borneo"))
        .returning(Guest)
    )
    await pg_db.all(
        pgd.insert(GuestReview)
        .values(
            [
                _review(pip.guest_id, "One", featured=True, score="60.00"),
                _review(pip.guest_id, "Two", featured=True, score="80.00"),
            ],
        )
        .returning(GuestReview)
    )

    # Cold pipeline: 2 separate statements flushed in ONE PostgreSQL network round-trip!
    async with pg_db.trace() as cold, pg_db.pipeline() as pipe:
        guest_h = pipe.add(
            pgd.select(Guest).where(Guest.guest_id == pip.guest_id).tag("quickstart.get_guest")
        )
        reviews_h = pipe.add(
            pgd.select(GuestReview)
            .where(GuestReview.guest_id == pip.guest_id)
            .order_by(GuestReview.score.desc())
            .tag("quickstart.reviews_by_guest")
        )

    assert guest_h.one() == pg_snapshot(name="pipelined_guest")
    assert reviews_h.all() == pg_snapshot(name="pipelined_reviews")
    assert cold == pg_snapshot(name="pipeline_trace")
    # Critical invariants remain explicit assertions (never hidden only in snapshots!)
    assert cold.rtts == 1
    assert cold.statement_count == 2

    # Warm pipeline: 1 RTT AND 100% prepared-statement cache hits (zero Parse messages!)
    async with pg_db.trace() as warm, pg_db.pipeline() as pipe:
        pipe.add(
            pgd.select(Guest).where(Guest.guest_id == pip.guest_id).tag("quickstart.get_guest")
        )
        pipe.add(
            pgd.select(GuestReview)
            .where(GuestReview.guest_id == pip.guest_id)
            .order_by(GuestReview.score.desc())
            .tag("quickstart.reviews_by_guest")
        )

    assert warm.rtts == 1
    assert warm.statement_count == 2
    assert warm.all_prepared_cache_hits


async def test_auto_fk_index_created_and_container_ready(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    rows = await pg_db.all(
        pgd.select_expr(
            pgd.cast(pgd.func("current_setting", pgd.lit("server_version_num")), pgd.types.Int4)
        )
    )
    ver = rows[0][0]
    assert isinstance(ver, int)
    assert ver >= min_postgres_version()
    assert pg_db.schema == "public"
    assert pg_info.major_version >= 18

    await pg_db.create_all(*GUEST_TABLES)
    idx_cls = pgm_catalog.PgClass.alias("i")
    tbl_cls = pgm_catalog.PgClass.alias("t")
    idx_rows = await pg_db.all(
        pgd.select(pgm_catalog.PgIndex)
        .join(idx_cls, on=pgm_catalog.PgIndex.indexrelid == idx_cls.oid)
        .join(tbl_cls, on=pgm_catalog.PgIndex.indrelid == tbl_cls.oid)
        .join(pgm_catalog.PgNamespace, on=tbl_cls.relnamespace == pgm_catalog.PgNamespace.oid)
        .columns(idx_cls.relname)
        .where((pgm_catalog.PgNamespace.nspname == "desk") & (tbl_cls.relname == "guest_review"))
    )
    review_snap = pgdm.snapshot_from_tables(*GUEST_TABLES, schema=pg_db.schema).tables[
        "desk.guest_review"
    ]
    expected_fk_idx = next(i.name for i in review_snap.indexes if i.columns == ("guest_id",))
    assert expected_fk_idx in {r[0] for r in idx_rows}


async def test_insert_many_uses_server_default_for_rows_that_omit_a_defaulted_column(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(*GUEST_TABLES)
    rows = await pg_db.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(email="a@herd.org", first_name="A", last_name="Herd"),
                Guest(
                    email="b@herd.org",
                    first_name="B",
                    last_name="Herd",
                    phone=None,
                ),
                Guest(
                    email="c@herd.org",
                    first_name="C",
                    last_name="Herd",
                    phone="+1-555-0100",
                ),
            ],
        )
        .returning(Guest)
    )
    assert all(isinstance(r.public_id, UUID) and r.public_id.version == 7 for r in rows)
    assert rows[0].phone is None
    assert rows[1].phone is None
    assert rows[2].phone == "+1-555-0100"

    # Mixed explicit vs omitted identity falls back cleanly to VALUES with literal DEFAULT
    id_rows = await pg_db.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(email="auto@herd.org", first_name="Auto", last_name="Id"),
                Guest(
                    guest_id=999, email="explicit@herd.org", first_name="Explicit", last_name="Id"
                ),
            ],
        )
        .returning(Guest)
    )
    assert id_rows[0].guest_id > 0
    assert id_rows[1].guest_id == 999


def _herd(email: str, first_name: str, peanut_points: int) -> Guest:
    return Guest(email=email, first_name=first_name, last_name="Herd", peanut_points=peanut_points)


async def test_on_conflict_do_update_single_and_bulk_unnest_upsert(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(*GUEST_TABLES)
    created = await pg_db.one(
        pgd.insert(Guest)
        .values(_herd("one@herd.org", "Initial 1", 10))
        .on_conflict_do_update(
            Guest.email,
            first_name=pgd.excluded(Guest.first_name),
            peanut_points=pgd.excluded(Guest.peanut_points),
        )
        .returning(Guest)
    )
    assert created.first_name == "Initial 1"

    # Single-row upsert updates existing row in 1 RTT
    async with pg_db.trace() as tr_one:
        updated = await pg_db.one(
            pgd.insert(Guest)
            .values(_herd("one@herd.org", "Renamed 1", 25))
            .on_conflict_do_update(Guest.email, update_cols=(Guest.first_name, Guest.peanut_points))
            .returning(Guest)
        )
    assert tr_one.rtts == 1
    assert updated.guest_id == created.guest_id
    assert updated.first_name == "Renamed 1"
    assert updated.peanut_points == 25

    # Bulk UNNEST upsert preserves O(1) shape_hash across batch sizes + supports WHERE filter
    def bulk(guests: list[Guest]) -> pgt.Returning[Guest]:
        return (
            pgd.insert(Guest)
            .values(guests)
            .on_conflict_do_update(
                Guest.email,
                update_cols=(Guest.first_name, Guest.peanut_points),
                where=Guest.first_name != "Renamed 1",
            )
            .returning(Guest)
        )

    q_bulk_1 = bulk([_herd("one@herd.org", "Blocked", 1)])
    q_bulk_2 = bulk([_herd("one@herd.org", "Skip Me", 1), _herd("two@herd.org", "Brand New", 7)])
    c1, c2 = pgd.compile(q_bulk_1), pgd.compile(q_bulk_2)
    assert "FROM unnest(" in c1.sql
    assert c1.cacheable
    assert c1.shape_hash == c2.shape_hash

    async with pg_db.trace() as tr_bulk:
        upserted = await pg_db.all(q_bulk_2)
    assert tr_bulk.rtts == 1
    # one@ matched the conflict but WHERE blocked the update; two@ was inserted!
    assert [r.email for r in upserted] == ["two@herd.org"]
    row1 = await pg_db.one(pgd.select(Guest).where(Guest.email == "one@herd.org"))
    assert row1.first_name == "Renamed 1"
    assert row1.peanut_points == 25


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestPayload:
    email: str
    first_name: str
    last_name: str
    peanut_points: int
    species_type_id: Species = Species.SAVANNA


async def test_insert_stage_and_upsert_by_name_live_single_rtt(pg_db: TestDB) -> None:
    await pg_db.create_all(*GUEST_TABLES)

    # 1. Single Insert.values(..., by_name=True, **overrides) in 1 RTT
    async with pg_db.trace() as tr_one:
        first = await pg_db.one(
            pgd.insert(Guest)
            .values(
                GuestPayload(
                    email="s1@herd.org", first_name="First", last_name="H", peanut_points=5
                ),
                by_name=True,
                loyalty_tier_type_id=LoyaltyTier.GOLD,
            )
            .returning(Guest)
        )
    assert tr_one.rtts == 1
    assert first.loyalty_tier_type_id is LoyaltyTier.GOLD

    # 2. insert_many(..., by_name=True) + on_conflict_do_update(..., by_name=True) preserves
    #    both server-defaulted public_id (uuidv7) AND unprovided loyalty tier on existing rows.
    async with pg_db.trace() as tr_bulk:
        synced = await pg_db.all(
            pgd.insert(Guest)
            .values(
                [
                    GuestPayload(
                        email="s1@herd.org",
                        first_name="First Updated",
                        last_name="H",
                        peanut_points=9,
                    ),
                    GuestPayload(
                        email="s2@herd.org", first_name="Second", last_name="H", peanut_points=3
                    ),
                ],
                by_name=True,
            )
            .on_conflict_do_update(Guest.email, by_name=True)
            .returning(Guest)
        )
    assert tr_bulk.rtts == 1
    by_email = {r.email: r for r in synced}
    assert by_email["s1@herd.org"].public_id == first.public_id
    assert by_email["s1@herd.org"].loyalty_tier_type_id is LoyaltyTier.GOLD
    assert by_email["s1@herd.org"].first_name == "First Updated"
    assert by_email["s1@herd.org"].peanut_points == 9
    assert by_email["s2@herd.org"].loyalty_tier_type_id is LoyaltyTier.CALF

    # 3. pipe.stage(..., by_name=True) + MERGE in 1 RTT + Table on_conflict_do_update(exclude=...)
    async with (
        pg_db.trace() as tr_stage,
        pg_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(
            StageGuestFeed,
            [
                GuestPayload(
                    email="s2@herd.org", first_name="Second Merged", last_name="H", peanut_points=12
                ),
                GuestPayload(
                    email="s3@herd.org", first_name="Third", last_name="H", peanut_points=1
                ),
            ],
            pgd.StageOptions(
                by_name=True,
                index_on=(StageGuestFeed.email,),
                analyze=True,
            ),
        )
        h_merged = pipe.add(
            pgd.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_matched_update(by_name=True, exclude=(StageGuestFeed.loyalty_tier_type_id,))
            .when_not_matched_insert(by_name=True)
            .returning(Guest)
        )
    assert tr_stage.rtts == 1
    merged_by_email = {r.email: r for r in h_merged.all()}
    assert merged_by_email["s2@herd.org"].first_name == "Second Merged"
    assert merged_by_email["s2@herd.org"].peanut_points == 12
    assert merged_by_email["s3@herd.org"].first_name == "Third"

    async with pg_db.trace() as tr_excl:
        excl_row = await pg_db.one(
            pgd.insert(Guest)
            .values(
                Guest(
                    email="s1@herd.org",
                    first_name="Gold Kept",
                    last_name="H",
                    loyalty_tier_type_id=LoyaltyTier.CALF,
                    peanut_points=10,
                )
            )
            .on_conflict_do_update(Guest.email, by_name=True, exclude=(Guest.loyalty_tier_type_id,))
            .returning(Guest)
        )
    assert tr_excl.rtts == 1
    assert excl_row.public_id == first.public_id
    assert excl_row.loyalty_tier_type_id is LoyaltyTier.GOLD
    assert excl_row.first_name == "Gold Kept"


async def test_open_expression_algebra_atomic_counter_case_and_subqueries(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(*GUEST_TABLES)
    guests = await pg_db.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(
                    email="a@herd.org",
                    first_name="A",
                    last_name="Herd",
                    peanut_points=10,
                    marketing_opt_in=True,
                    reinforced_floor=True,
                    pillow="hay",
                ),
                Guest(email="b@herd.org", first_name="B", last_name="Herd", peanut_points=3),
            ],
        )
        .returning(Guest)
    )
    await pg_db.execute(
        pgd.insert(GuestReview).values(
            _review(guests[0].guest_id, "Hay pillows", featured=False, score="80.00")
        )
    )

    # Atomic counter decrement (`SET peanut_points = peanut_points - $1`) in 1 RTT!
    async with pg_db.trace() as tr_dec:
        updated = await pg_db.one(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points - 2)
            .where((Guest.email == "a@herd.org") & (Guest.peanut_points >= 2))
            .returning(Guest)
        )
    assert tr_dec.rtts == 1
    assert updated.peanut_points == 8

    # CASE + arithmetic + relational predicates + EXISTS + scalar subquery + BETWEEN + <> ALL
    has_review = pgd.exists(
        pgd.select(GuestReview)
        .columns(GuestReview.guest_review_id)
        .where(GuestReview.guest_id == Guest.guest_id)
    )
    most_points = pgd.subquery(pgd.select(Guest).columns(pgd.fn.max(Guest.peanut_points)))
    rows = await pg_db.all(
        pgd.select(Guest)
        .columns(
            Guest.first_name.concat("-ok").alias("name_tag"),
            pgd.case((Guest.peanut_points >= 5, "plenty"), else_="low").alias("level"),
            Guest.pillow,
        )
        .where(
            Guest.peanut_points.between(1, 20)
            & Guest.marketing_opt_in.is_true()
            & Guest.reinforced_floor.is_true()
            & Guest.email.ne_all(["z@herd.org"])
            & has_review
            & (Guest.peanut_points == most_points)
        )
    )
    assert rows == [("A-ok", "plenty", "hay")]
