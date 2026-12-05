import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate

pytestmark = pytest.mark.unit


def test_exclusion_constraint_is_unmanaged_warning_not_blocker() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "booking": pgm.TableSnapshot(
                name="booking",
                columns=(
                    pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
                ),
            )
        },
    )
    extras = pgm.CatalogExtras(
        exclusion_constraints=(
            pgm_assimilate.ExclusionConstraintInfo(
                table="booking",
                name="booking_no_overlap",
                definition="EXCLUDE USING gist (room_id WITH =, during WITH &&)",
            ),
        )
    )
    report = pgm.analyze_onboarding(snap, extras)
    assert report.migratable is True
    assert report.blockers == ()
    excl_findings = [f for f in report.findings if f.code == "EXCLUSION_CONSTRAINT"]
    assert len(excl_findings) == 1
    assert excl_findings[0].severity == pgm.AuditSeverity.UNMANAGED


def test_alembic_version_prefix_recognized_as_legacy_ledger() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "alembic_version": pgm.TableSnapshot(
                name="alembic_version",
                columns=(pgm.ColumnSnapshot(name="version_num", pg_type="character varying(32)"),),
            ),
            "alembic_version_fab": pgm.TableSnapshot(
                name="alembic_version_fab",
                columns=(pgm.ColumnSnapshot(name="version_num", pg_type="character varying(32)"),),
            ),
            "alembic_logs": pgm.TableSnapshot(
                name="alembic_logs",
                columns=(
                    pgm.ColumnSnapshot(name="alembic_logs_id", pg_type="bigint", primary_key=True),
                ),
            ),
            "item": pgm.TableSnapshot(
                name="item",
                columns=(pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),),
            ),
        },
    )
    report = pgm.analyze_onboarding(snap, pgm.CatalogExtras())
    assert "alembic_version" in report.ignored_tables
    assert "alembic_version_fab" in report.ignored_tables
    assert "alembic_logs" not in report.ignored_tables
    legacy_findings = [f for f in report.findings if f.code == "LEGACY_MIGRATION_TABLE"]
    assert sorted(f.object_name for f in legacy_findings) == [
        "alembic_version",
        "alembic_version_fab",
    ]

    amap = pgm.suggest_adoption_map(snap)
    assert "alembic_version" in amap.ignore_tables
    assert "alembic_version_fab" in amap.ignore_tables
    assert "alembic_logs" not in amap.ignore_tables


def test_assimilate_suggest_and_scaffold_all_table_shapes() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "alembic_version": pgm.TableSnapshot(
                name="alembic_version",
                columns=(pgm.ColumnSnapshot(name="version_num", pg_type="text", primary_key=True),),
            ),
            "status_type": pgm.TableSnapshot(
                name="status_type",
                columns=(
                    pgm.ColumnSnapshot(name="status_type_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            ),
            "media_kind": pgm.TableSnapshot(
                name="media_kind",
                columns=(
                    pgm.ColumnSnapshot(name="media_kind_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="name", pg_type="character varying"),
                ),
            ),
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="character(4)"),
                ),
            ),
            "temporal_item": pgm.TableSnapshot(
                name="temporal_item",
                columns=(
                    pgm.ColumnSnapshot(name="temporal_item_id", pg_type="bigint"),
                    pgm.ColumnSnapshot(name="span", pg_type="daterange"),
                ),
                temporal_constraints=(
                    pgm.TemporalSnapshot(
                        name="temporal_item_pkey",
                        columns=("temporal_item_id",),
                        range_column="span",
                        is_primary_key=True,
                    ),
                ),
            ),
            "part_tbl": pgm.TableSnapshot(
                name="part_tbl",
                columns=(
                    pgm.ColumnSnapshot(name="aid", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint"),
                    pgm.ColumnSnapshot(name="self_ref", pg_type="integer"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="part_tbl_parent_fkey",
                        columns=("parent_id",),
                        ref_schema="public",
                        ref_table="parent",
                        ref_columns=("parent_id",),
                    ),
                    pgm.FkSnapshot(
                        name="part_tbl_aid_fkey",
                        columns=("aid",),
                        ref_schema="public",
                        ref_table="parent",
                        ref_columns=("parent_id",),
                    ),
                    pgm.FkSnapshot(
                        name="part_tbl_self_fkey",
                        columns=("self_ref",),
                        ref_schema="public",
                        ref_table="part_tbl",
                        ref_columns=("aid",),
                    ),
                ),
                partition_by=pgm.PartitionSnapshot(strategy="HASH", columns=("aid",)),
            ),
        },
    )
    am = pgm.suggest_adoption_map(snap, type_tables=frozenset({"status_type"}))
    assert "alembic_version" in am.ignore_tables
    assert am.tables["status_type"].as_type_table is True

    res = pgm.scaffold_models(
        snap,
        adoption=am,
        type_table_rows={"status_type": (("1", "open"),)},
    )
    assert "class MediaKind(pg.Table, schema='public'):" in res.code
    assert "pg.CustomType(pg_type='character(4)')" in res.code
    assert "class Parent(pg.Table, schema='public'):" in res.code
    assert "class TemporalItem(pg.Table, schema='public'):" in res.code
    assert "class PartTbl(pg.Table, schema='public'):" in res.code
    assert "pg.PartitionBy.hash(cls.aid_parent_id)" in res.code


def test_set_default_fk_duplicate_pk_ref_and_preserved_constraints() -> None:
    class MediaKind(pg.Table, schema="public"):
        media_kind_id: pg.Col[int] = pg.pk()
        label: pg.Col[str] = pg.col()

    class TrackItem(pg.Table, preserved_constraints=("fk_keep", "chk_keep"), schema="public"):
        track_item_id: pg.Col[int] = pg.pk()
        a_id: pg.Col[int] = pg.col()
        b_id: pg.Col[int] = pg.col()
        media_kind_id: pg.Col[int] = pg.fk(
            MediaKind.media_kind_id, on_delete=pg.enums.OnDelete.SET_DEFAULT, auto_index=False
        )

    class DupPkTemp(pg.Table, temp=True):
        a_id: pg.Col[int] = pg.col()
        b_id: pg.Col[int] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.PrimaryKey(cls.a_id, cls.a_id, cls.b_id),)

    assert DupPkTemp.__pg_pk_order__ == ("a_id", "b_id")

    snap = pgm.snapshot_from_tables(MediaKind, TrackItem, schema="public")
    t_snap = snap.tables["track_item"]
    assert t_snap.pk_columns() == ("track_item_id",)
    assert t_snap.foreign_keys[0].on_delete == "SET DEFAULT"
    assert t_snap.preserved_constraints == ("fk_keep", "chk_keep")

    cur_tbl = pgm.TableSnapshot(
        name="track_item",
        columns=t_snap.columns,
        primary_key_columns=("track_item_id",),
        foreign_keys=(
            *t_snap.foreign_keys,
            pgm.FkSnapshot(
                name="fk_keep",
                columns=("a_id",),
                ref_schema="public",
                ref_table="media_kind",
                ref_columns=("media_kind_id",),
            ),
        ),
        checks=(pgm.CheckSnapshot(name="chk_keep", expr_sql="a_id > 0"),),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="public", tables={"track_item": cur_tbl}),
        pgm.SchemaSnapshot(schema="public", tables={"track_item": t_snap}),
    )
    assert ops == ()


def test_build_adoption_ops_rebinds_fks_referencing_demoted_composite_pk() -> None:
    live = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(
                    pgm.ColumnSnapshot(name="a_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="b_id", pg_type="integer", primary_key=True),
                ),
                primary_key_columns=("b_id", "a_id"),
                primary_key_name="parent_custom_pkey",
            ),
            "other": pgm.TableSnapshot(
                name="other",
                columns=(pgm.ColumnSnapshot(name="other_id", pg_type="bigint", primary_key=True),),
                primary_key_columns=("other_id",),
            ),
            "child": pgm.TableSnapshot(
                name="child",
                columns=(
                    pgm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="a_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="b_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="other_id", pg_type="bigint"),
                ),
                primary_key_columns=("child_id",),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="child_parent_fkey",
                        columns=("b_id", "a_id"),
                        ref_schema="public",
                        ref_table="parent",
                        ref_columns=("b_id", "a_id"),
                    ),
                    pgm.FkSnapshot(
                        name="child_other_fkey",
                        columns=("other_id",),
                        ref_schema="public",
                        ref_table="other",
                        ref_columns=("other_id",),
                    ),
                ),
            ),
        },
    )
    desired = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(
                    pgm.ColumnSnapshot(
                        name="parent_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="a_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="b_id", pg_type="integer"),
                ),
                primary_key_columns=("parent_id",),
                unique_constraints=(
                    pgm.UniqueSnapshot(name="parent_b_id_a_id_key", columns=("b_id", "a_id")),
                ),
            ),
            "other": live.tables["other"],
            "child": live.tables["child"],
        },
    )
    adoption = pgm.AdoptionMap(
        tables={
            "parent": pgm.TableMapping(
                target="parent", pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE
            )
        }
    )
    ops = pgm.build_adoption_ops(live, desired, adoption)
    drop_fk_i = next(
        i
        for i, o in enumerate(ops)
        if isinstance(o, pgm.DropConstraint) and o.name == "child_parent_fkey"
    )
    drop_pk_i = next(
        i
        for i, o in enumerate(ops)
        if isinstance(o, pgm.DropConstraint) and o.name == "parent_custom_pkey"
    )
    add_uq_i = next(
        i for i, o in enumerate(ops) if isinstance(o, pgm.AddUnique) and o.table == "parent"
    )
    add_fk_i = next(
        i for i, o in enumerate(ops) if isinstance(o, pgm.AddForeignKey) and o.table == "child"
    )
    assert drop_fk_i < drop_pk_i < add_fk_i
    add_uq_op = ops[add_uq_i]
    assert isinstance(add_uq_op, pgm.AddUnique)
    assert add_uq_op.transactional_only is True
    assert add_uq_i < add_fk_i

    # Also exercise build_adoption_ops when no PK is demoted (pure bind/keep path).
    noop_ops = pgm.build_adoption_ops(live, live, pgm.AdoptionMap())
    assert noop_ops == ()
