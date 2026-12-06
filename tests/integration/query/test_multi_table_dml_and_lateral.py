from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import Guest, GuestReview, Region


@pytest.mark.integration
async def test_multi_table_dml_writable_ctes_and_qualify(dorm_db: pg.Pool) -> None:
    guests = await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="emails@dorm.test",
                    first_name="emails",
                    last_name="Queue",
                    marketing_opt_in=True,
                ),
                Guest(
                    email="billing@dorm.test",
                    first_name="billing",
                    last_name="Queue",
                    marketing_opt_in=False,
                ),
            ],
        ).returning(Guest)
    )
    g_emails, g_billing = guests
    await dorm_db.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=g_emails.guest_id,
                    title="emails",
                    body="pending",
                    score=Decimal(10),
                    meta={"env": "prod", "a": 1},
                ),
                GuestReview(
                    guest_id=g_emails.guest_id,
                    title="emails",
                    body="pending",
                    score=Decimal(30),
                    meta={"env": "prod", "a": 2, "b": 3},
                ),
                GuestReview(
                    guest_id=g_emails.guest_id,
                    title="emails",
                    body="pending",
                    score=Decimal(20),
                    meta={"env": "staging", "a": 1},
                ),
                GuestReview(
                    guest_id=g_billing.guest_id,
                    title="billing",
                    body="done",
                    score=Decimal(5),
                    meta={"env": "prod"},
                ),
                GuestReview(
                    guest_id=g_billing.guest_id,
                    title="billing",
                    body="pending",
                    score=Decimal(1),
                    meta={"env": "dev"},
                ),
            ],
        )
    )

    # (a) Atomic claim in 1 RTT via WITH candidate + UPDATE ... FROM ... RETURNING ...
    cand = pg.cte(
        "candidate",
        pg.select(GuestReview)
        .columns(GuestReview.guest_review_id)
        .where((GuestReview.title == "emails") & (GuestReview.body == "pending"))
        .order_by(GuestReview.score.desc())
        .limit(1)
        .for_update(skip_locked=True),
        columns=("target_id",),
    )
    claim_q = pg.with_(
        cand,
        query=pg.update(GuestReview)
        .set(body="running")
        .from_(cand)
        .where(GuestReview.guest_review_id == cand.col("target_id", int))
        .returning(GuestReview.guest_review_id, GuestReview.body, GuestReview.score),
    )
    async with dorm_db.trace() as tr:
        claimed = await dorm_db.one(claim_q)
    assert tr.rtts == 1
    assert claimed[1] == "running"
    assert claimed[2] == Decimal(30)

    # (b) DELETE ... USING ... RETURNING ... + writable CTE archive in 1 RTT
    del_using = (
        pg.delete(GuestReview)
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

    deleted_cte = pg.cte(
        "deleted",
        pg.delete(GuestReview)
        .where(GuestReview.body == "done")
        .returning(GuestReview.title, GuestReview.body),
    )
    archive_q = pg.with_(
        deleted_cte,
        query=pg.insert(Region)
        .from_select(
            pg.select(deleted_cte).columns(
                deleted_cte.col("title", str),
                deleted_cte.col("body", str),
            ),
            columns=[Region.code, Region.name],
        )
        .returning(Region.code, Region.name),
    )
    async with dorm_db.trace() as tr:
        archived = await dorm_db.all(archive_q)
    assert tr.rtts == 1
    assert archived == [("billing", "done")]

    # (c) Select.qualify with inline window function without manual col_ref projection
    top2_q = (
        pg.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .qualify(
            pg.row_number().over(
                partition_by=[GuestReview.title],
                order_by=[GuestReview.score.desc()],
            )
            <= 2
        )
        .order_by(GuestReview.score.desc())
    )
    top2 = await dorm_db.all(top2_q)
    assert [r[1] for r in top2] == [Decimal(30), Decimal(20)]


@pytest.mark.integration
async def test_lateral_explicit_join_combinators_funcs_and_operators(dorm_db: pg.Pool) -> None:
    guests = await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="alpha@dorm.test",
                    first_name="alpha",
                    last_name="W",
                    marketing_opt_in=True,
                ),
                Guest(
                    email="beta@dorm.test",
                    first_name="beta",
                    last_name="W",
                    marketing_opt_in=True,
                ),
            ],
        ).returning(Guest)
    )
    g_alpha, g_beta = guests
    await dorm_db.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=g_alpha.guest_id,
                    title="alpha",
                    body="ok",
                    score=Decimal(10),
                    meta={"env": "prod", "a": 1, "b": 2},
                ),
                GuestReview(
                    guest_id=g_alpha.guest_id,
                    title="alpha",
                    body="ok",
                    score=Decimal(30),
                    meta={"env": "prod", "a": 1},
                ),
                GuestReview(
                    guest_id=g_alpha.guest_id,
                    title="alpha",
                    body="warn",
                    score=Decimal(20),
                    meta={"env": "dev", "b": 2},
                ),
                GuestReview(
                    guest_id=g_beta.guest_id,
                    title="beta",
                    body="err",
                    score=Decimal(5),
                    meta={"env": "staging"},
                ),
            ],
        )
    )

    # (d) LEFT JOIN LATERAL Top-2 per parent + explicit Select.join(..., on=...) + CTE-rooted join
    w_a = Guest.alias("w")
    j_a = GuestReview.alias("j")
    top_lat = pg.lateral(
        pg.select(j_a)
        .columns(j_a.score)
        .where(j_a.title == w_a.first_name)
        .order_by(j_a.score.desc())
        .limit(2),
        alias="top_j",
    )
    lat_rows = await dorm_db.all(
        pg.select(w_a)
        .join_lateral(top_lat)
        .columns(w_a.first_name, top_lat.col("score", Decimal))
        .order_by(w_a.first_name.asc(), top_lat.col("score", Decimal).desc())
    )
    assert lat_rows == [
        ("alpha", Decimal(30)),
        ("alpha", Decimal(20)),
        ("beta", Decimal(5)),
    ]

    explicit_join_rows = await dorm_db.all(
        pg.select(Guest)
        .join(GuestReview, kind=pg.enums.JoinKind.INNER, on=(Guest.first_name == GuestReview.title))
        .columns(Guest.first_name, pg.count())
        .group_by(Guest.first_name)
        .order_by(Guest.first_name.asc())
    )
    assert explicit_join_rows == [("alpha", 3), ("beta", 1)]

    w_cte = pg.cte(
        "active_w",
        pg.select(Guest).columns(Guest.first_name).where(Guest.marketing_opt_in.is_true()),
    )
    cte_join_rows = await dorm_db.all(
        pg.with_(
            w_cte,
            query=pg.select(w_cte)
            .join(GuestReview, on=(w_cte.col("first_name", str) == GuestReview.title))
            .columns(GuestReview.score)
            .order_by(GuestReview.score.desc())
            .limit(2),
        )
    )
    assert cte_join_rows == [(Decimal(30),), (Decimal(20),)]

    # (e) .pipe, pg.and_/pg.or_ with None, scalar/agg helpers, grouping sets/cube, and PG operators
    def filter_alpha(q: pgt.Select[GuestReview]) -> pgt.Select[GuestReview]:
        return q.where(pg.and_(GuestReview.title == "alpha", None))

    piped = await dorm_db.all(
        pg.select(GuestReview)
        .pipe(filter_alpha)
        .where(pg.or_(None, None))
        .columns(
            pg.string_agg(GuestReview.body, ",", order_by=[GuestReview.score.asc()]),
            pg.percentile_cont(0.5, order_by=GuestReview.score),
            pg.coalesce(pg.nullif(pg.lit("x"), "x"), "fallback"),
            pg.greatest(pg.lit(1), pg.lit(5)),
            pg.least(pg.lit(1), pg.lit(5)),
            pg.bool_and(GuestReview.score > 0),
            pg.bool_or(GuestReview.score > 25),
        )
    )
    assert piped == [("ok,warn,ok", 20.0, "fallback", 5, 1, True, True)]

    cube_rows = await dorm_db.all(
        pg.select(GuestReview)
        .columns(GuestReview.title, pg.count())
        .group_by(pg.cube(GuestReview.title))
        .order_by(GuestReview.title.asc(nulls_last=True))
    )
    assert cube_rows == [("alpha", 3), ("beta", 1), (None, 4)]

    gs_rows = await dorm_db.all(
        pg.select(GuestReview)
        .columns(GuestReview.title, pg.count())
        .group_by(pg.grouping_sets([GuestReview.title], ()))
        .order_by(GuestReview.title.asc(nulls_last=True))
    )
    assert gs_rows == [("alpha", 3), ("beta", 1), (None, 4)]

    op_rows = await dorm_db.all(
        pg.select(GuestReview)
        .columns(
            GuestReview.score,
            GuestReview.meta.json_delete("b"),
            GuestReview.meta.json_delete_path(["a"]),
        )
        .where(
            pg.and_(
                GuestReview.body.not_ilike("%ERR%"),
                GuestReview.body.regex("^o"),
                GuestReview.body.iregex("^OK$"),
                GuestReview.body.not_regex("^w"),
                GuestReview.body.not_iregex("^WARN"),
                GuestReview.meta.json_path_text("env") == "prod",
                GuestReview.meta.json_has_any_key(["b", "z"]),
                GuestReview.meta.json_has_all_keys(["a", "b"]),
                GuestReview.meta.contained_by({"env": "prod", "a": 1, "b": 2, "extra": True}),
            )
        )
    )
    assert len(op_rows) == 1
    assert op_rows[0][0] == Decimal(10)
    assert op_rows[0][1] == {"env": "prod", "a": 1}
    assert op_rows[0][2] == {"env": "prod", "b": 2}
