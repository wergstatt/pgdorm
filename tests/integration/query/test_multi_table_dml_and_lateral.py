import pytest

import pgdorm as pg


class QueueJob(pg.Table, schema="public"):
    queue_job_id: pg.Col[int] = pg.pk(default=pg.identity())
    queue: pg.Col[str] = pg.col()
    status: pg.Col[str] = pg.col()
    priority: pg.Col[int] = pg.col()
    meta: pg.Col[pg.Jsonb[dict[str, object]]] = pg.col()


class QueueArchive(pg.Table, schema="public"):
    queue_archive_id: pg.Col[int] = pg.pk(default=pg.identity())
    queue: pg.Col[str] = pg.col()
    status: pg.Col[str] = pg.col()


class QueueWorker(pg.Table, schema="public"):
    queue_worker_id: pg.Col[int] = pg.pk(default=pg.identity())
    queue: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col()


@pytest.mark.integration
async def test_multi_table_dml_writable_ctes_and_qualify(pg_db: pg.Pool) -> None:
    await pg_db.create_all(QueueJob, QueueArchive, QueueWorker)
    await pg_db.execute(
        pg.insert_many(
            QueueWorker,
            [
                QueueWorker(queue="emails", active=True),
                QueueWorker(queue="billing", active=False),
            ],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            QueueJob,
            [
                QueueJob(
                    queue="emails", status="pending", priority=10, meta={"env": "prod", "a": 1}
                ),
                QueueJob(
                    queue="emails",
                    status="pending",
                    priority=30,
                    meta={"env": "prod", "a": 2, "b": 3},
                ),
                QueueJob(
                    queue="emails", status="pending", priority=20, meta={"env": "staging", "a": 1}
                ),
                QueueJob(queue="billing", status="done", priority=5, meta={"env": "prod"}),
                QueueJob(queue="billing", status="pending", priority=1, meta={"env": "dev"}),
            ],
        )
    )

    # (a) Atomic queue claim in 1 RTT via WITH candidate + UPDATE ... FROM ... RETURNING ...
    cand = pg.cte(
        "candidate",
        pg.select(QueueJob)
        .columns(QueueJob.queue_job_id)
        .where((QueueJob.queue == "emails") & (QueueJob.status == "pending"))
        .order_by(QueueJob.priority.desc())
        .limit(1)
        .for_update(skip_locked=True),
        columns=("target_id",),
    )
    claim_q = pg.with_(
        cand,
        query=pg.update(QueueJob)
        .set(status="running")
        .from_(cand)
        .where(QueueJob.queue_job_id == cand.col("target_id", int))
        .returning(QueueJob.queue_job_id, QueueJob.status, QueueJob.priority),
    )
    async with pg_db.trace() as tr:
        claimed = await pg_db.one(claim_q)
    assert tr.rtts == 1
    assert claimed[1] == "running"
    assert claimed[2] == 30

    # (b) DELETE ... USING ... RETURNING ... + writable CTE archive in 1 RTT
    del_using = (
        pg.delete(QueueJob)
        .using(QueueWorker)
        .where(
            (QueueJob.queue == QueueWorker.queue)
            & QueueWorker.active.is_false()
            & (QueueJob.status == "pending")
        )
        .returning(QueueJob.queue_job_id)
    )
    async with pg_db.trace() as tr:
        removed_ids = await pg_db.all(del_using)
    assert tr.rtts == 1
    assert len(removed_ids) == 1

    deleted_cte = pg.cte(
        "deleted",
        pg.delete(QueueJob)
        .where(QueueJob.status == "done")
        .returning(QueueJob.queue, QueueJob.status),
    )
    archive_q = pg.with_(
        deleted_cte,
        query=pg.insert(QueueArchive)
        .from_select(
            pg.select(deleted_cte).columns(
                deleted_cte.col("queue", str), deleted_cte.col("status", str)
            ),
            columns=[QueueArchive.queue, QueueArchive.status],
        )
        .returning(QueueArchive.queue, QueueArchive.status),
    )
    async with pg_db.trace() as tr:
        archived = await pg_db.all(archive_q)
    assert tr.rtts == 1
    assert archived == [("billing", "done")]

    # (c) Select.qualify with inline window function without manual col_ref projection
    top2_q = (
        pg.select(QueueJob)
        .columns(QueueJob.queue, QueueJob.priority)
        .qualify(
            pg.row_number().over(
                partition_by=[QueueJob.queue],
                order_by=[QueueJob.priority.desc()],
            )
            <= 2
        )
        .order_by(QueueJob.priority.desc())
    )
    top2 = await pg_db.all(top2_q)
    assert [r[1] for r in top2] == [30, 20]


@pytest.mark.integration
async def test_lateral_explicit_join_combinators_funcs_and_operators(pg_db: pg.Pool) -> None:
    await pg_db.create_all(QueueJob, QueueWorker)
    await pg_db.execute(
        pg.insert_many(
            QueueWorker,
            [
                QueueWorker(queue="alpha", active=True),
                QueueWorker(queue="beta", active=True),
            ],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            QueueJob,
            [
                QueueJob(
                    queue="alpha", status="ok", priority=10, meta={"env": "prod", "a": 1, "b": 2}
                ),
                QueueJob(queue="alpha", status="ok", priority=30, meta={"env": "prod", "a": 1}),
                QueueJob(queue="alpha", status="warn", priority=20, meta={"env": "dev", "b": 2}),
                QueueJob(queue="beta", status="err", priority=5, meta={"env": "staging"}),
            ],
        )
    )

    # (d) LEFT JOIN LATERAL Top-2 per parent + explicit Select.join(..., on=...) + CTE-rooted join
    w_a = QueueWorker.alias("w")
    j_a = QueueJob.alias("j")
    top_lat = pg.lateral(
        pg.select(j_a)
        .columns(j_a.priority)
        .where(j_a.queue == w_a.queue)
        .order_by(j_a.priority.desc())
        .limit(2),
        alias="top_j",
    )
    lat_rows = await pg_db.all(
        pg.select(w_a)
        .join_lateral(top_lat)
        .columns(w_a.queue, top_lat.col("priority", int))
        .order_by(w_a.queue.asc(), top_lat.col("priority", int).desc())
    )
    assert lat_rows == [("alpha", 30), ("alpha", 20), ("beta", 5)]

    explicit_join_rows = await pg_db.all(
        pg.select(QueueWorker)
        .join(QueueJob, kind=pg.enums.JoinKind.INNER, on=(QueueWorker.queue == QueueJob.queue))
        .columns(QueueWorker.queue, pg.count())
        .group_by(QueueWorker.queue)
        .order_by(QueueWorker.queue.asc())
    )
    assert explicit_join_rows == [("alpha", 3), ("beta", 1)]

    w_cte = pg.cte(
        "active_w",
        pg.select(QueueWorker).columns(QueueWorker.queue).where(QueueWorker.active.is_true()),
    )
    cte_join_rows = await pg_db.all(
        pg.with_(
            w_cte,
            query=pg.select(w_cte)
            .join(QueueJob, on=(w_cte.col("queue", str) == QueueJob.queue))
            .columns(QueueJob.priority)
            .order_by(QueueJob.priority.desc())
            .limit(2),
        )
    )
    assert cte_join_rows == [(30,), (20,)]

    # (e) .pipe, pg.and_/pg.or_ with None, scalar/agg helpers, grouping sets/cube, and PG operators
    def filter_alpha(q: pg.Select[QueueJob]) -> pg.Select[QueueJob]:
        return q.where(pg.and_(QueueJob.queue == "alpha", None))

    piped = await pg_db.all(
        pg.select(QueueJob)
        .pipe(filter_alpha)
        .where(pg.or_(None, None))
        .columns(
            pg.string_agg(QueueJob.status, ",", order_by=[QueueJob.priority.asc()]),
            pg.percentile_cont(0.5, order_by=QueueJob.priority),
            pg.coalesce(pg.nullif(pg.lit("x"), "x"), "fallback"),
            pg.greatest(pg.lit(1), pg.lit(5)),
            pg.least(pg.lit(1), pg.lit(5)),
            pg.bool_and(QueueJob.priority > 0),
            pg.bool_or(QueueJob.priority > 25),
        )
    )
    assert piped == [("ok,warn,ok", 20.0, "fallback", 5, 1, True, True)]

    cube_rows = await pg_db.all(
        pg.select(QueueJob)
        .columns(QueueJob.queue, pg.count())
        .group_by(pg.cube(QueueJob.queue))
        .order_by(QueueJob.queue.asc(nulls_last=True))
    )
    assert cube_rows == [("alpha", 3), ("beta", 1), (None, 4)]

    gs_rows = await pg_db.all(
        pg.select(QueueJob)
        .columns(QueueJob.queue, pg.count())
        .group_by(pg.grouping_sets([QueueJob.queue], ()))
        .order_by(QueueJob.queue.asc(nulls_last=True))
    )
    assert gs_rows == [("alpha", 3), ("beta", 1), (None, 4)]

    op_rows = await pg_db.all(
        pg.select(QueueJob)
        .columns(
            QueueJob.priority, QueueJob.meta.json_delete("b"), QueueJob.meta.json_delete_path(["a"])
        )
        .where(
            pg.and_(
                QueueJob.status.not_ilike("%ERR%"),
                QueueJob.status.regex("^o"),
                QueueJob.status.iregex("^OK$"),
                QueueJob.status.not_regex("^w"),
                QueueJob.status.not_iregex("^WARN"),
                QueueJob.meta.json_path_text("env") == "prod",
                QueueJob.meta.json_has_any_key(["b", "z"]),
                QueueJob.meta.json_has_all_keys(["a", "b"]),
                QueueJob.meta.contained_by({"env": "prod", "a": 1, "b": 2, "extra": True}),
            )
        )
    )
    assert len(op_rows) == 1
    assert op_rows[0][0] == 10
    assert op_rows[0][1] == {"env": "prod", "a": 1}
    assert op_rows[0][2] == {"env": "prod", "b": 2}
