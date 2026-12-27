"""Edge-case unit tests for DDL emitters, policy subqueries, and staging/partition helpers."""

import importlib
from collections.abc import Callable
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
_ddl_table_mod = importlib.import_module("pgdorm.query._compile._ddl_table")
_ddl_table_ops_mod = importlib.import_module("pgdorm.query._compile._ddl_table_ops")
_policy_mod = importlib.import_module("pgdorm.query._compile._policy_subquery")
_helpers_mod = importlib.import_module("pgdorm.query._compile._helpers")
_helpers_extra_mod = importlib.import_module("pgdorm.query._compile._helpers")

D = _ddl_mod.CompiledDdl
CollationDdlOptions = _ddl_alter_mod.CollationDdlOptions
FkDdlOptions = _ddl_alter_mod.FkDdlOptions
IndexDdlOptions = _ddl_alter_mod.IndexDdlOptions
FkAddTarget = _ddl_table_ops_mod.FkAddTarget

type _DdlBuilder = Callable[[], object]

_EXACT_DDL_CASES: dict[str, tuple[_DdlBuilder, str]] = {
    "create-db": (lambda: D.create_database("app"), "CREATE DATABASE app"),
    "create-db-tpl": (
        lambda: D.create_database("app", template="tpl"),
        "CREATE DATABASE app TEMPLATE tpl",
    ),
    "drop-db": (lambda: D.drop_database("app"), "DROP DATABASE IF EXISTS app"),
    "drop-db-force": (
        lambda: D.drop_database("app", if_exists=False, force=True),
        "DROP DATABASE app WITH (FORCE)",
    ),
    "create-schema": (lambda: D.create_schema("app"), "CREATE SCHEMA IF NOT EXISTS app"),
    "create-schema-strict": (
        lambda: D.create_schema("app", if_not_exists=False),
        "CREATE SCHEMA app",
    ),
    "drop-schema": (lambda: D.drop_schema("app"), "DROP SCHEMA IF EXISTS app"),
    "drop-schema-cascade": (
        lambda: D.drop_schema("app", if_exists=False, cascade=True),
        "DROP SCHEMA app CASCADE",
    ),
    "create-ext": (
        lambda: D.create_extension("vector"),
        "CREATE EXTENSION IF NOT EXISTS vector",
    ),
    "create-ext-full": (
        lambda: D.create_extension("vector", schema="ext", version="0.8.0", if_not_exists=False),
        "CREATE EXTENSION vector WITH SCHEMA ext VERSION '0.8.0'",
    ),
    "drop-ext": (lambda: D.drop_extension("vector"), "DROP EXTENSION IF EXISTS vector"),
    "drop-ext-cascade": (
        lambda: D.drop_extension("vector", if_exists=False, cascade=True),
        "DROP EXTENSION vector CASCADE",
    ),
    "drop-collation": (lambda: D.drop_collation("app", "ci"), "DROP COLLATION IF EXISTS app.ci"),
    "drop-collation-cascade": (
        lambda: D.drop_collation(None, "ci", if_exists=False, cascade=True),
        "DROP COLLATION ci CASCADE",
    ),
    "drop-table": (lambda: D.drop_table("app", "t"), "DROP TABLE IF EXISTS app.t"),
    "drop-table-cascade": (
        lambda: D.drop_table(None, "t", if_exists=False, cascade=True),
        "DROP TABLE t CASCADE",
    ),
    "drop-index": (lambda: D.drop_index("app", "idx_a"), "DROP INDEX IF EXISTS app.idx_a"),
    "drop-index-conc": (
        lambda: D.drop_index(None, "idx_a", concurrently=True, if_exists=False),
        "DROP INDEX CONCURRENTLY idx_a",
    ),
    "analyze-table": (lambda: D.analyze_table("app", "t"), "ANALYZE app.t"),
    "reindex-index": (lambda: D.reindex_index("app", "i"), "REINDEX INDEX app.i"),
    "reindex-index-conc": (
        lambda: D.reindex_index("app", "i", concurrently=True),
        "REINDEX INDEX CONCURRENTLY app.i",
    ),
    "reindex-table": (lambda: D.reindex_table("app", "t"), "REINDEX TABLE app.t"),
    "reindex-table-conc": (
        lambda: D.reindex_table("app", "t", concurrently=True),
        "REINDEX TABLE CONCURRENTLY app.t",
    ),
    "repack-min": (
        lambda: D.repack_table(None, "t", concurrently=False, analyze=False),
        "REPACK t",
    ),
    "deallocate-all": (D.deallocate_all, "DEALLOCATE ALL"),
    "comment-table": (
        lambda: D.comment_on_table("app", "t", "tbl doc"),
        "COMMENT ON TABLE app.t IS 'tbl doc'",
    ),
    "comment-table-null": (
        lambda: D.comment_on_table("app", "t", None),
        "COMMENT ON TABLE app.t IS NULL",
    ),
    "comment-column": (
        lambda: D.comment_on_column("app", "t", "c", "col doc"),
        "COMMENT ON COLUMN app.t.c IS 'col doc'",
    ),
    "comment-schema": (
        lambda: D.comment_on_schema("app", "sch doc"),
        "COMMENT ON SCHEMA app IS 'sch doc'",
    ),
    "comment-index": (
        lambda: D.comment_on_index("app", "idx", "idx doc"),
        "COMMENT ON INDEX app.idx IS 'idx doc'",
    ),
    "comment-constraint": (
        lambda: D.comment_on_constraint("app", "t", "ck_1", "ck doc"),
        "COMMENT ON CONSTRAINT ck_1 ON app.t IS 'ck doc'",
    ),
    "create-part-default": (
        lambda: D.create_partition("app", "ev", "ev_def", is_default=True),
        "CREATE TABLE IF NOT EXISTS app.ev_def PARTITION OF app.ev DEFAULT",
    ),
    "create-part-values": (
        lambda: D.create_partition(
            "app", "ev", "ev_1", for_values="IN (1)", if_not_exists=False, part_schema="p"
        ),
        "CREATE TABLE p.ev_1 PARTITION OF app.ev FOR VALUES IN (1)",
    ),
    "attach-part-default": (
        lambda: D.attach_partition("app", "ev", "ev_def", is_default=True),
        "ALTER TABLE app.ev ATTACH PARTITION app.ev_def DEFAULT",
    ),
    "attach-part-values": (
        lambda: D.attach_partition("app", "ev", "ev_1", for_values="IN (1)", part_schema="p"),
        "ALTER TABLE app.ev ATTACH PARTITION p.ev_1 FOR VALUES IN (1)",
    ),
    "detach-part": (
        lambda: D.detach_partition("app", "ev", "ev_1"),
        "ALTER TABLE app.ev DETACH PARTITION app.ev_1",
    ),
    "detach-part-conc": (
        lambda: D.detach_partition("app", "ev", "ev_1", concurrently=True),
        "ALTER TABLE app.ev DETACH PARTITION app.ev_1 CONCURRENTLY",
    ),
    "detach-part-finalize": (
        lambda: D.detach_partition("app", "ev", "ev_1", finalize=True, part_schema="p"),
        "ALTER TABLE app.ev DETACH PARTITION p.ev_1 FINALIZE",
    ),
    "policy-min": (
        lambda: D.create_policy("app", "t", "p_min"),
        "CREATE POLICY p_min ON app.t FOR ALL",
    ),
    "policy-insert": (
        lambda: D.create_policy(
            "app", "t", "p_spec", cmd="INSERT", roles=("writer",), with_check_sql="TRUE"
        ),
        "CREATE POLICY p_spec ON app.t FOR INSERT TO writer WITH CHECK (TRUE)",
    ),
    "drop-policy": (
        lambda: D.drop_policy("app", "t", "p1"),
        "DROP POLICY IF EXISTS p1 ON app.t",
    ),
    "drop-policy-strict": (
        lambda: D.drop_policy("app", "t", "p1", if_exists=False),
        "DROP POLICY p1 ON app.t",
    ),
    "create-role-full": (
        lambda: D.create_role(
            "svc_user", login=True, inherit=False, bypassrls=True, in_roles=("parent_r",)
        ),
        "CREATE ROLE svc_user LOGIN NOINHERIT BYPASSRLS IN ROLE parent_r",
    ),
    "create-role-default": (lambda: D.create_role("r2"), "CREATE ROLE r2 NOLOGIN NOBYPASSRLS"),
    "drop-role": (lambda: D.drop_role("r2"), "DROP ROLE IF EXISTS r2"),
    "drop-role-strict": (lambda: D.drop_role("r2", if_exists=False), "DROP ROLE r2"),
    "grant-table-public": (
        lambda: D.grant(("SELECT", "INSERT"), "TABLE", "app.t", "PUBLIC"),
        "GRANT SELECT, INSERT ON TABLE app.t TO PUBLIC",
    ),
    "revoke-table-generic": (
        lambda: D.grant(("SELECT",), "TABLE", "app.t", "r1", revoke=True),
        "REVOKE SELECT ON TABLE app.t FROM r1",
    ),
    "grant-schema": (
        lambda: D.grant_schema("app", "r1", ("USAGE", "CREATE")),
        "GRANT USAGE, CREATE ON SCHEMA app TO r1",
    ),
    "revoke-schema": (
        lambda: D.revoke_schema("app", "r1", ("USAGE",)),
        "REVOKE USAGE ON SCHEMA app FROM r1",
    ),
    "grant-table": (
        lambda: D.grant_table("app", "t", "r1", ("SELECT",)),
        "GRANT SELECT ON TABLE app.t TO r1",
    ),
    "revoke-table": (
        lambda: D.revoke_table("app", "t", "r1", ("SELECT",)),
        "REVOKE SELECT ON TABLE app.t FROM r1",
    ),
    "grant-seqs": (
        lambda: D.grant_schema_sequences("app", "r1", ("USAGE", "SELECT")),
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO r1",
    ),
    "revoke-seqs": (
        lambda: D.revoke_schema_sequences("app", "r1", ("USAGE",)),
        "REVOKE USAGE ON ALL SEQUENCES IN SCHEMA app FROM r1",
    ),
    "grant-role": (lambda: D.grant_role("r_parent", "r_child"), "GRANT r_parent TO r_child"),
    "revoke-role": (lambda: D.revoke_role("r_parent", "r_child"), "REVOKE r_parent FROM r_child"),
    "adp-grant": (
        lambda: D.alter_default_privileges(
            "app", "PUBLIC", "TABLES", ("SELECT",), for_role="owner_r"
        ),
        "ALTER DEFAULT PRIVILEGES FOR ROLE owner_r IN SCHEMA app GRANT SELECT ON TABLES TO PUBLIC",
    ),
    "adp-revoke": (
        lambda: D.alter_default_privileges("app", "r1", "SEQUENCES", ("USAGE",), revoke=True),
        "ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE USAGE ON SEQUENCES FROM r1",
    ),
    "drop-ao-trigger": (
        lambda: D.drop_append_only_trigger("app", "t"),
        "DROP TRIGGER IF EXISTS trg__append_only__t ON app.t",
    ),
    "drop-ao-trigger-custom": (
        lambda: D.drop_append_only_trigger("app", "t", trigger_name="custom_trg", if_exists=False),
        "DROP TRIGGER custom_trg ON app.t",
    ),
    "drop-fn": (lambda: D.drop_function("app", "fn"), "DROP FUNCTION IF EXISTS app.fn()"),
    "drop-fn-strict": (
        lambda: D.drop_function("app", "fn", if_exists=False),
        "DROP FUNCTION app.fn()",
    ),
    "rename-index": (
        lambda: D.rename_index("app", "i1", "i2"),
        "ALTER INDEX app.i1\n  RENAME TO i2",
    ),
    "attach-index-part": (
        lambda: D.attach_index_partition("app", "p_idx", "app", "c_idx"),
        "ALTER INDEX app.p_idx ATTACH PARTITION app.c_idx",
    ),
}

_CLAUSE_DDL_CASES: dict[str, tuple[_DdlBuilder, str | tuple[str, ...]]] = {
    "coll-min": (
        lambda: D.create_collation(
            "app", "ci", options=CollationDdlOptions(provider="icu", locale="und-u-ks-level2")
        ),
        ("CREATE COLLATION IF NOT EXISTS app.ci", "deterministic = true"),
    ),
    "coll-full": (
        lambda: D.create_collation(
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
        ),
        ("deterministic = false", "rules = '&a < b'", "version = '1.0'"),
    ),
    "enable-rls": (lambda: D.enable_rls("app", "t"), "ENABLE ROW LEVEL SECURITY"),
    "force-rls": (lambda: D.enable_rls("app", "t", force=True), "FORCE ROW LEVEL SECURITY"),
    "disable-rls": (lambda: D.disable_rls("app", "t"), "DISABLE ROW LEVEL SECURITY"),
    "no-force-rls": (
        lambda: D.disable_rls("app", "t", no_force=True),
        "NO FORCE ROW LEVEL SECURITY",
    ),
    "policy-restrictive": (
        lambda: D.create_policy(
            "app",
            "t",
            "p_restrict",
            cmd="select",
            roles=("PUBLIC", "app_reader"),
            using_sql="tenant_id = 1",
            with_check_sql="tenant_id = 1",
            permissive=False,
        ),
        (
            "AS RESTRICTIVE FOR SELECT TO PUBLIC, app_reader",
            "USING (tenant_id = 1)",
            "WITH CHECK (tenant_id = 1)",
        ),
    ),
    "ao-fn": (
        lambda: D.create_append_only_function("app"),
        "RAISE EXCEPTION 'table % is append-only",
    ),
    "ao-fn-custom": (
        lambda: D.create_append_only_function("app", message="no $pgdorm$ edit's"),
        ("$pgdorm_1$", "edit''s"),
    ),
    "ao-trg": (
        lambda: D.create_append_only_trigger("app", "t"),
        "BEFORE UPDATE OR DELETE ON app.t",
    ),
    "rename-tbl": (lambda: D.rename_table("app", "old_t", "new_t"), "RENAME TO new_t"),
    "add-col": (
        lambda: D.add_column("app", "t", "c int", if_not_exists=True),
        "ADD COLUMN IF NOT EXISTS c int",
    ),
    "drop-col": (
        lambda: D.drop_column("app", "t", "c", if_exists=False, cascade=True),
        "DROP COLUMN c CASCADE",
    ),
    "rename-col": (lambda: D.rename_column("app", "t", "a", "b"), "RENAME COLUMN a TO b"),
    "alter-type": (
        lambda: D.alter_column_type("app", "t", "c", "bigint", using_sql="c::bigint"),
        "TYPE bigint USING c::bigint",
    ),
    "alter-expr": (
        lambda: D.alter_column_expression("app", "t", "c", "a + b"),
        "SET EXPRESSION AS (a + b)",
    ),
    "set-def": (lambda: D.set_column_default("app", "t", "c", "0"), "SET DEFAULT 0"),
    "drop-def": (lambda: D.drop_column_default("app", "t", "c"), "DROP DEFAULT"),
    "set-nn": (lambda: D.set_not_null("app", "t", "c"), "ALTER COLUMN c SET NOT NULL"),
    "set-nn-named": (
        lambda: D.set_not_null("app", "t", "c", constraint_name="nn_c", not_valid=True),
        "ADD CONSTRAINT nn_c NOT NULL c NOT VALID",
    ),
    "set-nn-nv": (
        lambda: D.set_not_null("app", "t", "c", not_valid=True),
        "ADD NOT NULL c NOT VALID",
    ),
    "drop-nn": (lambda: D.drop_not_null("app", "t", "c"), "DROP NOT NULL"),
    "add-pk": (lambda: D.add_primary_key("app", "t", "pk_t", ("id",)), "PRIMARY KEY (id)"),
    "add-tpk": (
        lambda: D.add_temporal_constraint("app", "t", "pk_t", ("id", "span"), is_pk=True),
        "PRIMARY KEY (id, span WITHOUT OVERLAPS)",
    ),
    "add-tuq": (
        lambda: D.add_temporal_constraint("app", "t", "uq_t", ("id", "span"), is_pk=False),
        "UNIQUE (id, span WITHOUT OVERLAPS)",
    ),
    "add-uq-idx": (
        lambda: D.add_unique("app", "t", "uq_t", ("a",), using_index="idx_u"),
        "UNIQUE USING INDEX idx_u",
    ),
    "add-uq-nnd": (
        lambda: D.add_unique("app", "t", "uq_t", ("a",), nulls_not_distinct=True),
        "UNIQUE NULLS NOT DISTINCT (a)",
    ),
    "add-ck-ne": (
        lambda: D.add_check("app", "t", "ck_a", "a > 0", not_valid=True, enforced=False),
        "CHECK (a > 0) NOT ENFORCED NOT VALID",
    ),
    "add-ck": (lambda: D.add_check("app", "t", "ck_a", "a > 0"), "CHECK (a > 0)"),
    "add-ex-wh": (
        lambda: D.add_exclude("app", "t", "ex_a", "GIST", (("a", "="),), where_sql="active"),
        "EXCLUDE USING gist (a WITH =) WHERE (active)",
    ),
    "add-ex": (
        lambda: D.add_exclude("app", "t", "ex_a", "GIST", (("a", "="),)),
        "EXCLUDE USING gist (a WITH =)",
    ),
    "drop-ck": (
        lambda: D.drop_constraint("app", "t", "ck_1", cascade=True),
        "DROP CONSTRAINT IF EXISTS ck_1 CASCADE",
    ),
    "rename-ck": (lambda: D.rename_constraint("app", "t", "a", "b"), "RENAME CONSTRAINT a TO b"),
    "validate-ck": (lambda: D.validate_constraint("app", "t", "ck_1"), "VALIDATE CONSTRAINT ck_1"),
    "enf-on": (
        lambda: D.alter_constraint_enforced("app", "t", "ck_1", enforced=True),
        "ALTER CONSTRAINT ck_1 ENFORCED",
    ),
    "enf-off": (
        lambda: D.alter_constraint_enforced("app", "t", "ck_1", enforced=False),
        "ALTER CONSTRAINT ck_1 NOT ENFORCED",
    ),
}

_ERROR_DDL_CASES: dict[str, tuple[_DdlBuilder, str]] = {
    "comment-empty": (lambda: D.comment_on_table("app", "t", ""), "empty SQL comment"),
    "comment-nul": (lambda: D.comment_on_table("app", "t", "bad\x00comment"), "NUL bytes"),
    "create-part-nobounds": (lambda: D.create_partition("app", "ev", "x"), "create_partition"),
    "attach-part-nobounds": (lambda: D.attach_partition("app", "ev", "x"), "attach_partition"),
    "policy-bad-cmd": (lambda: D.create_policy("app", "t", "p", cmd="TRUNCATE"), "policy command"),
    "role-public": (lambda: D.create_role("public"), "PUBLIC"),
    "grant-empty": (lambda: D.grant((), "TABLE", "app.t", "r1"), "must not be empty"),
    "grant-bad": (lambda: D.grant(("DROP",), "TABLE", "app.t", "r1"), "Invalid PostgreSQL"),
    "grant-sch-bad": (lambda: D.grant_schema("app", "r1", ("SELECT",)), "schema privilege"),
    "grant-seq-bad": (
        lambda: D.grant_schema_sequences("app", "r1", ("DELETE",)),
        "sequences privilege",
    ),
    "adp-kind": (
        lambda: D.alter_default_privileges("app", "r1", "FUNCTIONS", ("USAGE",)),
        "object_kind",
    ),
    "adp-empty": (lambda: D.alter_default_privileges("app", "r1", "TABLES", ()), "At least one"),
    "adp-seq": (
        lambda: D.alter_default_privileges("app", "r1", "SEQUENCES", ("INSERT",)),
        "sequences privilege",
    ),
}


@pytest.mark.parametrize(
    ("build", "expected"), _EXACT_DDL_CASES.values(), ids=list(_EXACT_DDL_CASES)
)
def test_ddl_exact_sql_emission(build: _DdlBuilder, expected: str) -> None:
    assert getattr(build(), "sql", None) == expected


def test_ddl_repack_full_requires_pg19() -> None:
    repack = D.repack_table("app", "t", concurrently=True, analyze=True, using_index="idx_t")
    assert repack.requires_pg19 is True
    assert repack.sql == "REPACK (CONCURRENTLY, ANALYZE) app.t USING INDEX idx_t"


@pytest.mark.parametrize(
    ("build", "snippets"), _CLAUSE_DDL_CASES.values(), ids=list(_CLAUSE_DDL_CASES)
)
def test_ddl_clause_emission(build: _DdlBuilder, snippets: str | tuple[str, ...]) -> None:
    sql = str(getattr(build(), "sql", ""))
    for snippet in (snippets,) if isinstance(snippets, str) else snippets:
        assert snippet in sql


@pytest.mark.parametrize(("build", "match"), _ERROR_DDL_CASES.values(), ids=list(_ERROR_DDL_CASES))
def test_ddl_validation_errors(build: _DdlBuilder, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        build()


def test_ddl_index_options_and_specs() -> None:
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
    for snippet in (
        "CREATE UNIQUE INDEX CONCURRENTLY uq_guest_email",
        "USING gin",
        "INCLUDE (name)",
        "NULLS NOT DISTINCT",
        "WITH (fastupdate = off)",
        "WHERE active = TRUE",
    ):
        assert snippet in idx_sql

    idx_spec_no_schema = ResolvedIndex(
        name="idx_plain",
        columns=("id",),
        unique=False,
        nulls_not_distinct=True,
        using="btree",
        where_sql=None,
        column_orders=("   ",),
    )
    plain_idx = D.create_index(idx_spec_no_schema, schema="app", table="t")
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
    assert "ON s1.t1 (id)" in D.create_index(idx_spec_with_schema).sql
    only_idx = D.create_index(idx_spec_with_schema, only=True)
    assert "ON ONLY s1.t1 (id)" in only_idx.sql


def test_ddl_fk_options_and_table_ir_builder() -> None:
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
    fk_sql = D.add_foreign_key("app", "t", fk_full).sql
    for snippet in (
        "PERIOD span",
        "ON DELETE SET NULL (p_id)",
        "DEFERRABLE INITIALLY DEFERRED",
        "NOT ENFORCED",
    ):
        assert snippet in fk_sql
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

    for tbl in (CollatedEntry, ScheduleSlot, ScheduleBooking, VectorDoc, InheritedPolicyChild):
        ddls = D.create_table_from_ir(tbl._to_ir_spec())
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
                cmd=pgd.enums.PolicyCmd.SELECT,
                permissive=True,
                roles=(),
                using_sql="TRUE",
                with_check_sql=None,
            ),
        ),
        append_only=True,
        partition_by=PartitionBy(strategy=PartitionStrategy.RANGE, columns=("g1",)),
    )
    rich_ddls = D.create_table_from_ir(rich_spec, if_not_exists=False)
    create_sql = rich_ddls[0].sql
    for snippet in (
        "CREATE UNLOGGED TABLE app.rich_t",
        "GENERATED ALWAYS AS (a || b) STORED",
        "CONSTRAINT nn_g1 NOT NULL",
        "NULLS NOT DISTINCT",
        "GENERATED ALWAYS AS IDENTITY",
        "GENERATED ALWAYS AS (1 + 1) VIRTUAL",
        "PRIMARY KEY (g1 WITHOUT OVERLAPS)",
        "NOT ENFORCED NOT VALID",
        "PARTITION BY RANGE (g1)",
    ):
        assert snippet in create_sql
    assert any("COMMENT ON TABLE app.rich_t" in d.sql for d in rich_ddls)
    assert any("COMMENT ON COLUMN app.rich_t.g1" in d.sql for d in rich_ddls)
    assert any("FORCE ROW LEVEL SECURITY" in d.sql for d in rich_ddls)
    assert any("CREATE OR REPLACE TRIGGER" in d.sql for d in rich_ddls)

    constraints_only = TableIrSpec(
        schema=None,
        name="c_only",
        columns=(),
        checks=(ResolvedCheck(name="ck_x", expr_sql="TRUE"),),
    )
    assert "CONSTRAINT ck_x CHECK (TRUE)" in D.create_table(constraints_only).sql
    empty_spec = TableIrSpec(
        schema=None, name="empty_t", columns=(), temp_mode=OnCommit.DELETE_ROWS
    )
    assert "ON COMMIT DELETE ROWS" in D.create_table(empty_spec).sql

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
        DoorEvent, [("door_event_2026", PartitionBounds.range(date(2026, 1, 1), date(2027, 1, 1)))]
    )
    assert len(ddls) == 1
    assert "PARTITION OF" in ddls[0].sql
    lock_batch = _helpers_mod.compile_lock_table_batch(
        [Guest], mode=TableLockMode.SHARE, nowait=True
    )
    assert len(lock_batch) == 1
