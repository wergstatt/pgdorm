from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import anything, assert_matches, make_factory, unordered
from tests.test_support.dorm import Guest, GuestReview, Region


@pytest.mark.integration
async def test_multi_table_dml_writable_ctes_and_qualify(dorm_db: pgd.Pool) -> None:
    g_emails, g_billing = await make_factory(Guest).create_many(
        dorm_db,
        [
            {"email": "emails@dorm.test", "first_name": "emails", "marketing_opt_in": True},
            {"email": "billing@dorm.test", "first_name": "billing", "marketing_opt_in": False},
        ],
        last_name="Queue",
    )
    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {"guest": g_emails, "title": "emails", "body": "pending", "score": Decimal(10)},
            {"guest": g_emails, "title": "emails", "body": "pending", "score": Decimal(30)},
            {"guest": g_emails, "title": "emails", "body": "pending", "score": Decimal(20)},
            {"guest": g_billing, "title": "billing", "body": "done", "score": Decimal(5)},
            {"guest": g_billing, "title": "billing", "body": "pending", "score": Decimal(1)},
        ],
    )

    # (a) Atomic claim via WITH candidate + UPDATE ... FROM ... RETURNING ...
    # Pool.one() wraps multi-row-capable CTE DML in an explicit transaction (2 RTTs)
    # so any cardinality mismatch rolls back atomically instead of autocommitting.
    cand = pgd.cte(
        "candidate",
        pgd.select(GuestReview)
        .columns(GuestReview.guest_review_id)
        .where((GuestReview.title == "emails") & (GuestReview.body == "pending"))
        .order_by(GuestReview.score.desc())
        .limit(1)
        .for_update(skip_locked=True),
        columns=("target_id",),
    )
    claim_q = pgd.with_(
        cand,
        query=pgd.update(GuestReview)
        .set(body="running")
        .from_(cand)
        .where(GuestReview.guest_review_id == cand[GuestReview.guest_review_id.alias("target_id")])
        .returning(GuestReview.guest_review_id, GuestReview.body, GuestReview.score),
    )
    async with dorm_db.trace() as tr:
        claimed = await dorm_db.one(claim_q)
    assert tr.rtts == 2
    assert_matches(claimed, (anything(), "running", Decimal(30)))

    # (b) DELETE ... USING ... RETURNING ... + writable CTE archive in 1 RTT
    del_using = (
        pgd.delete(GuestReview)
        .using(Guest)
        .where(
            (GuestReview.title == Guest.first_name)
            & Guest.marketing_opt_in.is_false()
            & (GuestReview.body == "pending")
        )
        .returning(GuestReview.guest_review_id)
    )
    async with dorm_db.trace() as tr:
        removed_ids = await dorm_db.all(del_using)
    assert tr.rtts == 1
    assert len(removed_ids) == 1

    deleted_cte = pgd.cte(
        "deleted",
        pgd.delete(GuestReview)
        .where(GuestReview.body == "done")
        .returning(GuestReview.title, GuestReview.body),
    )
    archive_q = pgd.with_(
        deleted_cte,
        query=pgd.insert(Region)
        .from_select(
            pgd.select(deleted_cte).columns(
                deleted_cte[GuestReview.title],
                deleted_cte[GuestReview.body],
            ),
            columns=[Region.code, Region.name],
        )
        .returning(Region.code, Region.name),
    )
    async with dorm_db.trace() as tr:
        archived = await dorm_db.all(archive_q)
    assert tr.rtts == 1
    assert archived == [("billing", "done")]

    # (c) Top-2 per group via ranked CTE window function
    rn = (
        pgd.fn.row_number()
        .over(partition_by=[GuestReview.title], order_by=[GuestReview.score.desc()])
        .alias("rn")
    )
    ranked = pgd.cte(
        "ranked",
        pgd.select(GuestReview).columns(
            GuestReview.title,
            GuestReview.score,
            rn,
        ),
    )
    top2_q = pgd.with_(
        ranked,
        query=pgd.select(ranked)
        .columns(ranked[GuestReview.title], ranked[GuestReview.score])
        .where(ranked[rn] <= 2)
        .order_by(ranked[GuestReview.score].desc()),
    )
    top2 = await dorm_db.all(top2_q)
    assert [r[1] for r in top2] == [Decimal(30), Decimal(20)]


@pytest.mark.integration
async def test_lateral_explicit_join_combinators_funcs_and_operators(dorm_db: pgd.Pool) -> None:
    g_alpha, g_beta = await make_factory(Guest).create_many(
        dorm_db,
        [
            {"email": "alpha@dorm.test", "first_name": "alpha"},
            {"email": "beta@dorm.test", "first_name": "beta"},
        ],
        last_name="W",
        marketing_opt_in=True,
    )
    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {"guest": g_alpha, "title": "alpha", "body": "ok", "score": Decimal(10)},
            {"guest": g_alpha, "title": "alpha", "body": "ok", "score": Decimal(30)},
            {"guest": g_alpha, "title": "alpha", "body": "warn", "score": Decimal(20)},
            {"guest": g_beta, "title": "beta", "body": "err", "score": Decimal(5)},
        ],
    )

    # (d) LEFT JOIN LATERAL Top-2 per parent + explicit Select.join(..., on=...) + CTE-rooted join
    w_a = Guest.alias("w")
    j_a = GuestReview.alias("j")
    top_lat = pgd.lateral(
        pgd.select(j_a)
        .columns(j_a.score)
        .where(j_a.title == w_a.first_name)
        .order_by(j_a.score.desc())
        .limit(2),
        alias="top_j",
    )
    lat_rows = await dorm_db.all(
        pgd.select(w_a)
        .join_lateral(top_lat)
        .columns(w_a.first_name, top_lat[j_a.score])
        .order_by(w_a.first_name.asc(), top_lat[j_a.score].desc())
    )
    assert lat_rows == [
        ("alpha", Decimal(30)),
        ("alpha", Decimal(20)),
        ("beta", Decimal(5)),
    ]

    explicit_join_rows = await dorm_db.all(
        pgd.select(Guest)
        .join(
            GuestReview, kind=pgd.enums.JoinKind.INNER, on=(Guest.first_name == GuestReview.title)
        )
        .columns(Guest.first_name, pgd.fn.count())
        .group_by(Guest.first_name)
        .order_by(Guest.first_name.asc())
    )
    assert explicit_join_rows == [("alpha", 3), ("beta", 1)]

    w_cte = pgd.cte(
        "active_w",
        pgd.select(Guest).columns(Guest.first_name).where(Guest.marketing_opt_in.is_true()),
    )
    cte_join_rows = await dorm_db.all(
        pgd.with_(
            w_cte,
            query=pgd.select(w_cte)
            .join(GuestReview, on=(w_cte[Guest.first_name] == GuestReview.title))
            .columns(GuestReview.score)
            .order_by(GuestReview.score.desc())
            .limit(2),
        )
    )
    assert cte_join_rows == [(Decimal(30),), (Decimal(20),)]

    # (e) .pipe, pg.and_/pg.or_ with None, scalar/agg helpers, grouping sets/cube, and PG operators
    def filter_alpha(q: pgt.Select[GuestReview]) -> pgt.Select[GuestReview]:
        return q.where(pgd.and_(GuestReview.title == "alpha", None))

    piped = await dorm_db.all(
        pgd.select(GuestReview)
        .pipe(filter_alpha)
        .where(pgd.or_(None, None))
        .columns(
            pgd.fn.string_agg(GuestReview.body, ",", order_by=[GuestReview.score.asc()]),
            pgd.fn.percentile_cont(0.5, order_by=GuestReview.score),
            pgd.fn.coalesce(pgd.fn.nullif(pgd.lit("x"), "x"), "fallback"),
            pgd.fn.greatest(pgd.lit(1), pgd.lit(5)),
            pgd.fn.least(pgd.lit(1), pgd.lit(5)),
            pgd.fn.bool_and(GuestReview.score > 0),
            pgd.fn.bool_or(GuestReview.score > 25),
        )
    )
    assert piped == [("ok,warn,ok", 20.0, "fallback", 5, 1, True, True)]

    cube_rows = await dorm_db.all(
        pgd.select(GuestReview)
        .columns(GuestReview.title, pgd.fn.count())
        .group_by(pgd.fn.cube(GuestReview.title))
        .order_by(GuestReview.title.asc(nulls_last=True))
    )
    assert cube_rows == [("alpha", 3), ("beta", 1), (None, 4)]

    gs_rows = await dorm_db.all(
        pgd.select(GuestReview)
        .columns(GuestReview.title, pgd.fn.count())
        .group_by(pgd.fn.grouping_sets([GuestReview.title], ()))
        .order_by(GuestReview.title.asc(nulls_last=True))
    )
    assert gs_rows == [("alpha", 3), ("beta", 1), (None, 4)]

    op_rows = await dorm_db.all(
        pgd.select(GuestReview)
        .columns(GuestReview.score)
        .where(
            pgd.and_(
                GuestReview.body.not_ilike("%ERR%"),
                GuestReview.body.regex("^o"),
                GuestReview.body.iregex("^OK$"),
                GuestReview.body.not_regex("^w"),
                GuestReview.body.not_iregex("^WARN"),
                GuestReview.score < Decimal(20),
            )
        )
    )
    assert op_rows == [(Decimal(10),)]

    # (f) Constant-shape pg.update_many() compiling to UPDATE ... FROM UNNEST
    guests = await dorm_db.all(pgd.select(Guest).order_by(Guest.guest_id.asc()))
    updates_2 = [
        {"guest_id": guests[0].guest_id, "peanut_points": 55},
        {"guest_id": guests[1].guest_id, "peanut_points": 77},
    ]
    stmt_2 = pgd.update_many(
        Guest, updates_2, fields=(Guest.peanut_points,), by_name=True
    ).returning(Guest.guest_id, Guest.peanut_points)
    returned = await dorm_db.all(stmt_2)
    assert_matches(
        returned,
        unordered([(guests[0].guest_id, 55), (guests[1].guest_id, 77)]),
    )
    # Updating via Table instances with a different row count shares the exact same SQL shape.
    g0 = await dorm_db.get(Guest, guests[0].guest_id)
    assert g0 is not None
    g0.peanut_points = 88
    stmt_1 = pgd.update_many(Guest, [g0], fields=(Guest.peanut_points,))
    assert (
        pgd.compile(stmt_1).shape_hash
        == pgd.compile(
            pgd.update_many(Guest, updates_2, fields=(Guest.peanut_points,), by_name=True)
        ).shape_hash
    )
    assert await dorm_db.execute(stmt_1) == 1
    assert (
        await dorm_db.scalar(
            pgd.select(Guest).columns(Guest.peanut_points).where(Guest.guest_id == g0.guest_id)
        )
        == 88
    )
