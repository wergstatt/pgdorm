import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate


async def _noop_py(_tx: pg.Transaction) -> None:
    return None


def test_assimilate_names_and_singularization() -> None:
    assert pgm_assimilate.singularize_ident("categories") == "category"
    assert pgm_assimilate.singularize_ident("boxes") == "box"
    assert pgm_assimilate.singularize_ident("order_statuses") == "order_status"
    assert pgm_assimilate.singularize_ident("users") == "user"
    assert pgm_assimilate.singularize_ident("status") == "status"

    assert pgm_assimilate.assimilate_table_name("OrderItems") == "order_item"
    assert (
        pgm_assimilate.assimilate_table_name("order_statuses", as_type_table=True)
        == "order_status_type"
    )
    assert pgm_assimilate.assimilate_table_name("class", as_type_table=True) == "class_val_type"
    assert pgm_assimilate.assimilate_table_name("type") == "kind_record"
    assert pgm_assimilate.assimilate_table_name("content_type") == "content_kind"
    assert pgm_assimilate.assimilate_table_name("class") == "class_record"
    assert pgm_assimilate.assimilate_table_name("123-orders") == "t_123_order"
    assert pgm_assimilate.assimilate_table_name("!!!") == "item"

    assert pgm_assimilate.assimilate_column_name("from") == "from_val"
    assert pgm_assimilate.assimilate_column_name("FirstName") == "first_name"


def test_suggest_validate_and_build_adoption_ops_with_pk_surrogate_and_cycles() -> None:
    users = pgm.TableSnapshot(
        name="users",
        columns=(
            pgm.ColumnSnapshot(
                name="id", pg_type="bigint", primary_key=True, default_sql="nextval('u_seq')"
            ),
            pgm.ColumnSnapshot(name="email", pg_type="text"),
            pgm.ColumnSnapshot(name="status_id", pg_type="integer"),
            pgm.ColumnSnapshot(name="order_status_id", pg_type="integer"),
            pgm.ColumnSnapshot(name="from", pg_type="integer"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="users_status_fk",
                columns=("status_id",),
                ref_schema="app",
                ref_table="order_statuses",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="users_os_fk",
                columns=("order_status_id",),
                ref_schema="app",
                ref_table="order_statuses",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="users_from_fk",
                columns=("from",),
                ref_schema="app",
                ref_table="order_statuses",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="users_ext_fk",
                columns=("status_id",),
                ref_schema="ext",
                ref_table="other",
                ref_columns=("id",),
            ),
        ),
        checks=(pgm.CheckSnapshot(name="chk_u_id", expr_sql="id > 0"),),
    )
    order_statuses = pgm.TableSnapshot(
        name="order_statuses",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="slug", pg_type="character varying(32)"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="os_slug_key", columns=("slug",)),),
    )
    user_roles = pgm.TableSnapshot(
        name="user_roles",
        columns=(
            pgm.ColumnSnapshot(name="user_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="role_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="country_code", pg_type="text", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="ur_user_fk",
                columns=("user_id",),
                ref_schema="app",
                ref_table="users",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="ur_country_fk",
                columns=("country_code",),
                ref_schema="app",
                ref_table="countries",
                ref_columns=("iso_code",),
            ),
        ),
    )
    countries = pgm.TableSnapshot(
        name="countries",
        columns=(pgm.ColumnSnapshot(name="iso_code", pg_type="text", primary_key=True),),
    )
    part_good = pgm.TableSnapshot(
        name="scan",
        columns=(
            pgm.ColumnSnapshot(name="scan_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="day", pg_type="date", primary_key=True),
        ),
        partition_by=pgm.PartitionSnapshot(strategy="RANGE", columns=("day",)),
    )
    part_bad = pgm.TableSnapshot(
        name="logs",
        columns=(pgm.ColumnSnapshot(name="day", pg_type="date", primary_key=True),),
        partition_by=pgm.PartitionSnapshot(strategy="RANGE", columns=("day",)),
    )
    temp_pk = pgm.TableSnapshot(
        name="stay",
        columns=(
            pgm.ColumnSnapshot(name="stay_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="span", pg_type="daterange", primary_key=True),
        ),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="stay_pkey", columns=("stay_id",), range_column="span", is_primary_key=True
            ),
        ),
    )
    # Duplicate target name collision (`item` and `items` both singularize to `item`).
    item_a = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="owner_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="item_owner_fk",
                columns=("owner_id",),
                ref_schema="app",
                ref_table="users",
                ref_columns=("id",),
            ),
        ),
    )
    item_b = pgm.TableSnapshot(
        name="items",
        columns=(pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
    )
    tt_a = pgm.TableSnapshot(
        name="kind",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
    )
    tt_b = pgm.TableSnapshot(
        name="kinds",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
    )
    alembic = pgm.TableSnapshot(
        name="alembic_version",
        columns=(pgm.ColumnSnapshot(name="version_num", pg_type="text", primary_key=True),),
    )
    live = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "users": users,
            "order_statuses": order_statuses,
            "user_roles": user_roles,
            "countries": countries,
            "scan": part_good,
            "logs": part_bad,
            "stay": temp_pk,
            "item": item_a,
            "items": item_b,
            "kind": tt_a,
            "kinds": tt_b,
            "alembic_version": alembic,
        },
    )
    rep = pgm.analyze_onboarding(live)
    suggested = pgm.suggest_adoption_map(
        live,
        candidates=rep.type_table_candidates,
        type_tables=frozenset({"order_statuses", "kind", "kinds"}),
    )
    assert "alembic_version" in suggested.ignore_tables
    assert suggested.target_for("users") == "user_record"
    assert suggested.target_for("stay") == "stay"
    assert suggested.tables["users"].columns["id"] == "user_record_id"
    assert suggested.tables["users"].columns["order_status_id"] == "order_status_type_id"
    assert suggested.tables["order_statuses"].target == "order_status_type"
    assert suggested.tables["order_statuses"].columns["slug"] == "code"
    assert suggested.tables["user_roles"].pk_strategy == "add_surrogate"
    assert suggested.tables["countries"].pk_strategy == "add_surrogate"
    assert suggested.tables["logs"].pk_strategy == "add_surrogate"
    assert suggested.tables["items"].target == "item_v2"
    assert suggested.tables["kinds"].target == "kind_v2_type"

    # Build adoption ops for a clean 2-table + surrogate-PK + cyclic-rename scenario!
    mini_live = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "a": pgm.TableSnapshot(
                name="a",
                columns=(pgm.ColumnSnapshot(name="x", pg_type="bigint", primary_key=True),),
            ),
            "b": pgm.TableSnapshot(
                name="b",
                columns=(pgm.ColumnSnapshot(name="y", pg_type="bigint", primary_key=True),),
            ),
            "user_roles": user_roles,
            "heap_log": pgm.TableSnapshot(
                name="heap_log", columns=(pgm.ColumnSnapshot(name="msg", pg_type="text"),)
            ),
            "already_ok": pgm.TableSnapshot(
                name="already_ok",
                columns=(
                    pgm.ColumnSnapshot(name="already_ok_id", pg_type="bigint", primary_key=True),
                ),
            ),
            "alembic_version": alembic,
        },
    )
    mini_des = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "b": pgm.TableSnapshot(
                name="b",
                columns=(pgm.ColumnSnapshot(name="b_id", pg_type="bigint", primary_key=True),),
            ),
            "a": pgm.TableSnapshot(
                name="a",
                columns=(pgm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True),),
            ),
            "user_role": pgm.TableSnapshot(
                name="user_role",
                columns=(
                    pgm.ColumnSnapshot(
                        name="user_role_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="user_id", pg_type="bigint"),
                    pgm.ColumnSnapshot(name="role_id", pg_type="bigint"),
                ),
                unique_constraints=(
                    pgm.UniqueSnapshot(name="user_role_u_r_key", columns=("user_id", "role_id")),
                ),
            ),
            "heap_log": pgm.TableSnapshot(
                name="heap_log",
                columns=(
                    pgm.ColumnSnapshot(
                        name="heap_log_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="msg", pg_type="text"),
                ),
            ),
            "already_ok": pgm.TableSnapshot(
                name="already_ok",
                columns=(
                    pgm.ColumnSnapshot(name="already_ok_id", pg_type="bigint", primary_key=True),
                ),
            ),
        },
    )
    mini_map = pgm.AdoptionMap(
        tables={
            "a": pgm.TableMapping(target="b", columns={"x": "b_id"}),
            "b": pgm.TableMapping(target="a", columns={"y": "a_id"}),
            "user_roles": pgm.TableMapping(
                target="user_role", pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE
            ),
            "heap_log": pgm.TableMapping(
                target="heap_log", pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE
            ),
            "already_ok": pgm.TableMapping(
                target="already_ok", pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE
            ),
        },
        ignore_tables=frozenset({"alembic_version"}),
    )
    ops = pgm.build_adoption_ops(mini_live, mini_des, mini_map)
    # Cycle a <-> b uses temporary swap rename (3) + user_roles -> user_role (1) = 4 RenameTables!
    ren_tables = [op for op in ops if isinstance(op, pgm.RenameTable)]
    assert len(ren_tables) == 4
    assert any(isinstance(op, pgm.AddPrimaryKey) and op.table == "user_role" for op in ops)
    assert not any(isinstance(op, pgm.DropTable) for op in ops)


def test_validate_adoption_map_error_cases() -> None:
    t1 = pgm.TableSnapshot(
        name="t1", columns=(pgm.ColumnSnapshot(name="c1", pg_type="bigint", primary_key=True),)
    )
    t2 = pgm.TableSnapshot(
        name="t2", columns=(pgm.ColumnSnapshot(name="c2", pg_type="bigint", primary_key=True),)
    )
    live = pgm.SchemaSnapshot(schema="app", tables={"t1": t1, "t2": t2})
    des = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "n1": pgm.TableSnapshot(
                name="n1",
                columns=(pgm.ColumnSnapshot(name="n1_id", pg_type="bigint", primary_key=True),),
            ),
            "t2": t2,
        },
    )

    bad_maps = [
        # Overlap between tables & ignore_tables
        pgm.AdoptionMap(
            tables={"t1": pgm.TableMapping(target="n1")}, ignore_tables=frozenset({"t1"})
        ),
        # Missing source table
        pgm.AdoptionMap(tables={"ghost": pgm.TableMapping(target="n1")}),
        # Missing drop_table
        pgm.AdoptionMap(drop_tables=frozenset({"ghost"})),
        # Target collision
        pgm.AdoptionMap(
            tables={"t1": pgm.TableMapping(target="n1"), "t2": pgm.TableMapping(target="n1")}
        ),
        # Target not in desired
        pgm.AdoptionMap(tables={"t1": pgm.TableMapping(target="missing_des")}),
        # Missing source column
        pgm.AdoptionMap(tables={"t1": pgm.TableMapping(target="n1", columns={"no_col": "n1_id"})}),
        # Missing desired column
        pgm.AdoptionMap(tables={"t1": pgm.TableMapping(target="n1", columns={"c1": "no_des"})}),
        # Column collision
        pgm.AdoptionMap(
            tables={"t1": pgm.TableMapping(target="n1", columns={"c1": "n1_id", "c2": "n1_id"})}
        ),
        # Unmapped live table collides with mapped target
        pgm.AdoptionMap(tables={"t1": pgm.TableMapping(target="t2")}),
        # Implicit drop blocked when t1 not mapped/ignored/dropped
        pgm.AdoptionMap(),
    ]
    # Add c2 to t1 for the column-collision case
    live_two_col = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "t1": pgm.TableSnapshot(
                name="t1",
                columns=(
                    pgm.ColumnSnapshot(name="c1", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="c2", pg_type="text"),
                ),
            ),
            "t2": t2,
        },
    )
    for idx, bm in enumerate(bad_maps):
        src_live = live_two_col if idx == 7 else live
        with pytest.raises(pgm.AdoptionTargetError):
            pgm.validate_adoption_map(src_live, des, bm)

    # Explicit drop_tables or allow_unmapped_drops=True succeeds cleanly.
    pgm.validate_adoption_map(live, des, pgm.AdoptionMap(drop_tables=frozenset({"t1"})))
    pgm.validate_adoption_map(live, des, pgm.AdoptionMap(), allow_unmapped_drops=True)


def test_detect_rename_impacts_and_external_phased_sql() -> None:
    users = pgm.TableSnapshot(
        name="users",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="age", pg_type="integer"),
        ),
        checks=(
            pgm.CheckSnapshot(name="chk_u", expr_sql="id > 0"),
            pgm.CheckSnapshot(name="chk_age", expr_sql="age >= 0"),
        ),
    )
    child = pgm.TableSnapshot(
        name="child",
        columns=(
            pgm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
            pgm.ColumnSnapshot(name="user_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="child_country_fk",
                columns=("code",),
                ref_schema="app",
                ref_table="countries",
                ref_columns=("iso",),
            ),
            pgm.FkSnapshot(
                name="child_user_fk",
                columns=("user_id",),
                ref_schema="app",
                ref_table="users",
                ref_columns=("id",),
            ),
        ),
    )
    countries = pgm.TableSnapshot(
        name="countries",
        columns=(pgm.ColumnSnapshot(name="iso", pg_type="text", primary_key=True),),
    )
    live = pgm.SchemaSnapshot(
        schema="app", tables={"users": users, "child": child, "countries": countries}
    )
    adoption = pgm.AdoptionMap(
        tables={
            "users": pgm.TableMapping(target="app_user", columns={"id": "app_user_id"}),
            "countries": pgm.TableMapping(
                target="country", pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE
            ),
            "missing_ok": pgm.TableMapping(target="m", columns={"a": "b"}),
        }
    )
    extras = pgm.CatalogExtras(
        views=(
            pgm_assimilate.ViewInfo(
                name="v_users",
                materialized=False,
                depends_on_tables=("users",),
                definition="SELECT id FROM users",
            ),
            pgm_assimilate.ViewInfo(
                name="v_other", materialized=False, depends_on_tables=("child",)
            ),
        ),
        triggers=(
            pgm_assimilate.TriggerInfo(
                name="trg_u",
                table="users",
                function_name="fn_u",
                definition="CREATE TRIGGER trg_u ...",
            ),
            pgm_assimilate.TriggerInfo(name="trg_other", table="child", function_name="fn_other"),
        ),
        routines=(
            pgm_assimilate.RoutineInfo(
                name="fn_u",
                kind=pgm.enums.RoutineKind.FUNCTION,
                source="BEGIN SELECT id FROM users; END;",
                definition="CREATE FUNCTION fn_u() ...",
            ),
            pgm_assimilate.RoutineInfo(
                name="fn_clean", kind=pgm.enums.RoutineKind.FUNCTION, source="SELECT 1;"
            ),
        ),
    )
    impacts = pgm.detect_rename_impacts(adoption, live, extras)
    kinds = {w.object_kind for w in impacts}
    assert {"trigger", "view", "function", "check", "foreign_key"} <= kinds
    # Empty adoption produces zero impact warnings.
    assert pgm.detect_rename_impacts(pgm.AdoptionMap(), live, extras) == ()

    # Test phased SQL splitting + rendering (transactional, SyncTypeTable, online, RunPython).
    plan = pgm.compile_plan(
        (
            pgm.RenameTable(old_name="users", new_name="app_user"),
            pgm.SyncTypeTable(
                table="status_type",
                pk_column="status_type_id",
                pk_pg_type="integer",
                seeds=(("1", "open"),),
            ),
            pgm.CreateIndex(
                table="app_user",
                index=pgm.IndexSnapshot(name="idx_u_id", columns=("app_user_id",)),
            ),
            pgm.RunPython(name="backfill", fn=_noop_py),
        ),
        schema="app",
        version="20261203_aaaaaa",
        title="adopt",
        online=True,
    )
    phases = pgm.split_plan_phases(plan)
    assert len(phases.transactional_sql) == 1
    assert len(phases.post_commit_sql) == 2

    ap = pgm.AdoptionPlan(
        plan=plan,
        adoption=adoption,
        impact_warnings=impacts,
        ignored_tables=frozenset({"alembic_version"}),
        preserved_unmanaged_count=3,
    )
    assert ap.to_dict()["preserved_unmanaged_count"] == 3
    sql_script = pgm.render_phased_sql(ap)
    assert "PHASE 1 (PRE-DDL)" in sql_script
    assert "PHASE 2 (TRANSACTIONAL DDL)" in sql_script
    assert "PHASE 3 (POST-DDL)" in sql_script
    assert "PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT)" in sql_script
    assert "BEGIN;" in sql_script
    assert "COMMIT;" in sql_script
    assert "CREATE INDEX CONCURRENTLY" in sql_script
    assert "Parameterized query executed automatically" in sql_script

    # Plan with transactional step and zero impact warnings omits Phase 1 & Phase 3.
    clean_sql = pgm.render_phased_sql(pgm.AdoptionPlan(plan=plan, adoption=pgm.AdoptionMap()))
    assert "PHASE 1" not in clean_sql
    assert "PHASE 3" not in clean_sql

    # Empty plan renders clean empty-phase comments.
    empty_plan = pgm.compile_plan((), schema="app", version="20261203_aaaaab", title="empty")
    empty_sql = pgm.render_phased_sql(pgm.AdoptionPlan(plan=empty_plan, adoption=pgm.AdoptionMap()))
    assert "(No transactional DDL steps required)" in empty_sql
    assert "(No post-commit online steps required)" in empty_sql

    # Transactional SyncTypeTable renders inside Phase 2 (before COMMIT), not Phase 4.
    commit_pos = sql_script.index("COMMIT;")
    seed_pos = sql_script.index("Seed new TypeTable rows")
    assert seed_pos < commit_pos


def test_multischema_audit_scaffold_and_apply_ops() -> None:
    img = pgm.TableSnapshot(
        name="images",
        schema="public",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", nullable=False, primary_key=True),
            pgm.ColumnSnapshot(name="url", pg_type="text", nullable=False),
        ),
    )
    emb = pgm.TableSnapshot(
        name="image_embeddings",
        schema="embedding",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", nullable=False, primary_key=True),
            pgm.ColumnSnapshot(name="image_id", pg_type="bigint", nullable=False),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="image_embeddings_image_id_fkey",
                columns=("image_id",),
                ref_schema="public",
                ref_table="images",
                ref_columns=("id",),
                on_delete="CASCADE",
            ),
        ),
    )
    pub_shared = pgm.TableSnapshot(
        name="audit_entry",
        schema="public",
        columns=(
            pgm.ColumnSnapshot(
                name="audit_entry_id", pg_type="bigint", nullable=False, primary_key=True
            ),
        ),
    )
    emb_shared = pgm.TableSnapshot(
        name="audit_entry",
        schema="embedding",
        columns=(
            pgm.ColumnSnapshot(
                name="audit_entry_id", pg_type="bigint", nullable=False, primary_key=True
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(
        schema="public",
        schemas=("embedding", "public"),
        tables={
            "public.images": img,
            "embedding.image_embeddings": emb,
            "public.audit_entry": pub_shared,
            "embedding.audit_entry": emb_shared,
        },
    )
    rep = pgm.analyze_onboarding(snap)
    assert rep.migratable is True
    assert not any(f.code == "TABLE_NAME_NON_SNAKE" for f in rep.findings)

    adoption = pgm.suggest_adoption_map(snap)
    assert adoption.tables["public.images"].target == "public.image"
    assert adoption.tables["embedding.image_embeddings"].target == "embedding.image_embedding"

    scaf = pgm.scaffold_models(snap, adoption=adoption)
    assert "class Image(pg.Table, schema='public'):" in scaf.code
    assert "class ImageEmbedding(pg.Table, schema='embedding'):" in scaf.code
    assert "class PublicAuditEntry(pg.Table, schema='public'):" in scaf.code
    assert "class EmbeddingAuditEntry(pg.Table, schema='embedding'):" in scaf.code
    assert "pg.fk(Image, on_delete=pg.enums.OnDelete.CASCADE)" in scaf.code
    assert "schemas=('public', 'embedding')" in scaf.code
    assert not any("closes an FK cycle" in w for w in scaf.warnings)

    renamed = pgm.apply_ops(
        snap,
        (
            pgm.RenameTable(old_name="images", new_name="image", schema="public"),
            pgm.RenameColumn(table="image", old_name="id", new_name="image_id", schema="public"),
        ),
    )
    assert "public.image" in renamed.tables
    assert renamed.tables["embedding.image_embeddings"].foreign_keys[0].ref_table == "image"
    assert renamed.tables["embedding.image_embeddings"].foreign_keys[0].ref_columns == ("image_id",)


def test_legacy_index_expr_desc_and_duplicate_index_dedup() -> None:
    le = pgm.legacy_index_expr("lower(name)")
    assert le.desc().order is pg.enums.IndexOrder.DESC
    assert le.desc(nulls_last=True).order is pg.enums.IndexOrder.DESC_NULLS_LAST
    assert le.asc(nulls_first=True).order is pg.enums.IndexOrder.ASC_NULLS_FIRST

    tbl = pgm.TableSnapshot(
        name="notification",
        columns=(
            pgm.ColumnSnapshot(
                name="notification_id", pg_type="bigint", nullable=False, primary_key=True
            ),
            pgm.ColumnSnapshot(name="high_priority", pg_type="boolean", nullable=False),
            pgm.ColumnSnapshot(name="deleted_by_id", pg_type="bigint", nullable=True),
        ),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_expr_desc",
                columns=("expr_abcd1234",),
                exprs=("(high_priority)",),
                column_orders=("DESC",),
            ),
            pgm.IndexSnapshot(
                name="ix_dup_a",
                columns=("deleted_by_id",),
                where_sql="deleted_by_id IS NOT NULL",
            ),
            pgm.IndexSnapshot(
                name="ix_dup_b",
                columns=("deleted_by_id",),
                where_sql="deleted_by_id IS NOT NULL",
            ),
        ),
    )
    res = pgm.scaffold_models(pgm.SchemaSnapshot(schema="public", tables={"notification": tbl}))
    assert "pgm.legacy_index_expr('(high_priority)').desc()" in res.code
    assert res.code.count("cls.deleted_by_id, where=cls.deleted_by_id.is_not_null()") == 1
    assert any("skipped duplicate identical index 'ix_dup_b'" in w for w in res.warnings)


async def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        await pgm.run_cli(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("pgdorm ")
