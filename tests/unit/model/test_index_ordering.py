import pytest

import pgdorm as pg


def test_index_sort_orders_from_static_helpers_field_specs_and_cols() -> None:
    class AuditEvent(pg.Table):
        audit_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        tenant_id: pg.Col[int] = pg.col()
        created_at: pg.Col[str] = pg.col()
        rank: pg.Col[int | None] = pg.col(default=None)

        __constraints__ = (
            pg.Index("tenant_id", pg.Index.desc("created_at"), name="idx_event_tenant_created"),
            pg.Index(
                pg.Index.asc("tenant_id", nulls_first=True),
                pg.Index.desc("rank", nulls_last=True),
                name="idx_event_nulls",
            ),
            pg.Index(pg.Index.desc("created_at"), name="idx_event_field_desc"),
            pg.Index(pg.Index.asc("tenant_id"), name="idx_event_default_asc"),
        )

    by_name = {idx.name: idx for idx in AuditEvent.__pg_resolved_indexes__}
    assert by_name["idx_event_tenant_created"].column_orders == ("", "DESC")
    assert by_name["idx_event_nulls"].column_orders == ("ASC NULLS FIRST", "DESC NULLS LAST")
    assert by_name["idx_event_field_desc"].column_orders == ("DESC",)
    assert by_name["idx_event_default_asc"].column_orders == ()


def test_index_accepts_col_order_spec_and_rejects_conflicting_nulls() -> None:
    class BaseMetric(pg.Table):
        base_metric_id: pg.Col[int] = pg.pk(default=pg.identity())
        recorded_at: pg.Col[str] = pg.col()

    class MetricView(pg.Table):
        metric_view_id: pg.Col[int] = pg.pk(default=pg.identity())
        recorded_at: pg.Col[str] = pg.col()

        __constraints__ = (
            pg.Index(BaseMetric.recorded_at.desc(nulls_last=True), name="idx_metric_recorded"),
        )

    assert MetricView.__pg_resolved_indexes__[0].column_orders == ("DESC NULLS LAST",)

    with pytest.raises(pg.SchemaLintError, match="only accepts column references"):

        class BadExprIndex(pg.Table):
            bad_expr_index_id: pg.Col[int] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[str] = pg.col()

            __constraints__ = (
                pg.Index(pg.func("lower", BaseMetric.recorded_at).desc(), name="idx_bad_expr"),
            )

    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):

        class BadMetric(pg.Table):
            bad_metric_id: pg.Col[int] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[str] = pg.col()

            __constraints__ = (
                pg.Index(
                    pg.Index.desc("recorded_at", nulls_first=True, nulls_last=True),
                    name="idx_bad_metric",
                ),
            )
