import pytest

import pgdorm as pg


def test_index_sort_orders_from_static_helpers_and_cols() -> None:
    class AuditEvent(pg.Table, schema="public"):
        audit_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        tenant_id: pg.Col[int] = pg.col()
        created_at: pg.Col[str] = pg.col()
        rank: pg.Col[int | None] = pg.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.tenant_id, pg.Index.desc(cls.created_at)),
                pg.Index(
                    pg.Index.asc(cls.tenant_id, nulls_first=True),
                    pg.Index.desc(cls.rank, nulls_last=True),
                ),
                pg.Index(pg.Index.desc(cls.created_at)),
                pg.Index(pg.Index.asc(cls.tenant_id)),
            )

    idxs = AuditEvent.__pg_resolved_indexes__
    assert all(idx.name.startswith("ix_") and len(idx.name) == 11 for idx in idxs)
    assert idxs[0].column_orders == ("", "DESC")
    assert idxs[1].column_orders == ("ASC NULLS FIRST", "DESC NULLS LAST")
    assert idxs[2].column_orders == ("DESC",)
    assert idxs[3].column_orders == ()


def test_index_accepts_col_order_spec_and_rejects_conflicting_nulls() -> None:
    class MetricView(pg.Table, schema="public"):
        metric_view_id: pg.Col[int] = pg.pk(default=pg.identity())
        recorded_at: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.recorded_at.desc(nulls_last=True)),)

    assert MetricView.__pg_resolved_indexes__[0].column_orders == ("DESC NULLS LAST",)

    with pytest.raises(pg.SchemaLintError, match="only accepts column references"):

        class BadExprIndex(pg.Table, schema="public"):
            bad_expr_index_id: pg.Col[int] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(pg.func("lower", cls.recorded_at).desc()),)

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class ForeignOrderSpecIndex(pg.Table, schema="public"):
            foreign_order_spec_index_id: pg.Col[int] = pg.pk(default=pg.identity())
            other_col: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(MetricView.recorded_at.desc()),)

    with pytest.raises(ValueError, match="nulls_first=True and nulls_last=True"):

        class BadMetric(pg.Table, schema="public"):
            bad_metric_id: pg.Col[int] = pg.pk(default=pg.identity())
            recorded_at: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(
                        pg.Index.desc(cls.recorded_at, nulls_first=True, nulls_last=True),
                    ),
                )
