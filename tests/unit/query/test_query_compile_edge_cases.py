"""Edge-case unit tests for DDL emitters, policy subqueries, and staging/partition helpers."""

import importlib
from datetime import date
from types import SimpleNamespace

import pytest

import pgdorm as pgd
from pgdorm.enums import GeneratedMode, OnCommit, PartitionStrategy, TableLockMode
from pgdorm.model import (
    ColNode,
    ColumnIrSpec,
    PartitionBounds,
    PartitionBy,
    QueryBuildError,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedIndex,
    ResolvedPolicy,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
)
from tests.test_support.dorm import Booking, DoorEvent, Guest, Room, StageGuestFeed
from tests.test_support.model_fixtures import (
    CollatedEntry,
    InheritedPolicyChild,
    ScheduleBooking,
    ScheduleSlot,
    VectorDoc,
)

_ddl_mod = importlib.import_module("pgdorm.query._compile._ddl")
_ddl_alter_mod = importlib.import_module("pgdorm.query._compile._ddl_alter")
_ddl_rbac_mod = importlib.import_module("pgdorm.query._compile._ddl_rbac")
_ddl_table_mod = importlib.import_module("pgdorm.query._compile._ddl_table")
_ddl_table_ops_mod = importlib.import_module("pgdorm.query._compile._ddl_table_ops")
_policy_mod = importlib.import_module("pgdorm.query._compile._policy_subquery")
_helpers_mod = importlib.import_module("pgdorm.query._compile._helpers")
_helpers_extra_mod = importlib.import_module("pgdorm.query._compile._helpers_extra")

CompiledDdl = _ddl_mod.CompiledDdl
CollationDdlOptions = _ddl_alter_mod.CollationDdlOptions
FkDdlOptions = _ddl_alter_mod.FkDdlOptions
IndexDdlOptions = _ddl_alter_mod.IndexDdlOptions
FkAddTarget = _ddl_table_ops_mod.FkAddTarget


def test_ddl_database_schema_extension_collation_and_maintenance() -> None:
    assert CompiledDdl.create_database("app").sql == "CREATE DATABASE app"
    assert (
        CompiledDdl.create_database("app", template="tpl").sql == "CREATE DATABASE app TEMPLATE tpl"
    )
    assert CompiledDdl.drop_database("app").sql == "DROP DATABASE IF EXISTS app"
    assert CompiledDdl.drop_database("app", if_exists=False, force=True).sql == (
        "DROP DATABASE app WITH (FORCE)"
    )

    assert CompiledDdl.create_schema("app").sql == "CREATE SCHEMA IF NOT EXISTS app"
    assert CompiledDdl.create_schema("app", if_not_exists=False).sql == "CREATE SCHEMA app"
    assert CompiledDdl.drop_schema("app").sql == "DROP SCHEMA IF EXISTS app"
    assert CompiledDdl.drop_schema("app", if_exists=False, cascade=True).sql == (
        "DROP SCHEMA app CASCADE"
    )

    assert CompiledDdl.create_extension("vector").sql == "CREATE EXTENSION IF NOT EXISTS vector"
    ext_full = CompiledDdl.create_extension(
        "vector", schema="ext", version="0.8.0", if_not_exists=False
    )
    assert ext_full.sql == "CREATE EXTENSION vector WITH SCHEMA ext VERSION '0.8.0'"
    assert CompiledDdl.drop_extension("vector").sql == "DROP EXTENSION IF EXISTS vector"
    assert CompiledDdl.drop_extension("vector", if_exists=False, cascade=True).sql == (
        "DROP EXTENSION vector CASCADE"
    )

    coll_min = CompiledDdl.create_collation(
        "app", "ci", options=CollationDdlOptions(provider="icu", locale="und-u-ks-level2")
    )
    assert "CREATE COLLATION IF NOT EXISTS app.ci" in coll_min.sql
    assert "deterministic = true" in coll_min.sql
    coll_full = CompiledDdl.create_collation(
        None,
        "ci2",
        options=CollationDdlOptions(
            provider="ICU",
            locale="de-DE",
            deterministic=False,
            rules="&a < b",
            version="1.0",
            if_not_exists=False,
        ),
    )
    assert "deterministic = false" in coll_full.sql
    assert "rules = '&a < b'" in coll_full.sql
    assert "version = '1.0'" in coll_full.sql
    assert CompiledDdl.drop_collation("app", "ci").sql == "DROP COLLATION IF EXISTS app.ci"
    assert CompiledDdl.drop_collation(None, "ci", if_exists=False, cascade=True).sql == (
        "DROP COLLATION ci CASCADE"
    )

    assert CompiledDdl.drop_table("app", "t").sql == "DROP TABLE IF EXISTS app.t"
    assert CompiledDdl.drop_table(None, "t", if_exists=False, cascade=True).sql == (
        "DROP TABLE t CASCADE"
    )
    assert CompiledDdl.drop_index("app", "idx_a").sql == "DROP INDEX IF EXISTS app.idx_a"
    assert CompiledDdl.drop_index(None, "idx_a", concurrently=True, if_exists=False).sql == (
        "DROP INDEX CONCURRENTLY idx_a"
    )

    assert CompiledDdl.analyze_table("app", "t").sql == "ANALYZE app.t"
    assert CompiledDdl.reindex_index("app", "i").sql == "REINDEX INDEX app.i"
    assert CompiledDdl.reindex_index("app", "i", concurrently=True).sql == (
        "REINDEX INDEX CONCURRENTLY app.i"
    )
    assert CompiledDdl.reindex_table("app", "t").sql == "REINDEX TABLE app.t"
    assert CompiledDdl.reindex_table("app", "t", concurrently=True).sql == (
        "REINDEX TABLE CONCURRENTLY app.t"
    )
    repack_full = CompiledDdl.repack_table(
        "app", "t", concurrently=True, analyze=True, using_index="idx_t"
    )
    assert repack_full.requires_pg19 is True
    assert repack_full.sql == "REPACK (CONCURRENTLY, ANALYZE) app.t USING INDEX idx_t"
    repack_min = CompiledDdl.repack_table(None, "t", concurrently=False, analyze=False)
    assert repack_min.sql == "REPACK t"
    assert CompiledDdl.deallocate_all().sql == "DEALLOCATE ALL"


def test_ddl_comments_indexes_and_partitions() -> None:
    assert CompiledDdl.comment_on_table("app", "t", "tbl doc").sql == (
        "COMMENT ON TABLE app.t IS 'tbl doc'"
    )
    assert CompiledDdl.comment_on_table("app", "t", None).sql == "COMMENT ON TABLE app.t IS NULL"
    assert CompiledDdl.comment_on_column("app", "t", "c", "col doc").sql == (
        "COMMENT ON COLUMN app.t.c IS 'col doc'"
    )
    assert CompiledDdl.comment_on_schema("app", "sch doc").sql == (
        "COMMENT ON SCHEMA app IS 'sch doc'"
    )
    assert CompiledDdl.comment_on_index("app", "idx", "idx doc").sql == (
        "COMMENT ON INDEX app.idx IS 'idx doc'"
    )
    assert CompiledDdl.comment_on_constraint("app", "t", "ck_1", "ck doc").sql == (
        "COMMENT ON CONSTRAINT ck_1 ON app.t IS 'ck doc'"
    )
    with pytest.raises(ValueError, match="empty SQL comment"):
        CompiledDdl.comment_on_table("app", "t", "")
    with pytest.raises(ValueError, match="NUL bytes"):
        CompiledDdl.comment_on_table("app", "t", "bad\x00comment")

    idx_opts = IndexDdlOptions(
        unique=True,
        nulls_not_distinct=True,
        concurrently=True,
        if_not_exists=False,
        using="gin",
        where_sql="active = TRUE",
        column_orders=("ASC", "DESC NULLS LAST"),
        opclasses=("gin_trgm_ops", None),
        exprs=(None, "lower(email)"),
        include=("name",),
        storage_params=(("fastupdate", "off"),),
    )
    idx_sql = _ddl_alter_mod.sql_create_index(
        "app", "guest", "uq_guest_email", ("title", "email"), options=idx_opts
    )
    assert "CREATE UNIQUE INDEX CONCURRENTLY uq_guest_email" in idx_sql
    assert "USING gin" in idx_sql
    assert "INCLUDE (name)" in idx_sql
    assert "NULLS NOT DISTINCT" in idx_sql
    assert "WITH (fastupdate = off)" in idx_sql
    assert "WHERE active = TRUE" in idx_sql

    idx_spec_no_schema = ResolvedIndex(
        name="idx_plain",
        columns=("id",),
        unique=False,
        nulls_not_distinct=True,
        using="btree",
        where_sql=None,
        column_orders=("   ",),
    )
    plain_idx = CompiledDdl.create_index(idx_spec_no_schema, schema="app", table="t")
    assert "NULLS NOT DISTINCT" not in plain_idx.sql
    assert "ON app.t (id)" in plain_idx.sql

    idx_spec_with_schema = SimpleNamespace(
        name="idx_s",
        columns=("id",),
        unique=False,
        nulls_not_distinct=False,
        using="btree",
        where_sql=None,
        column_orders=(),
        opclasses=(),
        exprs=(),
        include=(),
        storage_params=(),
        schema="s1",
        table="t1",
        concurrently=False,
    )
    assert "ON s1.t1 (id)" in CompiledDdl.create_index(idx_spec_with_schema).sql

    assert CompiledDdl.create_partition("app", "ev", "ev_def", is_default=True).sql == (
        "CREATE TABLE IF NOT EXISTS app.ev_def PARTITION OF app.ev DEFAULT"
    )
    assert (
        CompiledDdl.create_partition(
            "app", "ev", "ev_1", for_values="IN (1)", if_not_exists=False, part_schema="p"
        ).sql
        == "CREATE TABLE p.ev_1 PARTITION OF app.ev FOR VALUES IN (1)"
    )
    with pytest.raises(ValueError, match="create_partition requires"):
        CompiledDdl.create_partition("app", "ev", "ev_bad")

    assert CompiledDdl.attach_partition("app", "ev", "ev_def", is_default=True).sql == (
        "ALTER TABLE app.ev ATTACH PARTITION app.ev_def DEFAULT"
    )
    assert (
        CompiledDdl.attach_partition("app", "ev", "ev_1", for_values="IN (1)", part_schema="p").sql
        == "ALTER TABLE app.ev ATTACH PARTITION p.ev_1 FOR VALUES IN (1)"
    )
    with pytest.raises(ValueError, match="attach_partition requires"):
        CompiledDdl.attach_partition("app", "ev", "ev_bad")

    assert CompiledDdl.detach_partition("app", "ev", "ev_1").sql == (
        "ALTER TABLE app.ev DETACH PARTITION app.ev_1"
    )
    assert CompiledDdl.detach_partition("app", "ev", "ev_1", concurrently=True).sql == (
        "ALTER TABLE app.ev DETACH PARTITION app.ev_1 CONCURRENTLY"
    )
    assert (
        CompiledDdl.detach_partition("app", "ev", "ev_1", finalize=True, part_schema="p").sql
        == "ALTER TABLE app.ev DETACH PARTITION p.ev_1 FINALIZE"
    )


def test_ddl_rbac_policies_roles_grants_and_triggers() -> None:
    assert "ENABLE ROW LEVEL SECURITY" in CompiledDdl.enable_rls("app", "t").sql
    assert "FORCE ROW LEVEL SECURITY" in CompiledDdl.enable_rls("app", "t", force=True).sql
    assert "DISABLE ROW LEVEL SECURITY" in CompiledDdl.disable_rls("app", "t").sql
    assert "NO FORCE ROW LEVEL SECURITY" in CompiledDdl.disable_rls("app", "t", no_force=True).sql

    pol_full = CompiledDdl.create_policy(
        "app",
        "t",
        "p_restrict",
        cmd="select",
        roles=("PUBLIC", "app_reader"),
        using_sql="tenant_id = 1",
        with_check_sql="tenant_id = 1",
        permissive=False,
    )
    assert "AS RESTRICTIVE FOR SELECT TO PUBLIC, app_reader" in pol_full.sql
    assert "USING (tenant_id = 1)" in pol_full.sql
    assert "WITH CHECK (tenant_id = 1)" in pol_full.sql

    pol_min = CompiledDdl.create_policy("app", "t", "p_min")
    assert pol_min.sql == "CREATE POLICY p_min ON app.t FOR ALL"

    assert (
        CompiledDdl.create_policy(
            "app",
            "t",
            "p_spec",
            cmd="INSERT",
            roles=("writer",),
            with_check_sql="TRUE",
        ).sql
    ) == "CREATE POLICY p_spec ON app.t FOR INSERT TO writer WITH CHECK (TRUE)"
    with pytest.raises(ValueError, match="Invalid policy command"):
        CompiledDdl.create_policy("app", "t", "p_bad", cmd="TRUNCATE")

    assert CompiledDdl.drop_policy("app", "t", "p1").sql == "DROP POLICY IF EXISTS p1 ON app.t"
    assert CompiledDdl.drop_policy("app", "t", "p1", if_exists=False).sql == (
        "DROP POLICY p1 ON app.t"
    )

    role_full = CompiledDdl.create_role(
        "svc_user", login=True, inherit=False, bypassrls=True, in_roles=("parent_r",)
    )
    assert role_full.sql == "CREATE ROLE svc_user LOGIN NOINHERIT BYPASSRLS IN ROLE parent_r"
    assert CompiledDdl.create_role("r2").sql == "CREATE ROLE r2 NOLOGIN NOBYPASSRLS"
    with pytest.raises(ValueError, match="PUBLIC"):
        CompiledDdl.create_role("public")
    assert CompiledDdl.drop_role("r2").sql == "DROP ROLE IF EXISTS r2"
    assert CompiledDdl.drop_role("r2", if_exists=False).sql == "DROP ROLE r2"

    assert CompiledDdl.grant(("SELECT", "INSERT"), "TABLE", "app.t", "PUBLIC").sql == (
        "GRANT SELECT, INSERT ON TABLE app.t TO PUBLIC"
    )
    assert CompiledDdl.grant(("SELECT",), "TABLE", "app.t", "r1", revoke=True).sql == (
        "REVOKE SELECT ON TABLE app.t FROM r1"
    )
    assert CompiledDdl.grant_schema("app", "r1", ("USAGE", "CREATE")).sql == (
        "GRANT USAGE, CREATE ON SCHEMA app TO r1"
    )
    assert CompiledDdl.revoke_schema("app", "r1", ("USAGE",)).sql == (
        "REVOKE USAGE ON SCHEMA app FROM r1"
    )
    assert CompiledDdl.grant_table("app", "t", "r1", ("SELECT",)).sql == (
        "GRANT SELECT ON TABLE app.t TO r1"
    )
    assert CompiledDdl.revoke_table("app", "t", "r1", ("SELECT",)).sql == (
        "REVOKE SELECT ON TABLE app.t FROM r1"
    )
    assert CompiledDdl.grant_schema_sequences("app", "r1", ("USAGE", "SELECT")).sql == (
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO r1"
    )
    assert CompiledDdl.revoke_schema_sequences("app", "r1", ("USAGE",)).sql == (
        "REVOKE USAGE ON ALL SEQUENCES IN SCHEMA app FROM r1"
    )
    assert CompiledDdl.grant_role("r_parent", "r_child").sql == "GRANT r_parent TO r_child"
    assert CompiledDdl.revoke_role("r_parent", "r_child").sql == "REVOKE r_parent FROM r_child"

    with pytest.raises(ValueError, match="privilege list must not be empty"):
        CompiledDdl.grant((), "TABLE", "app.t", "r1")
    with pytest.raises(ValueError, match="Invalid PostgreSQL privilege"):
        CompiledDdl.grant(("DROP",), "TABLE", "app.t", "r1")
    with pytest.raises(ValueError, match="invalid schema privilege"):
        CompiledDdl.grant_schema("app", "r1", ("SELECT",))
    with pytest.raises(ValueError, match="invalid sequences privilege"):
        CompiledDdl.grant_schema_sequences("app", "r1", ("DELETE",))

    adp1 = CompiledDdl.alter_default_privileges(
        "app", "PUBLIC", "TABLES", ("SELECT",), for_role="owner_r"
    )
    assert adp1.sql == (
        "ALTER DEFAULT PRIVILEGES FOR ROLE owner_r IN SCHEMA app GRANT SELECT ON TABLES TO PUBLIC"
    )
    adp2 = CompiledDdl.alter_default_privileges("app", "r1", "SEQUENCES", ("USAGE",), revoke=True)
    assert adp2.sql == "ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE USAGE ON SEQUENCES FROM r1"
    with pytest.raises(ValueError, match="invalid ALTER DEFAULT PRIVILEGES object_kind"):
        CompiledDdl.alter_default_privileges("app", "r1", "FUNCTIONS", ("USAGE",))
    with pytest.raises(ValueError, match="At least one privilege"):
        CompiledDdl.alter_default_privileges("app", "r1", "TABLES", ())
    with pytest.raises(ValueError, match="invalid sequences privilege"):
        CompiledDdl.alter_default_privileges("app", "r1", "SEQUENCES", ("INSERT",))

    fn_default = CompiledDdl.create_append_only_function("app")
    assert "RAISE EXCEPTION 'table % is append-only" in fn_default.sql
    fn_custom = CompiledDdl.create_append_only_function("app", message="no $pgdorm$ edit's")
    assert "$pgdorm_1$" in fn_custom.sql
    assert "edit''s" in fn_custom.sql
    assert (
        "BEFORE UPDATE OR DELETE ON app.t" in CompiledDdl.create_append_only_trigger("app", "t").sql
    )
    assert CompiledDdl.drop_append_only_trigger("app", "t").sql == (
        "DROP TRIGGER IF EXISTS trg__append_only__t ON app.t"
    )
    assert (
        CompiledDdl.drop_append_only_trigger(
            "app", "t", trigger_name="custom_trg", if_exists=False
        ).sql
        == "DROP TRIGGER custom_trg ON app.t"
    )
    assert CompiledDdl.drop_function("app", "fn").sql == "DROP FUNCTION IF EXISTS app.fn()"
    assert CompiledDdl.drop_function("app", "fn", if_exists=False).sql == "DROP FUNCTION app.fn()"


def test_ddl_table_ops_mixin_and_table_builder() -> None:
    assert "RENAME TO new_t" in CompiledDdl.rename_table("app", "old_t", "new_t").sql
    assert (
        "ADD COLUMN IF NOT EXISTS c int"
        in CompiledDdl.add_column("app", "t", "c int", if_not_exists=True).sql
    )
    assert (
        "DROP COLUMN c CASCADE"
        in CompiledDdl.drop_column("app", "t", "c", if_exists=False, cascade=True).sql
    )
    assert "RENAME COLUMN a TO b" in CompiledDdl.rename_column("app", "t", "a", "b").sql
    assert (
        "TYPE bigint USING c::bigint"
        in CompiledDdl.alter_column_type("app", "t", "c", "bigint", using_sql="c::bigint").sql
    )
    assert (
        "SET EXPRESSION AS (a + b)"
        in CompiledDdl.alter_column_expression("app", "t", "c", "a + b").sql
    )
    assert "SET DEFAULT 0" in CompiledDdl.set_column_default("app", "t", "c", "0").sql
    assert "DROP DEFAULT" in CompiledDdl.drop_column_default("app", "t", "c").sql
    assert "ALTER COLUMN c SET NOT NULL" in CompiledDdl.set_not_null("app", "t", "c").sql
    assert (
        "ADD CONSTRAINT nn_c NOT NULL c NOT VALID"
        in CompiledDdl.set_not_null("app", "t", "c", constraint_name="nn_c", not_valid=True).sql
    )
    assert (
        "ADD NOT NULL c NOT VALID" in CompiledDdl.set_not_null("app", "t", "c", not_valid=True).sql
    )
    assert "DROP NOT NULL" in CompiledDdl.drop_not_null("app", "t", "c").sql

    assert "PRIMARY KEY (id)" in CompiledDdl.add_primary_key("app", "t", "pk_t", ("id",)).sql
    assert (
        "PRIMARY KEY (id, span WITHOUT OVERLAPS)"
        in CompiledDdl.add_temporal_constraint("app", "t", "pk_t", ("id", "span"), is_pk=True).sql
    )
    assert (
        "UNIQUE (id, span WITHOUT OVERLAPS)"
        in CompiledDdl.add_temporal_constraint("app", "t", "uq_t", ("id", "span"), is_pk=False).sql
    )
    assert (
        "UNIQUE USING INDEX idx_u"
        in CompiledDdl.add_unique("app", "t", "uq_t", ("a",), using_index="idx_u").sql
    )
    assert (
        "UNIQUE NULLS NOT DISTINCT (a)"
        in CompiledDdl.add_unique("app", "t", "uq_t", ("a",), nulls_not_distinct=True).sql
    )
    assert (
        "CHECK (a > 0) NOT ENFORCED NOT VALID"
        in CompiledDdl.add_check("app", "t", "ck_a", "a > 0", not_valid=True, enforced=False).sql
    )
    assert "CHECK (a > 0)" in CompiledDdl.add_check("app", "t", "ck_a", "a > 0").sql
    assert (
        "EXCLUDE USING gist (a WITH =) WHERE (active)"
        in CompiledDdl.add_exclude(
            "app", "t", "ex_a", "GIST", (("a", "="),), where_sql="active"
        ).sql
    )
    assert (
        "EXCLUDE USING gist (a WITH =)"
        in CompiledDdl.add_exclude("app", "t", "ex_a", "GIST", (("a", "="),)).sql
    )

    fk_full = FkAddTarget(
        name="fk_t_p",
        columns=("p_id", "span"),
        ref_schema="app",
        ref_table="parent",
        ref_columns=("id", "span"),
        options=FkDdlOptions(
            on_delete="SET NULL",
            on_delete_columns=("p_id",),
            deferrable=True,
            initially_deferred=True,
            enforced=False,
            period=True,
        ),
        not_valid=True,
    )
    fk_sql = CompiledDdl.add_foreign_key("app", "t", fk_full).sql
    assert "PERIOD span" in fk_sql
    assert "ON DELETE SET NULL (p_id)" in fk_sql
    assert "DEFERRABLE INITIALLY DEFERRED" in fk_sql
    assert "NOT ENFORCED" in fk_sql
    assert fk_sql.endswith("NOT VALID")

    fk_cascade = _ddl_alter_mod.sql_fk_constraint(
        "fk2",
        ("p_id",),
        None,
        "parent",
        ("id",),
        options=FkDdlOptions(on_delete="CASCADE", deferrable=True, initially_deferred=False),
    )
    assert "ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE" in fk_cascade
    fk_no_action = _ddl_alter_mod.sql_fk_constraint(
        "fk3", ("p_id",), None, "parent", ("id",), options=FkDdlOptions(on_delete="NO ACTION")
    )
    assert "ON DELETE" not in fk_no_action
    assert _ddl_alter_mod._format_fk_cols((), period=True) == ""

    assert (
        "DROP CONSTRAINT IF EXISTS ck_1 CASCADE"
        in CompiledDdl.drop_constraint("app", "t", "ck_1", cascade=True).sql
    )
    assert "RENAME CONSTRAINT a TO b" in CompiledDdl.rename_constraint("app", "t", "a", "b").sql
    assert "VALIDATE CONSTRAINT ck_1" in CompiledDdl.validate_constraint("app", "t", "ck_1").sql
    assert (
        "ALTER CONSTRAINT ck_1 ENFORCED"
        in CompiledDdl.alter_constraint_enforced("app", "t", "ck_1", enforced=True).sql
    )
    assert (
        "ALTER CONSTRAINT ck_1 NOT ENFORCED"
        in CompiledDdl.alter_constraint_enforced("app", "t", "ck_1", enforced=False).sql
    )
    assert CompiledDdl.rename_index("app", "i1", "i2").sql == "ALTER INDEX app.i1\n  RENAME TO i2"
    assert (
        CompiledDdl.attach_index_partition("app", "p_idx", "app", "c_idx").sql
    ) == "ALTER INDEX app.p_idx ATTACH PARTITION app.c_idx"

    # Exercise create_table_from_ir on rich model fixtures + synthetic TableIrSpec edge cases
    for tbl in (CollatedEntry, ScheduleSlot, ScheduleBooking, VectorDoc, InheritedPolicyChild):
        ddls = CompiledDdl.create_table_from_ir(tbl._to_ir_spec())
        assert ddls
        assert ddls[0].sql.startswith("CREATE TABLE")

    col_gen_obj = ColumnIrSpec(
        name="g1",
        pg_type="text",
        nullable=False,
        not_null_name="nn_g1",
        unique=True,
        nulls_not_distinct=True,
        generated_expr_sql="a || b",
        generated_mode=GeneratedMode.STORED,
        comment="gen col",
    )
    col_gen_empty = ColumnIrSpec(
        name="g2",
        pg_type="int4",
        nullable=True,
        generated_expr_sql="1 + 1",
        generated_mode=GeneratedMode.VIRTUAL,
        identity=True,
        identity_always=True,
    )
    col_plain = ColumnIrSpec(name="c3", pg_type="", nullable=True, default_sql="0", comment=None)
    rich_spec = TableIrSpec(
        schema="app",
        name="rich_t",
        temp_mode=None,
        unlogged=True,
        columns=(col_gen_obj, col_gen_empty, col_plain),
        pk_order=("g1",),
        pk_without_overlaps=True,
        unique_constraints=(
            ResolvedUnique(
                name="uq_g2", columns=("g2",), nulls_not_distinct=True, without_overlaps=True
            ),
        ),
        temporal_constraints=(
            ResolvedTemporal(
                name="tpk", kind="unique", columns=("g1",), range_column="g2", is_primary_key=True
            ),
            ResolvedTemporal(
                name="tfk",
                kind="fk",
                columns=("g1", "g2"),
                ref_schema="app",
                ref_table="other",
                ref_columns=("a", "b"),
            ),
        ),
        excludes=(
            ResolvedExclude(name="ex1", using="gist", elements=(("g1", "="),), where_sql="g2 > 0"),
        ),
        checks=(
            ResolvedCheck(name="ck1", expr_sql="g2 > 0", enforced=False, not_valid=True),
            ResolvedCheck(name="", expr_sql="g2 < 10", enforced=True, not_valid=False),
        ),
        indexes=(ResolvedIndex(name="idx_g1", columns=("g1",)),),
        comment="table comment",
        rls_enabled=True,
        rls_forced=True,
        policies=(
            ResolvedPolicy(
                name="p1",
                cmd="SELECT",
                permissive=True,
                roles=(),
                using_sql="TRUE",
                with_check_sql=None,
            ),
        ),
        append_only=True,
        partition_by=PartitionBy(strategy=PartitionStrategy.RANGE, columns=("g1",)),
    )
    rich_ddls = CompiledDdl.create_table_from_ir(rich_spec, if_not_exists=False)
    create_sql = rich_ddls[0].sql
    assert "CREATE UNLOGGED TABLE app.rich_t" in create_sql
    assert "GENERATED ALWAYS AS (a || b) STORED" in create_sql
    assert "CONSTRAINT nn_g1 NOT NULL" in create_sql
    assert "NULLS NOT DISTINCT" in create_sql
    assert "GENERATED ALWAYS AS IDENTITY" in create_sql
    assert "GENERATED ALWAYS AS (1 + 1) VIRTUAL" in create_sql
    assert "PRIMARY KEY (g1 WITHOUT OVERLAPS)" in create_sql
    assert "NOT ENFORCED NOT VALID" in create_sql
    assert "PARTITION BY RANGE (g1)" in create_sql
    assert any("COMMENT ON TABLE app.rich_t" in d.sql for d in rich_ddls)
    assert any("COMMENT ON COLUMN app.rich_t.g1" in d.sql for d in rich_ddls)
    assert any("FORCE ROW LEVEL SECURITY" in d.sql for d in rich_ddls)
    assert any("CREATE OR REPLACE TRIGGER" in d.sql for d in rich_ddls)

    # Constraints-only table (no columns) and empty table (neither columns nor constraints)
    constraints_only = TableIrSpec(
        schema=None,
        name="c_only",
        columns=(),
        checks=(ResolvedCheck(name="ck_x", expr_sql="TRUE"),),
    )
    assert "CONSTRAINT ck_x CHECK (TRUE)" in CompiledDdl.create_table(constraints_only).sql
    empty_spec = TableIrSpec(
        schema=None, name="empty_t", columns=(), temp_mode=OnCommit.DELETE_ROWS
    )
    assert "ON COMMIT DELETE ROWS" in CompiledDdl.create_table(empty_spec).sql

    # Column unique_name explicit vs derived vs nameless table
    col_uq_named = ColumnIrSpec(
        name="code", pg_type="text", nullable=False, unique=True, unique_name="uq__t__code__abc123"
    )
    col_uq_fallback = ColumnIrSpec(name="slug", pg_type="text", nullable=False, unique=True)
    assert "CONSTRAINT uq__t__code__abc123 UNIQUE" in _ddl_table_mod.format_column_def(
        col_uq_named, table_name="t"
    )
    assert "CONSTRAINT uq__t__slug UNIQUE" in _ddl_table_mod.format_column_def(
        col_uq_fallback, table_name="t"
    )
    assert _ddl_table_mod.format_column_def(col_uq_fallback, table_name="").endswith("UNIQUE")


def test_policy_subquery_compilation_and_checks() -> None:
    compile_policy_subquery = _policy_mod.compile_policy_subquery
    with pytest.raises(TypeError, match="expects a Select query"):
        compile_policy_subquery("not a select")

    # Correlated + joined + duplicate filtered col + complex exprs (between, func args, case)
    q = (
        pgd.select(Booking)
        .join(Room, on=Booking.dormitory_id == Room.dormitory_id)
        .where(
            Booking.primary_guest_id == Guest.guest_id,
            Booking.booking_id > 0,
            Booking.booking_id.between(1, 10),
            pgd.func("coalesce", Booking.booking_id, pgd.lit(1)) > 0,
        )
        .allow_seq_scan(reason="policy_test")
    )
    sql, checks = compile_policy_subquery(q)
    assert "SELECT 1" in sql
    assert len(checks) == 1
    assert checks[0].table == "booking"
    assert checks[0].is_correlated is True
    assert checks[0].filtered_cols == ("primary_guest_id", "booking_id")
    assert checks[0].allow_seq_scan_reason == "policy_test"

    # Non-concrete source (scalar select) yields empty checks; tuple & unknown object walk
    scalar_q = pgd.select_expr(pgd.lit(1))
    s_sql, s_checks = compile_policy_subquery(scalar_q)
    assert "SELECT 1" in s_sql
    assert s_checks == ()
    out_cols: list[ColNode] = []
    _policy_mod._collect_col_nodes((None, 1, "x", [Guest.guest_id], object()), out_cols)
    assert len(out_cols) == 1


def test_helpers_and_partition_edge_cases() -> None:
    with pytest.raises(TypeError, match="PoolMode enum"):
        _helpers_mod.compile_stage_batch(
            StageGuestFeed,
            [],
            pool_mode="direct",  # ty: ignore[invalid-argument-type]
        )

    assert _helpers_extra_mod.resolve_partition_target("custom.part_a", "public") == (
        "custom",
        "part_a",
    )
    assert _helpers_extra_mod.resolve_partition_target(DoorEvent, "public")[1] == "door_event"
    with pytest.raises(QueryBuildError, match="Invalid partition target"):
        _helpers_extra_mod.resolve_partition_target("   ", "public")

    with pytest.raises(QueryBuildError, match="PartitionBounds"):
        _helpers_extra_mod.compile_attach_partition(
            DoorEvent,
            "door_event_p1",
            bounds="bad",  # ty: ignore[invalid-argument-type]
        )

    d1 = _helpers_extra_mod.compile_detach_partition(DoorEvent, "door_event_p1", concurrently=True)
    assert "DETACH PARTITION" in d1.sql
    assert "CONCURRENTLY" in d1.sql
    with pytest.raises(ValueError, match="cannot combine concurrently=True and finalize=True"):
        _helpers_extra_mod.compile_detach_partition(
            DoorEvent, "door_event_p1", concurrently=True, finalize=True
        )

    ddls = _helpers_extra_mod.compile_create_partitions(
        DoorEvent,
        [("door_event_2026", PartitionBounds.range(date(2026, 1, 1), date(2027, 1, 1)))],
    )
    assert len(ddls) == 1
    assert "PARTITION OF" in ddls[0].sql
    lock_batch = _helpers_mod.compile_lock_table_batch(
        [Guest], mode=TableLockMode.SHARE, nowait=True
    )
    assert len(lock_batch) == 1
