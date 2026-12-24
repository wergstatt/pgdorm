"""Live PostgreSQL integration tests for RBAC bootstrap, typed `role=`, and `pool.as_role()`."""

import importlib
import json
import uuid

import pytest

import pgdorm as pgd
from pgdorm.enums import JsonMode, PoolMode, Privilege
from pgdorm.runtime import ExplainOptions, ExplainPlan, RetryPolicy, TxOptions
from pgdorm.testing import TestDB, sql_coverage
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    AUDITOR_ROLE,
    CURRENT_TENANT,
    CURRENT_USER,
    AnalyticsMetric,
    Document,
    DocumentNote,
    DocumentUnforced,
    ItemKindType,
    Member,
    Workspace,
    WorkspaceUnforced,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


def _build_workspace_registry(*, extra_roles: tuple[pgd.Role, ...] = ()) -> pgd.Registry:
    return pgd.Registry(
        Workspace,
        WorkspaceUnforced,
        Member,
        Document,
        DocumentUnforced,
        AnalyticsMetric,
        ItemKindType,
        roles=(APP_ROLE, AUDITOR_ROLE, *extra_roles),
    )


async def test_create_all_bootstraps_rbac_rls_and_is_idempotent(pg_db: TestDB) -> None:
    fresh_role = pgd.Role(f"tenant_viewer_{uuid.uuid4().hex[:8]}").grant(
        pgd.Grant.table(AnalyticsMetric, privileges=(Privilege.SELECT,)),
        pgd.Grant.schema("analytics", include_sequences=False),
        pgd.Grant.sequences("analytics"),
    )
    registry = _build_workspace_registry(extra_roles=(fresh_role,))

    first_ddls = await pg_db.create_all(registry)
    assert f"CREATE ROLE {fresh_role.name} NOLOGIN NOBYPASSRLS" in first_ddls
    assert any(f"GRANT {fresh_role.name} TO" in s for s in first_ddls)
    assert "ALTER TABLE workspace.document\n  ENABLE ROW LEVEL SECURITY" in first_ddls
    assert "ALTER TABLE workspace.document\n  FORCE ROW LEVEL SECURITY" in first_ddls
    assert any("CREATE POLICY workspace_select ON workspace.document" in s for s in first_ddls)
    assert any("CREATE POLICY public_read ON workspace.document_unforced" in s for s in first_ddls)

    # Re-running create_all skips existing roles and policies (42710) cleanly.
    second_ddls = await pg_db.create_all(registry)
    assert not any(f"CREATE ROLE {fresh_role.name}" in s for s in second_ddls)
    assert not any("CREATE POLICY workspace_select" in s for s in second_ddls)
    assert "ALTER TABLE workspace.document\n  FORCE ROW LEVEL SECURITY" in second_ddls

    # Non-42710 DDL errors inside _exec_ddl_if_absent still propagate cleanly.
    boot = importlib.import_module("pgdorm.runtime._exec._rbac_bootstrap")
    rust_mod = importlib.import_module("pgdorm._pgdorm")
    bad_policy = rust_mod.RustCompiledDdl.create_policy(
        boot._PolicyDdlSpec(
            schema="workspace",
            table="nonexistent_table",
            name="bad_pol",
            using_sql="true",
            with_check_sql=None,
            cmd="SELECT",
            permissive=True,
            roles=(),
        )
    )
    with pytest.raises(pgd.PostgresError) as err_info:
        await boot._exec_ddl_if_absent(pg_db._rust, bad_policy)
    assert err_info.value.sqlstate == "42P01"
    # Existing role returns False (42710), fresh role returns True.
    assert (
        await boot._exec_ddl_if_absent(
            pg_db._rust, rust_mod.RustCompiledDdl.create_role(fresh_role.name)
        )
        is False
    )
    tmp_role_name = f"rbac_tmp_{uuid.uuid4().hex[:8]}"
    assert (
        await boot._exec_ddl_if_absent(
            pg_db._rust, rust_mod.RustCompiledDdl.create_role(tmp_role_name)
        )
        is True
    )
    ensured_role_name = f"rbac_ens_{uuid.uuid4().hex[:8]}"
    ensured_ddl = rust_mod.RustCompiledDdl.create_role(ensured_role_name)
    assert await boot.ensure_roles_exist(
        pg_db._rust,
        (rust_mod.RustCompiledDdl.create_role(fresh_role.name), ensured_ddl),
    ) == [ensured_ddl.sql]
    # Cover empty, role-only, and read-only table paths in prepare_rbac_bootstrap_ddls.
    pg_ns = importlib.import_module("pgdorm.migrate._catalog._pg_catalog").PgNamespace
    assert await boot.prepare_rbac_bootstrap_ddls(pg_db._rust, (pg_ns,), ()) == ()
    tmp_role_ddls = await boot.prepare_rbac_bootstrap_ddls(
        pg_db._rust, (pg_ns,), (pgd.Role(tmp_role_name),)
    )
    assert all("CREATE POLICY" not in d.sql for d in tmp_role_ddls)
    role_only_ddls = await boot.prepare_rbac_bootstrap_ddls(
        pg_db._rust, (Workspace, pg_ns), (pgd.Role(tmp_role_name),)
    )
    assert all("CREATE POLICY" not in d.sql for d in role_only_ddls)


async def test_create_all_bootstraps_rls_without_roles(pg_db: TestDB) -> None:
    ddls = await pg_db.create_all(DocumentUnforced)
    assert "ALTER TABLE workspace.document_unforced\n  ENABLE ROW LEVEL SECURITY" in ddls
    assert any("CREATE POLICY public_read ON workspace.document_unforced" in s for s in ddls)


async def test_as_role_enforces_rls_isolation_correlated_exists_and_1rtt(pg_db: TestDB) -> None:
    registry = _build_workspace_registry()
    await pg_db.create_all(registry)

    ws_a = await pg_db.insert(Workspace(slug="alpha"))
    ws_b = await pg_db.insert(Workspace(slug="beta"))
    await pg_db.insert(
        Member(
            workspace_id=ws_a.workspace_id,
            user_handle="alice",
            badge_code="A-1",
            role_tag="owner",
            email_lower="alice@alpha.test",
        )
    )
    await pg_db.insert(
        Member(
            workspace_id=ws_b.workspace_id,
            user_handle="bob",
            badge_code="B-1",
            role_tag="owner",
            email_lower="bob@beta.test",
        )
    )

    doc_a_priv = await pg_db.insert(
        Document(workspace_id=ws_a.workspace_id, is_public=False, title="Alpha Private")
    )
    doc_a_pub = await pg_db.insert(
        Document(workspace_id=ws_a.workspace_id, is_public=True, title="Alpha Public")
    )
    doc_b_priv = await pg_db.insert(
        Document(workspace_id=ws_b.workspace_id, is_public=False, title="Beta Private")
    )
    doc_b_pub = await pg_db.insert(
        Document(workspace_id=ws_b.workspace_id, is_public=True, title="Beta Public")
    )

    scoped_a = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws_a.workspace_id})
    scoped_ro = pg_db.read_only().as_role(
        APP_ROLE, local_settings={CURRENT_TENANT: ws_a.workspace_id}
    )

    # 1. Active role + 1-RTT read proof; root pool role remains reset ("none").
    async with scoped_a.trace() as tr_role:
        active_role = await scoped_a.scalar(pgd.func("current_setting", "role"))
    assert active_role == "app_user"
    assert tr_role.rtts == 1
    assert await pg_db.scalar(pgd.func("current_setting", "role")) == "none"

    # 2. Correlated EXISTS policy grants access to ws_a (alice) + public docs, hides ws_b private.
    async with scoped_ro.trace() as tr_read:
        visible = await scoped_ro.all(pgd.select(Document).order_by(Document.document_id.asc()))
    assert tr_read.rtts == 1
    assert [d.title for d in visible] == ["Alpha Private", "Alpha Public", "Beta Public"]
    assert doc_b_priv.document_id not in {d.document_id for d in visible}

    # Direct read shortcuts on ScopedReadPool & ScopedPool all run in 1 RTT.
    async with scoped_ro.trace() as tr_get:
        assert await scoped_ro.get(Document, doc_a_priv.document_id) == doc_a_priv
    assert tr_get.rtts == 1
    assert await scoped_ro.get(Document, doc_b_priv.document_id) is None
    assert await scoped_ro.exists(Document, doc_a_priv.document_id) is True
    assert await scoped_ro.exists(Document, doc_b_priv.document_id) is False
    assert (
        await scoped_ro.one(
            pgd.select(Document).where(Document.document_id == doc_a_pub.document_id)
        )
        == doc_a_pub
    )
    assert (
        await scoped_ro.one_or_none(
            pgd.select(Document).where(Document.document_id == doc_b_priv.document_id)
        )
        is None
    )
    assert await scoped_ro.scalars(
        pgd.select(Document).columns(Document.title).order_by(Document.document_id.asc())
    ) == ["Alpha Private", "Alpha Public", "Beta Public"]

    # JSON helpers including json_one_or_none (hit, miss, server mode, and ScopedPool).
    raw_all = await scoped_ro.json(pgd.select(Document).order_by(Document.document_id.asc()))
    assert [r["title"] for r in json.loads(raw_all)] == [
        "Alpha Private",
        "Alpha Public",
        "Beta Public",
    ]
    raw_one = await scoped_ro.json_one_or_none(
        pgd.select(Document).where(Document.document_id == doc_a_priv.document_id)
    )
    assert raw_one is not None
    assert json.loads(raw_one)["title"] == "Alpha Private"
    assert (
        await scoped_ro.json_one_or_none(
            pgd.select(Document).where(Document.document_id == doc_b_priv.document_id)
        )
        is None
    )
    raw_srv = await scoped_a.json_one_or_none(
        pgd.select(Document).where(Document.document_id == doc_a_pub.document_id),
        mode=JsonMode.SERVER,
    )
    assert raw_srv is not None
    assert json.loads(raw_srv)["title"] == "Alpha Public"

    # Streaming under ScopedReadPool (plain + sql_coverage on_open + unopened aclose).
    plain_streamed = [
        row.title
        async for batch in scoped_ro.stream(
            pgd.select(Document).order_by(Document.document_id.asc()),
            batch_size=2,
        )
        for row in batch
    ]
    assert plain_streamed == ["Alpha Private", "Alpha Public", "Beta Public"]
    with sql_coverage():
        streamed = [
            row.title
            async for batch in scoped_ro.stream(
                pgd.select(Document).order_by(Document.document_id.asc()),
                batch_size=2,
            )
            for row in batch
        ]
    assert streamed == ["Alpha Private", "Alpha Public", "Beta Public"]
    unopened_stream = scoped_ro.stream(pgd.select(Document))
    await unopened_stream.aclose()

    # ReadOnly enforcement on ScopedReadPool.
    with pytest.raises(pgd.ReadOnlyTransactionError) as ro_err:
        await scoped_ro.all(
            pgd.insert(Document)
            .values(Document(workspace_id=ws_a.workspace_id, is_public=True, title="NoWrite"))
            .returning(Document)  # ty: ignore[invalid-argument-type]
        )
    assert ro_err.value.sqlstate == "25006"

    # 3. 1-RTT writes on ScopedPool + strict cross-tenant write rejection (42501).
    async with scoped_a.trace() as tr_ins:
        created = await scoped_a.insert(
            Document(workspace_id=ws_a.workspace_id, is_public=False, title="Alpha New")
        )
    assert tr_ins.rtts == 1
    assert created.title == "Alpha New"

    with pytest.raises(pgd.InsufficientPrivilegeError) as rls_err:
        await scoped_a.insert(
            Document(workspace_id=ws_b.workspace_id, is_public=True, title="Cross Tenant")
        )
    assert rls_err.value.sqlstate == "42501"

    # Cross-tenant delete affects 0 rows; own-tenant delete runs in 1 RTT (with & without sql_cov).
    assert (
        await scoped_a.execute(
            pgd.delete(Document).where(Document.document_id == doc_b_pub.document_id)
        )
        == 0
    )
    async with scoped_a.trace() as tr_del:
        deleted_count = await scoped_a.execute(
            pgd.delete(Document).where(Document.document_id == created.document_id)
        )
    assert tr_del.rtts == 1
    assert deleted_count == 1
    with sql_coverage():
        assert (
            await scoped_a.execute(
                pgd.delete(Document).where(Document.document_id == doc_b_priv.document_id)
            )
            == 0
        )

    # insert_many and notify on ScopedPool in 1 RTT.
    async with scoped_a.trace() as tr_many:
        batch_docs = await scoped_a.insert_many(
            [
                Document(workspace_id=ws_a.workspace_id, is_public=True, title="Batch 1"),
                Document(workspace_id=ws_a.workspace_id, is_public=True, title="Batch 2"),
            ]
        )
    assert tr_many.rtts == 1
    assert [d.title for d in batch_docs] == ["Batch 1", "Batch 2"]
    await scoped_a.notify("workspace_events", "synced")

    # 4. 1-RTT scoped pipelines (read + write + empty + body error + flush error).
    async with scoped_ro.trace() as tr_rpipe, scoped_ro.pipeline() as rpipe:
        h_role = rpipe.scalar(pgd.func("current_setting", "role"))
        h_doc = rpipe.get(Document, doc_a_priv.document_id)
    assert tr_rpipe.rtts == 1
    assert h_role.scalar() == "app_user"
    assert h_doc.one() == doc_a_priv

    async with scoped_ro.trace() as tr_empty, scoped_ro.pipeline():
        pass
    assert tr_empty.rtts == 0

    async with scoped_a.trace() as tr_wpipe, scoped_a.pipeline() as wpipe:
        h_ins = wpipe.insert(
            Document(workspace_id=ws_a.workspace_id, is_public=False, title="Piped Alpha")
        )
        h_cnt = wpipe.scalar(pgd.select(Document).columns(pgd.count()))
    assert tr_wpipe.rtts == 1
    assert h_ins.one().title == "Piped Alpha"
    assert h_cnt.scalar() >= 4

    async def _abort_pipe_body() -> None:
        async with scoped_a.pipeline() as wpipe_abort:
            wpipe_abort.scalar(pgd.lit(1))
            raise ValueError("abort-scoped-pipe")

    with pytest.raises(ValueError, match="abort-scoped-pipe"):
        await _abort_pipe_body()

    with pytest.raises(pgd.InsufficientPrivilegeError) as pipe_rls_err:
        async with scoped_a.pipeline() as wpipe_rls:
            wpipe_rls.insert(
                Document(workspace_id=ws_b.workspace_id, is_public=True, title="Bad Pipe")
            )
    assert pipe_rls_err.value.sqlstate == "42501"

    # 5. Explicit role= transactions and scoped extra local_settings merging (1 RTT fused).
    async with (
        pg_db.trace() as tr_rtx_role,
        pg_db.read_transaction(
            TxOptions(local_settings={CURRENT_TENANT: ws_a.workspace_id}),
            role=APP_ROLE,
        ) as rtx,
        rtx.pipeline(commit=True) as p,
    ):
        h_r = p.scalar(pgd.func("current_setting", "role"))
        h_t = p.scalar(CURRENT_TENANT.current(missing_ok=False))
    assert tr_rtx_role.rtts == 1
    assert h_r.scalar() == "app_user"
    assert h_t.scalar() == ws_a.workspace_id

    async with (
        pg_db.trace() as tr_tx_role,
        pg_db.transaction(
            TxOptions(local_settings={CURRENT_TENANT: ws_a.workspace_id}),
            role=APP_ROLE,
        ) as tx,
        tx.pipeline(commit=True) as p,
    ):
        h_r2 = p.scalar(pgd.func("current_setting", "role"))
        h_ins2 = p.insert(
            Document(workspace_id=ws_a.workspace_id, is_public=False, title="Tx Role Doc")
        )
    assert tr_tx_role.rtts == 1
    assert h_r2.scalar() == "app_user"
    assert h_ins2.one().title == "Tx Role Doc"

    async with scoped_a.transaction(TxOptions(local_settings={CURRENT_USER: 77})) as stx:
        got_ctx = await stx.one(
            pgd.select_expr(
                pgd.func("current_setting", "role"),
                CURRENT_TENANT.current(missing_ok=False),
                CURRENT_USER.current(missing_ok=False),
            )
        )
        assert got_ctx == ("app_user", ws_a.workspace_id, 77)

    async with scoped_a.read_transaction(TxOptions(local_settings={CURRENT_USER: 88})) as srtx:
        got_ro_ctx = await srtx.one(
            pgd.select_expr(
                pgd.func("current_setting", "role"),
                CURRENT_TENANT.current(missing_ok=False),
                CURRENT_USER.current(missing_ok=False),
            )
        )
        assert got_ro_ctx == ("app_user", ws_a.workspace_id, 88)


async def test_as_role_and_create_all_work_in_transaction_pool_mode(pg_db: TestDB) -> None:
    pool = await pgd.Pool.connect(
        pg_db.dsn,
        max_size=1,
        pool_mode=PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        registry = _build_workspace_registry()
        await pool.create_all(registry)
        ws_a = await pool.insert(Workspace(slug="tx-alpha"))
        ws_b = await pool.insert(Workspace(slug="tx-beta"))
        await pool.insert(
            Member(
                workspace_id=ws_a.workspace_id,
                user_handle="alice",
                badge_code="TX-A",
                role_tag="owner",
                email_lower="alice@tx.test",
            )
        )
        await pool.insert(
            Document(workspace_id=ws_a.workspace_id, is_public=False, title="Tx Alpha Private")
        )
        await pool.insert(
            Document(workspace_id=ws_b.workspace_id, is_public=False, title="Tx Beta Private")
        )

        scoped_a = pool.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws_a.workspace_id})
        async with scoped_a.trace() as tr_r:
            docs = await scoped_a.all(pgd.select(Document))
        assert tr_r.rtts == 1
        assert [d.title for d in docs] == ["Tx Alpha Private"]

        async with scoped_a.trace() as tr_w:
            created = await scoped_a.insert(
                Document(workspace_id=ws_a.workspace_id, is_public=False, title="Tx Alpha Inserted")
            )
        assert tr_w.rtts == 1
        assert created.title == "Tx Alpha Inserted"

        with pytest.raises(pgd.InsufficientPrivilegeError) as exc_info:
            await scoped_a.insert(
                Document(workspace_id=ws_b.workspace_id, is_public=True, title="Tx Cross Tenant")
            )
        assert exc_info.value.sqlstate == "42501"

        # Single pooled connection resets role cleanly between transactions.
        assert await pool.scalar(pgd.func("current_setting", "role")) == "none"
    finally:
        await pool.close()


def _actual_rows(plan: ExplainPlan) -> int:
    return int(json.loads(plan.raw_json)[0]["Plan"]["Actual Rows"])


async def test_retry_transaction_role_parity_and_explain_in_tx_and_scoped_views(
    pg_db: TestDB,
) -> None:
    registry = _build_workspace_registry()
    await pg_db.create_all(registry)

    ws_a = await pg_db.insert(Workspace(slug="ex-alpha"))
    ws_b = await pg_db.insert(Workspace(slug="ex-beta"))
    await pg_db.insert(
        Member(
            workspace_id=ws_a.workspace_id,
            user_handle="alice",
            badge_code="EX-A",
            role_tag="owner",
            email_lower="alice@ex.test",
        )
    )
    await pg_db.insert(
        Document(workspace_id=ws_a.workspace_id, is_public=False, title="Explain Alpha")
    )
    await pg_db.insert(
        Document(workspace_id=ws_b.workspace_id, is_public=False, title="Explain Beta")
    )

    # Pool.retry_transaction forwards role= and local_settings= cleanly.
    async def _role_tx(tx: pgd.Transaction) -> tuple[str, list[str]]:
        active_role = await tx.scalar(pgd.func("current_setting", "role"))
        docs = await tx.all(pgd.select(Document))
        return str(active_role), [d.title for d in docs]

    seen_role, seen_titles = await pg_db.retry_transaction(
        _role_tx,
        retry=RetryPolicy(max_attempts=2),
        options=TxOptions(local_settings={CURRENT_TENANT: ws_a.workspace_id}),
        role=APP_ROLE,
    )
    assert seen_role == "app_user"
    assert seen_titles == ["Explain Alpha"]

    # Transaction.explain() and ReadTransaction.explain() run inside active role + local_settings,
    # roll back SET LOCAL enable_seqscan and DML ANALYZE side effects via savepoint.
    q_docs = pgd.select(Document)
    async with pg_db.transaction(
        TxOptions(local_settings={CURRENT_TENANT: ws_a.workspace_id}),
        role=APP_ROLE,
    ) as tx:
        plan_tx = await tx.explain(q_docs, ExplainOptions(analyze=True))
        assert _actual_rows(plan_tx) == 1
        assert await tx.scalar(pgd.func("current_setting", "enable_seqscan")) == "on"

        plan_gp = await tx.explain(q_docs, ExplainOptions(disable_seqscan=False, generic_plan=True))
        assert plan_gp.root.node_type

        dml_plan = await tx.explain(
            pgd.insert(Document)
            .values(Document(workspace_id=ws_a.workspace_id, is_public=False, title="Rolled Back"))
            .returning(Document),
            ExplainOptions(analyze=True),
        )
        assert _actual_rows(dml_plan) == 1
        assert [d.title for d in await tx.all(q_docs)] == ["Explain Alpha"]

    async with pg_db.read_transaction(
        TxOptions(local_settings={CURRENT_TENANT: ws_a.workspace_id}),
        role=APP_ROLE,
    ) as rtx:
        plan_rtx = await rtx.explain(q_docs, ExplainOptions(analyze=True))
        assert _actual_rows(plan_rtx) == 1

    # AUDITOR_ROLE lacks SELECT on workspace.document -> rtx.explain() enforces RBAC.
    async with pg_db.read_transaction(role=AUDITOR_ROLE) as aud_rtx:
        with pytest.raises(pgd.InsufficientPrivilegeError):
            await aud_rtx.explain(q_docs, ExplainOptions(analyze=True))

    # Pool.explain, ReadPool.explain, ScopedPool.explain, and ScopedReadPool.explain.
    pool_plan = await pg_db.explain(
        q_docs,
        ExplainOptions(
            role=APP_ROLE,
            local_settings={CURRENT_TENANT: ws_a.workspace_id},
            analyze=True,
        ),
    )
    assert _actual_rows(pool_plan) == 1

    ro_plan = await pg_db.read_only().explain(
        q_docs,
        ExplainOptions(
            role=APP_ROLE,
            local_settings={CURRENT_TENANT: ws_a.workspace_id},
            analyze=True,
        ),
    )
    assert _actual_rows(ro_plan) == 1

    scoped_rw = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws_a.workspace_id})
    scoped_ro = scoped_rw.read_only()
    assert _actual_rows(await scoped_rw.explain(q_docs, ExplainOptions(analyze=True))) == 1
    assert (
        _actual_rows(
            await scoped_rw.explain(
                q_docs, ExplainOptions(local_settings={CURRENT_USER: 5}, analyze=True)
            )
        )
        == 1
    )
    assert _actual_rows(await scoped_ro.explain(q_docs, ExplainOptions(analyze=True))) == 1
    assert await pg_db.scalar(pgd.func("current_setting", "role")) == "none"


async def test_policy_of_delegation_enforced_by_live_force_rls(pg_db: TestDB) -> None:
    registry = pgd.Registry(Workspace, Member, Document, DocumentNote, roles=(APP_ROLE,))
    await pg_db.create_all(registry)

    ws_a = await pg_db.insert(Workspace(slug="deleg-alpha"))
    ws_b = await pg_db.insert(Workspace(slug="deleg-beta"))
    await pg_db.insert(
        Member(
            workspace_id=ws_a.workspace_id,
            user_handle="alice",
            badge_code="DA-1",
            role_tag="owner",
            email_lower="alice@deleg-a.test",
        )
    )
    doc_a = await pg_db.insert(
        Document(workspace_id=ws_a.workspace_id, is_public=False, title="Alpha Doc")
    )
    doc_b_priv = await pg_db.insert(
        Document(workspace_id=ws_b.workspace_id, is_public=False, title="Beta Private Doc")
    )
    doc_b_pub = await pg_db.insert(
        Document(workspace_id=ws_b.workspace_id, is_public=True, title="Beta Public Doc")
    )
    await pg_db.insert(DocumentNote(document_id=doc_a.document_id, body="Alpha note"))
    await pg_db.insert(DocumentNote(document_id=doc_b_priv.document_id, body="Beta secret note"))
    await pg_db.insert(DocumentNote(document_id=doc_b_pub.document_id, body="Beta public note"))

    scoped_a = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws_a.workspace_id})

    # Delegated SELECT exposes notes on ws_a + public ws_b docs, hiding ws_b private notes.
    visible = await scoped_a.all(
        pgd.select(DocumentNote).order_by(DocumentNote.document_note_id.asc())
    )
    assert [n.body for n in visible] == ["Alpha note", "Beta public note"]

    # Delegated INSERT -> Document(UPDATE) allows inserting onto ws_a doc...
    created = await scoped_a.insert(DocumentNote(document_id=doc_a.document_id, body="Alice added"))
    assert created.body == "Alice added"

    # ...and blocks inserting onto ws_b doc (even a public one!) with SQLSTATE 42501.
    with pytest.raises(pgd.PostgresError) as exc_info:
        await scoped_a.insert(DocumentNote(document_id=doc_b_pub.document_id, body="Sneaky write"))
    assert exc_info.value.sqlstate == "42501"
