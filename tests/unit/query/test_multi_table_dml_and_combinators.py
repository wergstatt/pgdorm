from dataclasses import dataclass

import pytest

import pgdorm as pg
from pgdorm.query import compile_statement, hydration_target


class Job(pg.Table, schema="public"):
    job_id: pg.Col[int] = pg.pk()
    queue: pg.Col[str] = pg.col()
    status: pg.Col[str] = pg.col()
    priority: pg.Col[int] = pg.col()
    payload: pg.Col[pg.Jsonb[dict[str, object]]] = pg.col()


class JobArchive(pg.Table, schema="public"):
    job_archive_id: pg.Col[int] = pg.pk()
    queue: pg.Col[str] = pg.col()
    status: pg.Col[str] = pg.col()


class Worker(pg.Table, schema="public"):
    worker_id: pg.Col[int] = pg.pk()
    queue: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class JobRow:
    job_id: int
    status: str


@pytest.mark.unit
def test_multi_table_update_and_delete() -> None:
    cand = pg.cte(
        "candidate",
        pg.select(Job)
        .columns(Job.job_id)
        .where(Job.status == "pending")
        .order_by(Job.priority.desc())
        .limit(1)
        .for_update(skip_locked=True),
    )
    claim = (
        pg.update(Job)
        .set(status="running", priority=Job.priority + 1)
        .from_(cand)
        .where(Job.job_id == cand.col("job_id", int))
        .returning(Job.job_id, Job.status)
    )
    sql = pg.compile(pg.with_(cand, query=claim)).sql
    assert "WITH candidate AS" in sql
    assert "UPDATE public.job" in sql
    assert "FROM candidate" in sql
    assert "RETURNING" in sql

    w_alias = Worker.alias("w")
    upd_tbl = pg.update(Job).set(status="assigned").from_(w_alias).where(Job.queue == w_alias.queue)
    assert "FROM public.worker AS w" in pg.compile(upd_tbl).sql

    del_q = (
        pg.delete(Job)
        .using(Worker)
        .where((Job.queue == Worker.queue) & Worker.active.is_false())
        .returning(Job.job_id)
    )
    del_sql = pg.compile(del_q).sql
    assert "DELETE FROM public.job" in del_sql
    assert "USING public.worker" in del_sql

    with pytest.raises(pg.QueryBuildError, match="at least one source"):
        pg.update(Job).from_()
    with pytest.raises(pg.QueryBuildError, match="at least one source"):
        pg.delete(Job).using()


@pytest.mark.unit
def test_writable_ctes_and_with_query_typing() -> None:
    deleted = pg.cte(
        "deleted",
        pg.delete(Job).where(Job.status == "done").returning(Job.queue, Job.status),
    )
    assert isinstance(deleted, pg.WriteCte)
    archive_ins = pg.insert(JobArchive).from_select(
        pg.select(deleted).columns(deleted.col("queue", str), deleted.col("status", str)),
        columns=[JobArchive.queue, JobArchive.status],
    )
    wq = pg.with_(deleted, query=archive_ins)
    assert isinstance(wq, pg.WriteWithQuery)
    assert not isinstance(wq, pg.ReadQuery)
    sql = pg.compile(wq).sql
    assert "WITH deleted AS (\n  DELETE FROM public.job" in sql
    assert "INSERT INTO public.job_archive" in sql

    read_from_write = pg.with_(
        deleted, query=pg.select(deleted).columns(deleted.col("queue", str))
    ).into(JobRow)
    assert hydration_target(read_from_write) is JobRow
    assert hydration_target(pg.with_(deleted, query=archive_ins)) is None

    set_cte = pg.cte(
        "combined",
        pg.union_all(
            pg.select(Job).columns(Job.queue),
            pg.select(Worker).columns(Worker.queue),
        ),
    )
    assert isinstance(set_cte, pg.Cte)
    assert (
        "UNION ALL"
        in pg.compile(
            pg.with_(set_cte, query=pg.select(set_cte).columns(set_cte.col("queue", str)))
        ).sql
    )

    with pytest.raises(pg.QueryBuildError, match="non-empty"):
        pg.cte("bad_del", pg.delete(Job).where(Job.job_id == 1))
    with pytest.raises(pg.QueryBuildError, match="does not support"):
        pg.cte("bad_merge", pg.merge(Job))


@pytest.mark.unit
def test_lateral_explicit_join_on_and_cte_rooted_join() -> None:
    top_jobs = pg.lateral(
        pg.select(Job)
        .columns(Job.job_id, Job.priority)
        .where(Job.queue == Worker.queue)
        .order_by(Job.priority.desc())
        .limit(2),
        alias="top_j",
    )
    q_lat = (
        pg.select(Worker)
        .join_lateral(top_jobs)
        .columns(Worker.worker_id, top_jobs.col("job_id", int), top_jobs.col("priority"))
    )
    lat_sql = pg.compile(q_lat).sql
    assert "LEFT JOIN LATERAL" in lat_sql
    assert "AS top_j" in lat_sql

    q_cross_lat = (
        pg.select(Worker)
        .join_lateral(top_jobs, kind=pg.enums.LateralJoinKind.CROSS)
        .columns(Worker.worker_id)
    )
    assert "CROSS JOIN LATERAL" in pg.compile(q_cross_lat).sql

    q_on = (
        pg.select(Worker)
        .join(Job, kind=pg.enums.JoinKind.RIGHT, on=(Worker.queue == Job.queue))
        .join(JobArchive, kind=pg.enums.JoinKind.CROSS)
        .columns(Worker.worker_id, Job.job_id)
    )
    on_sql = pg.compile(q_on).sql
    assert "RIGHT JOIN public.job ON" in on_sql
    assert "CROSS JOIN public.job_archive" in on_sql

    c = pg.cte("c", pg.select(Worker).columns(Worker.queue))
    q_cte_join = (
        pg.select(c)
        .join(Job, kind=pg.enums.JoinKind.FULL, on=(c.col("queue", str) == Job.queue))
        .columns(Job.job_id)
    )
    assert "FULL JOIN public.job ON" in pg.compile(q_cte_join).sql

    with pytest.raises(pg.QueryBuildError, match="non-empty alias"):
        pg.lateral(pg.select(Job), alias="  ")
    with pytest.raises(pg.QueryBuildError, match="CROSS JOIN LATERAL"):
        pg.select(Worker).join_lateral(
            top_jobs, kind=pg.enums.LateralJoinKind.CROSS, on=pg.lit(True)
        )
    with pytest.raises(pg.QueryBuildError, match="CROSS JOIN cannot"):
        pg.select(Worker).join(Job, kind=pg.enums.JoinKind.CROSS, on=(Worker.queue == Job.queue))
    with pytest.raises(pg.QueryBuildError, match="Cannot combine"):
        pg.select(Worker).join(Job, via=Job.job_id, on=(Worker.queue == Job.queue))
    with pytest.raises(TypeError, match="CTE-rooted"):
        pg.select(c).join(Job)
    with pytest.raises(TypeError, match="table-less"):
        pg.select_expr(pg.lit(1)).join(Job, on=pg.lit(True))
    bad_lat = pg.lateral("not-a-select", alias="x")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"pg\.lateral\(\) expects a Select"):
        compile_statement(pg.select(Worker).join_lateral(bad_lat))


@pytest.mark.unit
def test_pipe_combinators_funcs_grouping_and_operators() -> None:
    def only_active(q: pg.Select[Worker]) -> pg.Select[Worker]:
        return q.where(Worker.active.is_true())

    piped = pg.select(Worker).pipe(only_active).where(None).where(pg.and_(None, None))
    assert "IS TRUE" in pg.compile(piped).sql
    assert pg.and_() is None
    assert pg.or_() is None
    assert pg.and_(Worker.active.is_true(), None) is not None
    assert pg.or_(None, Worker.active.is_true(), Worker.worker_id > 1) is not None

    upd_none = pg.update(Worker).set(active=False).where(None).where(Worker.worker_id == 1)
    assert "WHERE" in pg.compile(upd_none).sql
    del_none = pg.delete(Worker).where(None).where(Worker.worker_id == 1)
    assert "WHERE" in pg.compile(del_none).sql

    q_funcs = (
        pg.select(Job)
        .columns(
            pg.coalesce(Job.status, "unknown"),
            pg.coalesce(Job.status.cast("text", returns=str), "fallback"),
            pg.nullif(Job.status, "empty"),
            pg.greatest(Job.priority, 0),
            pg.greatest(0, Job.priority),
            pg.least(Job.priority, 100),
            pg.array_agg(
                Job.job_id, distinct=True, order_by=[Job.priority.desc()], filter=Job.priority > 0
            ),
            pg.string_agg(Job.status, ",", order_by=[Job.job_id.asc()]),
            pg.jsonb_agg(Job.payload, order_by=[Job.job_id.asc()]),
            pg.bool_and(Job.priority > 0),
            pg.bool_or(Job.priority > 10),
            pg.percentile_cont(0.5, order_by=Job.priority),
            pg.percentile_disc(0.9, order_by=[Job.priority.desc()]),
            pg.func("string_agg", Job.status, "|", order_by=[Job.job_id.asc()]),
            pg.func("percentile_cont", 0.5).within_group(Job.priority),
        )
        .group_by(pg.cube(Job.queue, Job.status), pg.grouping_sets([Job.queue], ()))
    )
    fsql = pg.compile(q_funcs).sql
    for kw in (
        "coalesce(",
        "nullif(",
        "greatest(",
        "least(",
        "array_agg(",
        "string_agg(",
        "jsonb_agg(",
        "bool_and(",
        "bool_or(",
        "percentile_cont(",
        "percentile_disc(",
        "WITHIN GROUP",
        "CUBE",
        "GROUPING SETS",
    ):
        assert kw in fsql

    tup = pg.tuple_(Job.priority, Job.priority + 1)
    assert tup > (1, 2)

    ops_q = pg.select(Job).where(
        pg.and_(
            Job.status.not_ilike("%err%"),
            Job.status.regex("^run"),
            Job.status.iregex("^RUN"),
            Job.status.not_regex("^bad"),
            Job.status.not_iregex("^BAD"),
            Job.payload.json_path_text("meta", "env") == "prod",
            Job.payload.json_has_any_key(["a", "b"]),
            Job.payload.json_has_all_keys(["a", "b"]),
            Job.payload.json_delete("tmp") == Job.payload.json_delete(0),
            Job.payload.json_delete_path(["a", "b"]).is_not_null(),
            Job.payload.contained_by({"a": 1}),
        )
    )
    osql = pg.compile(ops_q).sql
    for op in ("NOT ILIKE", " ~ ", " ~* ", " !~ ", " !~* ", "#>>", "?|", "?&", " - ", "#-", "<@"):
        assert op in osql

    with pytest.raises(pg.QueryBuildError, match="at least two"):
        pg.coalesce(Job.status)
    with pytest.raises(pg.QueryBuildError, match="at least two"):
        pg.greatest(Job.priority)
    with pytest.raises(pg.QueryBuildError, match="at least two"):
        pg.least(Job.priority)
    with pytest.raises(pg.QueryBuildError, match="at least one grouping set"):
        pg.grouping_sets()
    with pytest.raises(TypeError, match="within_group"):
        pg.lit(1).within_group(Job.priority)
    with pytest.raises(ValueError, match="within_group"):
        pg.func("percentile_cont", 0.5).within_group()
