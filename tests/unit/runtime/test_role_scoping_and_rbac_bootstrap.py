"""Unit tests for typed transaction `role=`, scoped pool views, and RBAC bootstrap planning."""

import importlib
from types import SimpleNamespace

import pytest

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.enums import PoolMode, Privilege
from pgdorm.runtime import ExplainOptions, TxOptions
from tests.test_support.dorm import READ_ONLY_TABLES, StageGuestFeed
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    APP_ROLE_GRANTS,
    AUDITOR_ROLE,
    AUDITOR_ROLE_GRANTS,
    CURRENT_TENANT,
    CURRENT_USER,
    AnalyticsMetric,
    Document,
    DocumentUnforced,
    Member,
    Workspace,
    WorkspaceUnforced,
)
from tests.test_support.wire_stubs import FakeEngine

pytestmark = pytest.mark.unit


def test_prepare_tx_settings_role_validation_and_ordering() -> None:
    tx_mod = importlib.import_module("pgdorm.runtime._exec._tx_settings")
    prepare = tx_mod.prepare_tx_settings

    assert prepare(None) is None
    assert prepare({}) is None

    plain = prepare({CURRENT_TENANT: 7, "statement_timeout": "2s"})
    assert plain is not None
    assert list(plain.items()) == [("app.tenant_id", "7"), ("statement_timeout", "2s")]

    role_only = prepare(None, role=APP_ROLE)
    assert role_only is not None
    assert list(role_only.items()) == [("role", "app_user")]

    combined = prepare({CURRENT_TENANT: 42, "app.trace": "ok"}, role=APP_ROLE)
    assert combined is not None
    assert list(combined.items()) == [
        ("role", "app_user"),
        ("app.tenant_id", "42"),
        ("app.trace", "ok"),
    ]

    with pytest.raises(TypeError, match=r"role must be a pg\.Role instance.*pg\.Role\(\.\.\.\)"):
        prepare(None, role="app_user")

    with pytest.raises(ValueError, match="Cannot pass 'role' in local_settings"):
        prepare({"role": "other_role"})

    with pytest.raises(ValueError, match="Cannot combine role="):
        prepare({"role": "other_role"}, role=APP_ROLE)

    role_setting = pgd.setting("ROLE", str)
    with pytest.raises(ValueError, match="Cannot combine role="):
        prepare({role_setting: "other_role"}, role=APP_ROLE)


def _stub_pool[P](
    pool_cls: type[P],
    rust_handle: object,
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
    owns_pool: bool = True,
) -> P:
    inst = pool_cls.__new__(pool_cls)
    inst._engine = rust_handle  # ty: ignore[missing-attribute]
    inst._search_path = search_path  # ty: ignore[missing-attribute]
    inst._pool_mode = pool_mode  # ty: ignore[missing-attribute]
    inst._owns_pool = owns_pool  # ty: ignore[missing-attribute]
    return inst


def test_scoped_pool_views_slots_settings_and_escalation_guardrails() -> None:
    pool_mod = importlib.import_module("pgdorm.runtime._pool._pool")
    read_pool_mod = importlib.import_module("pgdorm.runtime._pool._read_pool")
    tx_mod = importlib.import_module("pgdorm.runtime._exec._tx")

    raw_pool = _stub_pool(
        pool_mod.Pool,
        FakeEngine(pool_mode=PoolMode.TRANSACTION, search_path_sql="workspace"),
        search_path="workspace",
        pool_mode=PoolMode.TRANSACTION,
    )
    raw_ro = _stub_pool(
        read_pool_mod.ReadPool,
        FakeEngine(pool_mode=PoolMode.DIRECT, search_path_sql="workspace"),
        search_path="workspace",
        pool_mode=PoolMode.DIRECT,
        owns_pool=False,
    )

    scoped_rw = raw_pool.as_role(APP_ROLE, local_settings={CURRENT_TENANT: 11})
    scoped_ro = raw_ro.as_role(AUDITOR_ROLE)
    narrowed_ro = scoped_rw.read_only()

    assert isinstance(scoped_rw, pgd.ScopedPool)
    assert isinstance(scoped_rw, pgd.ScopedReadPool)
    assert isinstance(scoped_ro, pgd.ScopedReadPool)
    assert not isinstance(scoped_ro, pgd.ScopedPool)
    assert isinstance(narrowed_ro, pgd.ScopedReadPool)
    assert not isinstance(narrowed_ro, pgd.ScopedPool)

    # Zero-cost slotted wrappers have no per-instance __dict__.
    assert not hasattr(scoped_rw, "__dict__")
    assert not hasattr(scoped_ro, "__dict__")

    assert scoped_rw.role == APP_ROLE
    assert scoped_rw.pool_mode is PoolMode.TRANSACTION
    assert scoped_rw.local_settings == frozendict({"role": "app_user", "app.tenant_id": "11"})
    assert narrowed_ro.role == APP_ROLE
    assert narrowed_ro.local_settings == scoped_rw.local_settings
    assert narrowed_ro.pool_mode is PoolMode.TRANSACTION
    assert scoped_ro.local_settings == frozendict({"role": "app_auditor"})

    with pytest.raises(TypeError, match=r"pg\.Role"):
        raw_pool.as_role("app_user")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="Cannot combine role="):
        raw_pool.as_role(APP_ROLE, local_settings={"role": "postgres"})

    # Merging extra local_settings keeps role first and overrides non-role keys cleanly.
    merge = importlib.import_module("pgdorm.runtime._exec._tx_settings").merge_scoped_settings
    base = scoped_rw._base_settings
    assert merge(base, None).items() == base
    assert merge(base, {}).items() == base
    merged = merge(base, {CURRENT_TENANT: 22, CURRENT_USER: 9})
    assert merged.items() == (
        ("role", "app_user"),
        ("app.tenant_id", "22"),
        ("app.user_id", "9"),
    )

    # Role escalation/override is forbidden on both ScopedReadPool and ScopedPool.
    for bad_extra in ({"role": "postgres"}, {"ROLE": "postgres"}, {pgd.setting("role", str): "x"}):
        with pytest.raises(ValueError, match="Cannot override 'role'"):
            scoped_ro.read_transaction(TxOptions(local_settings=bad_extra))
        with pytest.raises(ValueError, match="Cannot override 'role'"):
            scoped_rw.transaction(TxOptions(local_settings=bad_extra))
    with pytest.raises(ValueError, match="Cannot override 'role'"):
        scoped_ro.read_transaction(TxOptions(role=AUDITOR_ROLE))
    with pytest.raises(ValueError, match="Cannot override 'role'"):
        scoped_rw.transaction(TxOptions(role=AUDITOR_ROLE))

    # Valid transaction contexts carry the merged local settings with role first.
    tx_ctx = scoped_rw.transaction(TxOptions(local_settings={CURRENT_USER: 5}))
    assert isinstance(tx_ctx, tx_mod._TxContext)
    assert tx_ctx._local_settings == [
        ("role", "app_user"),
        ("app.tenant_id", "11"),
        ("app.user_id", "5"),
    ]
    rtx_ctx = scoped_ro.read_transaction(TxOptions(local_settings={CURRENT_USER: 8}))
    assert isinstance(rtx_ctx, tx_mod._TxContext)
    assert rtx_ctx._local_settings == [("role", "app_auditor"), ("app.user_id", "8")]

    # Direct Pool.transaction(role=...) and ReadPool.read_transaction(role=...) validate too.
    direct_tx = raw_pool.transaction(TxOptions(local_settings={CURRENT_TENANT: 3}), role=APP_ROLE)
    assert isinstance(direct_tx, tx_mod._TxContext)
    assert direct_tx._local_settings == [("role", "app_user"), ("app.tenant_id", "3")]
    direct_rtx = raw_ro.read_transaction(
        TxOptions(local_settings={CURRENT_TENANT: 4}), role=AUDITOR_ROLE
    )
    assert isinstance(direct_rtx, tx_mod._TxContext)
    assert direct_rtx._local_settings == [("role", "app_auditor"), ("app.tenant_id", "4")]
    with pytest.raises(ValueError, match="both inside TxOptions"):
        raw_pool.transaction(TxOptions(role=APP_ROLE), role=AUDITOR_ROLE)
    with pytest.raises(TypeError, match="TxOptions instance"):
        raw_pool.transaction("bad")  # ty: ignore[invalid-argument-type]


def test_rbac_bootstrap_role_extraction_and_ddl_planning() -> None:
    boot = importlib.import_module("pgdorm.runtime._exec._rbac_bootstrap")

    reg_a = pgd.Registry(Workspace, Member, Document, roles={APP_ROLE: APP_ROLE_GRANTS})
    reg_b = pgd.Registry(
        Workspace,
        AnalyticsMetric,
        roles={APP_ROLE: APP_ROLE_GRANTS, AUDITOR_ROLE: AUDITOR_ROLE_GRANTS},
    ).freeze()
    extracted = boot.extract_registry_roles((Member, reg_a, reg_b))
    assert dict(extracted) == {APP_ROLE: APP_ROLE_GRANTS, AUDITOR_ROLE: AUDITOR_ROLE_GRANTS}

    reg_conflict = pgd.Registry(AnalyticsMetric, roles={APP_ROLE: (pgd.Grant.schema("analytics"),)})
    with pytest.raises(pgd.errors.SchemaLintError, match="Conflicting grants"):
        boot.extract_registry_roles((reg_a, reg_conflict))

    conflicting_settings_role = pgd.Role(APP_ROLE.name, required_settings=(CURRENT_TENANT,))
    reg_conflict_settings = pgd.Registry(
        AnalyticsMetric, roles={conflicting_settings_role: APP_ROLE_GRANTS}
    )
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        boot.extract_registry_roles((reg_a, reg_conflict_settings))

    assert boot.needs_rbac_bootstrap((Member, AnalyticsMetric), {}) is False
    assert boot.needs_rbac_bootstrap((Member,), {APP_ROLE: APP_ROLE_GRANTS}) is True
    assert boot.needs_rbac_bootstrap((Workspace,), {}) is True
    assert boot.needs_rbac_bootstrap((DocumentUnforced,), {}) is True

    # Exercise every GrantKind + boolean option + deduplication + temp/read_only skipping.
    full_role = pgd.Role("app_full")
    full_grants = (
        pgd.Grant.schema("workspace", include_sequences=True),
        pgd.Grant.schema("analytics", include_sequences=False),
        pgd.Grant.table(AnalyticsMetric, privileges=(Privilege.SELECT,)),
        pgd.Grant.tables(
            "workspace",
            include_schema=True,
            include_sequences=True,
            default_privileges=True,
        ),
        pgd.Grant.tables(
            "analytics",
            privileges=(Privilege.SELECT,),
            include_schema=False,
            include_sequences=False,
            default_privileges=True,
        ),
        pgd.Grant.tables(
            "empty_schema",
            include_schema=False,
            include_sequences=False,
            default_privileges=False,
        ),
        pgd.Grant.sequences("analytics"),
    )

    read_only_tbl = READ_ONLY_TABLES[0]
    plan = boot.plan_rbac_bootstrap_ddls(
        (
            Workspace,
            WorkspaceUnforced,
            Member,
            Document,
            DocumentUnforced,
            AnalyticsMetric,
            StageGuestFeed,
            read_only_tbl,
        ),
        {full_role: full_grants},
        current_user="postgres",
    )

    role_sqls = [d.sql for d in plan.role_ddls]
    assert role_sqls == ["CREATE ROLE app_full NOLOGIN NOBYPASSRLS"]

    grant_rls_sqls = [d.sql for d in plan.grant_and_rls_ddls]
    assert grant_rls_sqls[0] == "GRANT app_full TO postgres"
    assert "GRANT USAGE ON SCHEMA workspace TO app_full" in grant_rls_sqls
    # Duplicate USAGE on workspace from Grant.schema + Grant.tables is deduplicated.
    assert grant_rls_sqls.count("GRANT USAGE ON SCHEMA workspace TO app_full") == 1
    assert "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA workspace TO app_full" in grant_rls_sqls
    assert "GRANT SELECT ON TABLE analytics.analytics_metric TO app_full" in grant_rls_sqls
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE workspace.document TO app_full" in (
        grant_rls_sqls
    )
    assert (
        "ALTER DEFAULT PRIVILEGES IN SCHEMA workspace "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_full"
    ) in grant_rls_sqls
    assert (
        "ALTER DEFAULT PRIVILEGES IN SCHEMA workspace GRANT USAGE, SELECT ON SEQUENCES TO app_full"
    ) in grant_rls_sqls
    assert (
        "ALTER DEFAULT PRIVILEGES IN SCHEMA analytics GRANT SELECT ON TABLES TO app_full"
        in grant_rls_sqls
    )
    assert (
        "ALTER DEFAULT PRIVILEGES IN SCHEMA analytics GRANT USAGE, SELECT ON SEQUENCES TO app_full"
    ) not in grant_rls_sqls
    assert "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA analytics TO app_full" in grant_rls_sqls
    # Temp and read_only tables are excluded from grants and RLS.
    assert not any("stage_guest_feed" in sql for sql in grant_rls_sqls)
    assert not any(read_only_tbl.__pg_table__ in sql for sql in grant_rls_sqls)
    # Forced vs unforced RLS tables.
    assert "ALTER TABLE workspace.workspace\n  ENABLE ROW LEVEL SECURITY" in grant_rls_sqls
    assert "ALTER TABLE workspace.workspace\n  FORCE ROW LEVEL SECURITY" in grant_rls_sqls
    assert "ALTER TABLE workspace.workspace_unforced\n  ENABLE ROW LEVEL SECURITY" in grant_rls_sqls
    assert (
        "ALTER TABLE workspace.workspace_unforced\n  FORCE ROW LEVEL SECURITY" not in grant_rls_sqls
    )
    assert "ALTER TABLE workspace.document\n  ENABLE ROW LEVEL SECURITY" in grant_rls_sqls
    assert "ALTER TABLE workspace.document\n  FORCE ROW LEVEL SECURITY" in grant_rls_sqls
    assert "ALTER TABLE workspace.document_unforced\n  ENABLE ROW LEVEL SECURITY" in grant_rls_sqls
    assert (
        "ALTER TABLE workspace.document_unforced\n  FORCE ROW LEVEL SECURITY" not in grant_rls_sqls
    )

    policy_sqls = [d.sql for d in plan.policy_ddls]
    assert len(policy_sqls) == 7
    assert any(
        sql.startswith("CREATE POLICY workspace_select ON workspace.document FOR SELECT")
        for sql in policy_sqls
    )
    assert any(
        sql.startswith(
            "CREATE POLICY workspace_restrictive ON workspace.document AS RESTRICTIVE FOR UPDATE"
        )
        for sql in policy_sqls
    )
    assert any(
        sql.startswith("CREATE POLICY public_read ON workspace.document_unforced FOR SELECT")
        for sql in policy_sqls
    )

    # Without current_user, role membership GRANT is omitted.
    plan_no_user = boot.plan_rbac_bootstrap_ddls(
        (Workspace,), {AUDITOR_ROLE: AUDITOR_ROLE_GRANTS}, current_user=None
    )
    assert not any("GRANT app_auditor TO" in d.sql for d in plan_no_user.grant_and_rls_ddls)


async def test_create_all_rejects_undeclared_policy_role_before_io() -> None:
    pool_mod = importlib.import_module("pgdorm.runtime._pool._pool")
    tx_mod = importlib.import_module("pgdorm.runtime._exec._tx")
    raw_pool = _stub_pool(
        pool_mod.Pool,
        SimpleNamespace(pool_mode=PoolMode.DIRECT),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(pgd.errors.SchemaLintError, match="targets undeclared role 'app_user'"):
        await raw_pool.create_all(Workspace, Member, Document)

    # Scoped and transaction explain() fail fast on invalid option combinations & role override.
    scoped_rw = raw_pool.as_role(APP_ROLE, local_settings={CURRENT_TENANT: 1})
    scoped_ro = scoped_rw.read_only()
    with pytest.raises(ValueError, match="cannot combine generic_plan=True with analyze=True"):
        ExplainOptions(generic_plan=True, analyze=True)
    with pytest.raises(TypeError, match="ExplainOptions instance"):
        await raw_pool.explain(pgd.select(Document), "bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="ExplainOptions instance"):
        await scoped_rw.explain(pgd.select(Document), "bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="ExplainOptions instance"):
        await scoped_ro.explain(pgd.select(Document), "bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="Cannot override 'role'"):
        await scoped_rw.explain(pgd.select(Document), ExplainOptions(role=AUDITOR_ROLE))
    with pytest.raises(ValueError, match="Cannot override 'role'"):
        await scoped_rw.explain(
            pgd.select(Document), ExplainOptions(local_settings={"role": "postgres"})
        )

    rtx = tx_mod.ReadTransaction(
        object(),  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(TypeError, match="ExplainOptions instance"):
        await rtx.explain(pgd.select(Document), "bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="inherits the active transaction"):
        await rtx.explain(pgd.select(Document), ExplainOptions(role=APP_ROLE))
    with pytest.raises(ValueError, match="inherits the active transaction"):
        await rtx.explain(pgd.select(Document), ExplainOptions(local_settings={"app.x": "1"}))


def test_is_role_exists_race_detection() -> None:
    boot = importlib.import_module("pgdorm.runtime._exec._rbac_bootstrap")
    is_race = boot.is_role_exists_race

    class _FakeErr(pgd.errors.PostgresError):
        def __init__(
            self,
            sqlstate: str,
            message: str,
            *,
            constraint_name: str | None = None,
            sql: str | None = None,
        ) -> None:
            self.sqlstate = sqlstate
            self.message = message
            self.constraint_name = constraint_name
            self.sql = sql

    role_sql = "CREATE ROLE app_user NOLOGIN NOBYPASSRLS"
    assert is_race(_FakeErr("23505", "dup", constraint_name="pg_authid_rolname_index")) is True
    assert is_race(_FakeErr("23505", 'duplicate key "pg_authid_rolname_index"')) is True
    assert is_race(_FakeErr("23505", "dup", constraint_name="uq_guest_email")) is False
    assert is_race(_FakeErr("42710", 'role "app_user" already exists')) is True
    assert is_race(_FakeErr("42710", "dup", sql=role_sql), role_sqls={role_sql}) is True
    assert (
        is_race(_FakeErr("42710", "dup", sql="CREATE POLICY p ON t"), role_sqls={role_sql}) is False
    )
    assert (
        is_race(_FakeErr("42710", 'role "app_user" already exists', sql=None), role_sqls={role_sql})
        is True
    )
    assert (
        is_race(_FakeErr("42710", 'policy "p" already exists', sql=""), role_sqls={role_sql})
        is False
    )
    assert is_race(_FakeErr("42501", "permission denied")) is False
