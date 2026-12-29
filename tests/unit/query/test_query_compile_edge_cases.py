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

D = _ddl_mod.CompiledDdl
CollationDdlOptions = _ddl_alter_mod.CollationDdlOptions
FkDdlOptions = _ddl_alter_mod.FkDdlOptions
FkAddTarget = _ddl_table_ops_mod.FkAddTarget

type _DdlBuilder = Callable[[], object]

_EXACT_DDL_CASES: list[tuple[str, _DdlBuilder, str]] = [
    ("create-db", lambda: D.create_database("app"), "CREATE DATABASE app"),
    (
        "create-db-tpl",
        lambda: D.create_database("app", template="tpl"),
        "CREATE DATABASE app TEMPLATE tpl",
    ),
    (
        "create-db-strategy",
        lambda: D.create_database("app", template="tpl", strategy="file_copy"),
        "CREATE DATABASE app TEMPLATE tpl STRATEGY = FILE_COPY",
    ),
    ("drop-db", lambda: D.drop_database("app"), "DROP DATABASE IF EXISTS app"),
    (
        "drop-db-force",
        lambda: D.drop_database("app", if_exists=False, force=True),
        "DROP DATABASE app WITH (FORCE)",
    ),
    (
        "create-ext",
        lambda: D.create_extension("vector"),
        "CREATE EXTENSION IF NOT EXISTS vector",
    ),
    (
        "create-ext-full",
        lambda: D.create_extension("vector", schema="ext", version="0.8.0", if_not_exists=False),
        "CREATE EXTENSION vector WITH SCHEMA ext VERSION '0.8.0'",
    ),
    ("drop-ext", lambda: D.drop_extension("vector"), "DROP EXTENSION IF EXISTS vector"),
    (
        "comment-schema",
        lambda: D.comment_on_schema("app", "sch doc"),
        "COMMENT ON SCHEMA app IS 'sch doc'",
    ),
    (
        "comment-index",
        lambda: D.comment_on_index("app", "idx", "idx doc"),
        "COMMENT ON INDEX app.idx IS 'idx doc'",
    ),
    (
        "comment-constraint",
        lambda: D.comment_on_constraint("app", "t", "ck_1", "ck doc"),
        "COMMENT ON CONSTRAINT ck_1 ON app.t IS 'ck doc'",
    ),
    (
        "create-role-full",
        lambda: D.create_role(
            "svc_user", login=True, inherit=False, bypassrls=True, in_roles=("parent_r",)
        ),
        "CREATE ROLE svc_user LOGIN NOINHERIT BYPASSRLS IN ROLE parent_r",
    ),
    ("drop-role", lambda: D.drop_role("r2"), "DROP ROLE IF EXISTS r2"),
    (
        "grant-table",
        lambda: D.grant(("SELECT", "INSERT"), "TABLE", "app.t", "PUBLIC"),
        "GRANT SELECT, INSERT ON TABLE app.t TO PUBLIC",
    ),
    (
        "reindex-table-conc",
        lambda: D.reindex_table("app", "t", concurrently=True),
        "REINDEX TABLE CONCURRENTLY app.t",
    ),
    (
        "attach-index-part",
        lambda: D.attach_index_partition("app", "p_idx", "app", "c_idx"),
        "ALTER INDEX app.p_idx ATTACH PARTITION app.c_idx",
    ),
]

_CLAUSE_DDL_CASES: list[tuple[str, _DdlBuilder, str | tuple[str, ...]]] = [
    (
        "coll-full",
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
    (
        "ao-fn-custom",
        lambda: D.create_append_only_function("app", message="no $pgdorm$ edit's"),
        ("$pgdorm_1$", "edit''s"),
    ),
    (
        "policy-restrictive",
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
        ("AS RESTRICTIVE FOR SELECT TO PUBLIC, app_reader", "USING (tenant_id = 1)"),
    ),
    (
        "policy-insert",
        lambda: D.create_policy(
            "app", "t", "p_spec", cmd="INSERT", roles=("writer",), with_check_sql="TRUE"
        ),
        "FOR INSERT TO writer WITH CHECK (TRUE)",
    ),
    (
        "add-ck-ne",
        lambda: D.add_check("app", "t", "ck_a", "a > 0", not_valid=True, enforced=False),
        "CHECK (a > 0) NOT ENFORCED NOT VALID",
    ),
]

_ERROR_DDL_CASES: list[tuple[str, _DdlBuilder, str]] = [
    ("attach-part-nobounds", lambda: D.attach_partition("app", "ev", "x"), "attach_partition"),
    ("policy-bad-cmd", lambda: D.create_policy("app", "t", "p", cmd="TRUNCATE"), "policy command"),
    ("grant-empty", lambda: D.grant((), "TABLE", "app.t", "r1"), "must not be empty"),
    ("grant-bad", lambda: D.grant(("DROP",), "TABLE", "app.t", "r1"), "Invalid PostgreSQL"),
    (
        "adp-empty",
        lambda: D.alter_default_privileges("app", "r1", "TABLES", ()),
        "At least one",
    ),
    (
        "adp-seq",
        lambda: D.alter_default_privileges("app", "r1", "SEQUENCES", ("INSERT",)),
        "sequences privilege",
    ),
    ("comment-empty", lambda: D.comment_on_table("app", "t", ""), "empty SQL comment"),
    ("comment-nul", lambda: D.comment_on_table("app", "t", "a\x00b"), "NUL bytes"),
]


@pytest.mark.parametrize(
    ("build", "expected"),
    [(b, e) for _, b, e in _EXACT_DDL_CASES],
    ids=[i for i, _, _ in _EXACT_DDL_CASES],
)
def test_ddl_exact_sql_emission(build: _DdlBuilder, expected: str) -> None:
    assert getattr(build(), "sql", None) == expected


@pytest.mark.parametrize(
    ("build", "snippets"),
    [(b, s) for _, b, s in _CLAUSE_DDL_CASES],
    ids=[i for i, _, _ in _CLAUSE_DDL_CASES],
)
def test_ddl_clause_emission(build: _DdlBuilder, snippets: str | tuple[str, ...]) -> None:
    sql = str(getattr(build(), "sql", ""))
    for snippet in (snippets,) if isinstance(snippets, str) else snippets:
        assert snippet in sql


@pytest.mark.parametrize(
    ("build", "match"),
    [(b, m) for _, b, m in _ERROR_DDL_CASES],
    ids=[i for i, _, _ in _ERROR_DDL_CASES],
)
def test_ddl_validation_errors(build: _DdlBuilder, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        build()


def test_ddl_repack_index_and_fk_options() -> None:
    repack = D.repack_table("app", "t", concurrently=True, analyze=True, using_index="idx_t")
    assert repack.requires_pg19 is True
    assert repack.sql == "REPACK (CONCURRENTLY, ANALYZE) app.t USING INDEX idx_t"
    with pytest.raises(QueryBuildError, match="strategy"):
        D.create_database("app", strategy="bad")  # ty: ignore[invalid-argument-type]

    idx_spec = SimpleNamespace(
        name="uq_guest_email",
        columns=("title", "email"),
        unique=True,
        nulls_not_distinct=True,
        using="gin",
        where_sql="active = TRUE",
        column_orders=("ASC", "DESC NULLS LAST"),
        opclasses=("gin_trgm_ops", None),
        exprs=(None, "lower(email)"),
        include=("name",),
        storage_params=(("fastupdate", "off"),),
        schema="app",
        table="guest",
        concurrently=True,
    )
    idx_sql = D.create_index(idx_spec, if_not_exists=False).sql
    for snippet in (
        "CREATE UNIQUE INDEX CONCURRENTLY",
        "USING gin",
        "INCLUDE (name)",
        "NULLS NOT DISTINCT",
        "WITH (fastupdate = off)",
        "WHERE active = TRUE",
    ):
        assert snippet in idx_sql

    plain_idx = D.create_index(
        ResolvedIndex(
            name="idx_plain",
            columns=("id",),
            unique=False,
            nulls_not_distinct=True,
            using="btree",
            column_orders=("   ",),
        ),
        schema="app",
        table="t",
    )
    assert "NULLS NOT DISTINCT" not in plain_idx.sql
    assert "ON app.t (id)" in plain_idx.sql

    idx_with_schema = SimpleNamespace(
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
    assert "ON ONLY s1.t1 (id)" in D.create_index(idx_with_schema, only=True).sql

    fk_sql = D.add_foreign_key(
        "app",
        "t",
        FkAddTarget(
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
        ),
    ).sql
    assert all(
        s in fk_sql
        for s in (
            "PERIOD span",
            "ON DELETE SET NULL (p_id)",
            "DEFERRABLE INITIALLY DEFERRED",
            "NOT ENFORCED",
        )
    )
    assert fk_sql.endswith("NOT VALID")
    assert "ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE" in _ddl_alter_mod.sql_fk_constraint(
        "fk2",
        ("p_id",),
        None,
        "parent",
        ("id",),
        options=FkDdlOptions(on_delete="CASCADE", deferrable=True, initially_deferred=False),
    )
    assert "ON DELETE" not in _ddl_alter_mod.sql_fk_constraint(
        "fk3", ("p_id",), None, "parent", ("id",), options=FkDdlOptions(on_delete="NO ACTION")
    )
    assert _ddl_alter_mod._format_fk_cols((), period=True) == ""


def test_ddl_table_ir_builder() -> None:
    for tbl in (CollatedEntry, ScheduleSlot, ScheduleBooking, VectorDoc, InheritedPolicyChild):
        ddls = D.create_table_from_ir(tbl._to_ir_spec())
        assert ddls
        assert ddls[0].sql.startswith("CREATE TABLE")

    rich_spec = TableIrSpec(
        schema="app",
        name="rich_t",
        unlogged=True,
        columns=(
            ColumnIrSpec(
                name="g1",
                pg_type="text",
                nullable=False,
                not_null_name="nn_g1",
                unique=True,
                nulls_not_distinct=True,
                generated_expr_sql="a || b",
                generated_mode=GeneratedMode.STORED,
                comment="gen col",
            ),
            ColumnIrSpec(
                name="g2",
                pg_type="int4",
                nullable=True,
                generated_expr_sql="1 + 1",
                generated_mode=GeneratedMode.VIRTUAL,
                identity=True,
                identity_always=True,
            ),
            ColumnIrSpec(name="c3", pg_type="", nullable=True, default_sql="0"),
        ),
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
            ResolvedCheck(name="", expr_sql="g2 < 10"),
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
        "VIRTUAL",
        "PRIMARY KEY (g1 WITHOUT OVERLAPS)",
        "NOT ENFORCED NOT VALID",
        "PARTITION BY RANGE (g1)",
    ):
        assert snippet in create_sql
    assert any("COMMENT ON TABLE app.rich_t" in d.sql for d in rich_ddls)
    assert any("COMMENT ON COLUMN app.rich_t.g1" in d.sql for d in rich_ddls)
    assert any("FORCE ROW LEVEL SECURITY" in d.sql for d in rich_ddls)
    assert any("CREATE OR REPLACE TRIGGER" in d.sql for d in rich_ddls)
    assert (
        "CONSTRAINT ck_x CHECK (TRUE)"
        in D.create_table(
            TableIrSpec(
                schema=None,
                name="c_only",
                columns=(),
                checks=(ResolvedCheck(name="ck_x", expr_sql="TRUE"),),
            )
        ).sql
    )
    assert (
        "ON COMMIT DELETE ROWS"
        in D.create_table(
            TableIrSpec(schema=None, name="empty_t", columns=(), temp_mode=OnCommit.DELETE_ROWS)
        ).sql
    )
    assert "CONSTRAINT uq__t__code__abc123 UNIQUE" in _ddl_table_mod.format_column_def(
        ColumnIrSpec(
            name="code",
            pg_type="text",
            nullable=False,
            unique=True,
            unique_name="uq__t__code__abc123",
        ),
        table_name="t",
    )
    assert _ddl_table_mod.format_column_def(
        ColumnIrSpec(name="slug", pg_type="text", nullable=False, unique=True), table_name=""
    ).endswith("UNIQUE")


def test_policy_subquery_and_partition_helpers() -> None:
    with pytest.raises(TypeError, match="expects a Select query"):
        _policy_mod.compile_policy_subquery("not a select")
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
    sql, checks = _policy_mod.compile_policy_subquery(q)
    assert "SELECT 1" in sql
    assert len(checks) == 1
    assert checks[0].is_correlated
    assert checks[0].filtered_cols == ("primary_guest_id", "booking_id")
    assert _policy_mod.compile_policy_subquery(pgd.select_expr(pgd.lit(1)))[1] == ()
    out_cols: list[ColNode] = []
    _policy_mod._collect_col_nodes((None, 1, "x", [Guest.guest_id], object()), out_cols)
    assert len(out_cols) == 1

    with pytest.raises(TypeError, match="PoolMode enum"):
        _helpers_mod.compile_stage_batch(StageGuestFeed, [], pool_mode="direct")  # ty: ignore[invalid-argument-type]
    assert _helpers_mod.resolve_partition_target("custom.part_a", "public") == ("custom", "part_a")
    assert _helpers_mod.resolve_partition_target(DoorEvent, "public")[1] == "door_event"
    with pytest.raises(QueryBuildError, match="Invalid partition target"):
        _helpers_mod.resolve_partition_target("   ", "public")
    with pytest.raises(QueryBuildError, match="PartitionBounds"):
        _helpers_mod.compile_attach_partition(DoorEvent, "door_event_p1", bounds="bad")  # ty: ignore[invalid-argument-type]
    d1 = _helpers_mod.compile_detach_partition(DoorEvent, "door_event_p1", concurrently=True)
    assert "DETACH PARTITION" in d1.sql
    assert "CONCURRENTLY" in d1.sql
    with pytest.raises(ValueError, match="cannot combine concurrently=True and finalize=True"):
        _helpers_mod.compile_detach_partition(
            DoorEvent, "door_event_p1", concurrently=True, finalize=True
        )
    assert (
        "PARTITION OF"
        in _helpers_mod.compile_create_partition(
            DoorEvent,
            name="door_event_2026",
            bounds=PartitionBounds.range(date(2026, 1, 1), date(2027, 1, 1)),
        ).sql
    )
    assert (
        len(_helpers_mod.compile_lock_table_batch([Guest], mode=TableLockMode.SHARE, nowait=True))
        == 1
    )


def test_nested_set_op_parenthesization_and_arm_limits() -> None:
    """Nested set-op arms receive parens whenever precedence, right-nesting, or clauses require."""
    a = pgd.select(Guest).columns(Guest.guest_id).where(Guest.guest_id == 1)
    b = pgd.select(Guest).columns(Guest.guest_id).where(Guest.guest_id == 2)
    c = pgd.select(Guest).columns(Guest.guest_id).where(Guest.guest_id == 3)

    # Flat left-associated same-precedence chain keeps clean unparenthesized SQL.
    flat = pgd.compile(pgd.union(pgd.union(a, b), c)).sql
    assert "\n(\n" not in flat
    assert not flat.startswith("(")

    # Right-nested set-op arms are always parenthesized.
    exc_r = pgd.compile(pgd.except_(a, pgd.except_(b, c))).sql
    assert "EXCEPT\n(SELECT" in exc_r
    assert exc_r.endswith(")")

    # Lower-precedence left arm under INTERSECT is parenthesized.
    inter_l = pgd.compile(pgd.intersect(pgd.union(a, b), c)).sql
    assert inter_l.startswith("(SELECT")
    assert ")\nINTERSECT\nSELECT" in inter_l

    # ORDER BY / LIMIT / OFFSET on either arm is parenthesized.
    lim_l = pgd.compile(pgd.union_all(a.order_by(Guest.guest_id).limit(1), b)).sql
    assert lim_l.startswith("(SELECT")
    assert "LIMIT $2)\nUNION ALL\nSELECT" in lim_l
    lim_r = pgd.compile(pgd.union_all(a, b.order_by(Guest.guest_id).limit(1))).sql
    assert "UNION ALL\n(SELECT" in lim_r
    assert lim_r.endswith("LIMIT $3)")

    # WithQuery inside a SetOp arm is parenthesized.
    cte_a = pgd.cte("cte_a", a)
    wq = pgd.with_(cte_a, query=pgd.select(cte_a).columns(cte_a.col("guest_id", int)))
    w_sql = pgd.compile(pgd.union(wq, b)).sql
    assert "(WITH cte_a AS" in w_sql
    assert ")\nUNION\nSELECT" in w_sql
