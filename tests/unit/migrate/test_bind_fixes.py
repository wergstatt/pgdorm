import pytest

import pgdorm as pg
from pgdorm.migrate import (
    AuditSeverity,
    CatalogExtras,
    CheckSnapshot,
    ColumnSnapshot,
    ExclusionConstraintInfo,
    SchemaSnapshot,
    TableSnapshot,
    analyze_onboarding,
    diff_snapshots,
    snapshot_from_tables,
    suggest_adoption_map,
)

pytestmark = pytest.mark.unit


def test_unquote_simple_idents_preserves_sql_types_and_keywords() -> None:
    expr = (
        "setweight(to_tsvector('english'::regconfig, COALESCE(\"title\", ''::text)), 'A'::\"char\")"
    )
    expected = (
        "setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::\"char\")"
    )

    class SearchDoc(pg.Table):
        search_doc_id: pg.Col[int] = pg.pk()
        title: pg.Col[str]
        search_vec: pg.Col[str] = pg.generated(expr, mode="stored")
        __constraints__ = (
            pg.Check(
                name="ck_search_doc_reserved",
                expr_sql='"user" = current_user AND "order" > 0',
            ),
        )

    snap = snapshot_from_tables(SearchDoc, schema="public")
    tbl = snap.tables["search_doc"]
    vec_col = next(c for c in tbl.columns if c.name == "search_vec")
    assert vec_col.generated_expr == expected
    assert tbl.checks[0].expr_sql == '"user" = current_user AND "order" > 0'


def test_exclusion_constraint_is_unmanaged_warning_not_blocker() -> None:
    snap = SchemaSnapshot(
        schema="public",
        tables={
            "booking": TableSnapshot(
                name="booking",
                columns=(ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),),
            )
        },
    )
    extras = CatalogExtras(
        exclusion_constraints=(
            ExclusionConstraintInfo(
                table="booking",
                name="booking_no_overlap",
                definition="EXCLUDE USING gist (room_id WITH =, during WITH &&)",
            ),
        )
    )
    report = analyze_onboarding(snap, extras)
    assert report.migratable is True
    assert report.blockers == ()
    excl_findings = [f for f in report.findings if f.code == "EXCLUSION_CONSTRAINT"]
    assert len(excl_findings) == 1
    assert excl_findings[0].severity == AuditSeverity.UNMANAGED


def test_alembic_version_prefix_recognized_as_legacy_ledger() -> None:
    snap = SchemaSnapshot(
        schema="public",
        tables={
            "alembic_version": TableSnapshot(
                name="alembic_version",
                columns=(ColumnSnapshot(name="version_num", pg_type="character varying(32)"),),
            ),
            "alembic_version_fab": TableSnapshot(
                name="alembic_version_fab",
                columns=(ColumnSnapshot(name="version_num", pg_type="character varying(32)"),),
            ),
            "alembic_logs": TableSnapshot(
                name="alembic_logs",
                columns=(
                    ColumnSnapshot(name="alembic_logs_id", pg_type="bigint", primary_key=True),
                ),
            ),
            "item": TableSnapshot(
                name="item",
                columns=(ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),),
            ),
        },
    )
    report = analyze_onboarding(snap, CatalogExtras())
    assert "alembic_version" in report.ignored_tables
    assert "alembic_version_fab" in report.ignored_tables
    assert "alembic_logs" not in report.ignored_tables
    legacy_findings = [f for f in report.findings if f.code == "LEGACY_MIGRATION_TABLE"]
    assert sorted(f.object_name for f in legacy_findings) == [
        "alembic_version",
        "alembic_version_fab",
    ]

    amap = suggest_adoption_map(snap, mode="bind")
    assert "alembic_version" in amap.ignore_tables
    assert "alembic_version_fab" in amap.ignore_tables
    assert "alembic_logs" not in amap.ignore_tables


def test_diff_check_matches_raw_desired_when_reparse_diverges() -> None:
    raw_expr = (
        "(lifecycle_stage)::text = ANY "
        "((ARRAY['active'::character varying, 'deleted'::character varying])::text[])"
    )
    reparsed_expr = (
        "(lifecycle_stage)::text = ANY "
        "(ARRAY[('active'::character varying)::text, ('deleted'::character varying)::text])"
    )
    col = ColumnSnapshot(name="experiment_id", pg_type="integer", primary_key=True)
    chk_name = "experiments_lifecycle_stage_check"
    cur = SchemaSnapshot(
        schema="public",
        tables={
            "experiments": TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(CheckSnapshot(name=chk_name, expr_sql=raw_expr),),
            )
        },
    )
    des = SchemaSnapshot(
        schema="public",
        tables={
            "experiments": TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(CheckSnapshot(name=chk_name, expr_sql=raw_expr),),
            )
        },
    )
    canon_des = SchemaSnapshot(
        schema="public",
        tables={
            "experiments": TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(CheckSnapshot(name=chk_name, expr_sql=reparsed_expr),),
            )
        },
    )
    assert diff_snapshots(cur, des, canonical_desired=canon_des) == ()
