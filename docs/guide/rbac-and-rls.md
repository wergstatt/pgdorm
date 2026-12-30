# Declarative RBAC & Row-Level Security

Declare PostgreSQL capability roles, least-privilege grants, and Row-Level Security (RLS) policies right next to your `pgd.Table` models — then enforce them in **1 RTT** with PgBouncer-safe `pool.as_role(...)` and zero raw SQL or `psql` bootstrap scripts.

*Prefer a story walkthrough of multi-tenant RLS basics? See [Chapter 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) in **The Elephant Dormitory**.*

---

## 1. Declarative Capability Roles & Grants (`pgd.Role`, `pgd.Grant`)

`pgd.Role` models PostgreSQL **capability roles** (`NOLOGIN NOBYPASSRLS`) with strict safety boundaries:

- **Zero passwords or login credentials** in schemas or migrations — login accounts (`CREATE ROLE ... LOGIN PASSWORD ...`) belong in your secrets manager or infrastructure IaC, which grants membership in these capability roles (`GRANT dorm_wing_app TO app_login`).
- **Never auto-dropped across clusters (privileges revoked, role stays):** Because PostgreSQL roles are cluster-global (shared across databases), `pgdorm` migrations create and grant roles declaratively and never emit `DROP ROLE`. When you remove a previously managed `pgd.Role` from your `pgd.Registry`, `pgdorm` plans the breaking `Revoke*` operations for its managed privileges and memberships (`--allow-breaking` required) followed by `pgdm.UnmanageRole` so the role leaves the tracked set while the cluster role itself stays in place. Until revoked, `pgdorm drift` reports the leftover privileges; roles `pgdorm` never managed are never touched.
- **Wise defaults on `pgd.Grant`:**
  - `pgd.Grant.tables("rbac_wing")` grants `SELECT, INSERT, UPDATE, DELETE` on every managed table in the schema, **plus** `USAGE` on the schema (`include_schema=True`), `USAGE, SELECT` on schema sequences (`include_sequences=True`), and `ALTER DEFAULT PRIVILEGES` for future tables and sequences (`default_privileges=True`).
  - `pgd.Grant.schema("rbac_wing")` grants `USAGE` on the schema (and sequence `USAGE, SELECT` by default; pass `include_sequences=False` to opt out).
  - `pgd.Grant.table(WingJournal, privileges=(pgd.enums.Privilege.SELECT,))` grants explicit privileges on a single concrete permanent `pgd.Table` or `pgd.TypeTable`.
  - `pgd.Grant.sequences("rbac_wing", privileges=...)` grants explicit sequence privileges.

Register roles alongside tables in your single-source `pgd.Registry(..., roles={ROLE: (Grant...,)})`:

<!-- dorm:code rbac_and_rls#WING_APP_ROLE -->
```python title="examples/rbac_and_rls.py · WING_APP_ROLE"
WING_APP_ROLE = pgd.Role("dorm_wing_app")
```
<!-- /dorm:code -->

<!-- dorm:code rbac_and_rls#RBAC_REGISTRY -->
```python title="examples/rbac_and_rls.py · RBAC_REGISTRY"
RBAC_REGISTRY = pgd.Registry(
    DormWing,
    WingStaff,
    WingJournal,
    WingJournalNote,
    roles={
        WING_APP_ROLE: (pgd.Grant.tables(SCHEMA),),
        WING_AUDITOR_ROLE: (
            pgd.Grant.schema(SCHEMA, include_sequences=False),
            pgd.Grant.sequences(
                SCHEMA, privileges=(pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT)
            ),
            pgd.Grant.table(WingStaff, privileges=(pgd.enums.Privilege.SELECT,)),
            pgd.Grant.table(WingJournal, privileges=(pgd.enums.Privilege.SELECT,)),
        ),
    },
)
```
<!-- /dorm:code -->

Every `pgd.Grant` is statically validated when freezing the registry (`RBAC_REGISTRY.freeze()`) and during `create_all(...)`, `to_svg_erd(...)`, or migration planning: granting privileges on an unregistered table or unmanaged schema raises `pgd.errors.SchemaLintError` immediately.

---

## 2. Declarative `pgd.Policy` with Subquery & Index Linting

Declare RLS policies in their own dedicated `@classmethod def __policies__(cls) -> tuple[pgd.Policy, ...]` hook (kept cleanly separate from relational DDL constraints in `__constraints__`, and inheritable from abstract base mixins — pass `rls=False` on a subclass to opt out). Attaching any `pgd.Policy` to a table **automatically enables both `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`** (pass `force_rls=False` on the table class only if table-owner bypass is intentionally required):

<!-- dorm:code rbac_and_rls#WingJournal -->
```python title="examples/rbac_and_rls.py · WingJournal"
class WingJournal(pgd.Table, schema=SCHEMA):
    wing_journal_id: pgd.Col[int] = pgd.pk()
    dorm_wing_id: pgd.Col[int] = pgd.fk(DormWing, on_delete=pgd.enums.OnDelete.CASCADE)
    is_public: pgd.Col[bool] = pgd.col(default=False)
    entry: pgd.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "wing_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(WING_APP_ROLE, WING_AUDITOR_ROLE),
                using=cls.is_public
                | pgd.exists(
                    pgd.select(WingStaff)
                    .columns(WingStaff.wing_staff_id)
                    .where(
                        (WingStaff.dorm_wing_id == cls.dorm_wing_id)
                        & (WingStaff.staff_handle == CURRENT_STAFF.current())
                    )
                ),
            ),
            pgd.Policy(
                "wing_write",
                cmd=pgd.enums.PolicyCmd.INSERT,
                roles=(WING_APP_ROLE,),
                with_check=cls.dorm_wing_id == CURRENT_WING.current(),
            ),
        )
```
<!-- /dorm:code -->

**Compile-time safety checks on `pgd.Policy`:**

- **Typed predicates & subqueries:** Both `using=` and `with_check=` accept typed `pgd.Expr[bool]` or bare `pgd.Col[bool]` columns — including correlated `pgd.exists(...)` and `pgd.in_subquery(...)` expressions compiled through PostgreSQL-canonical policy SQL.
- **Command hygiene:** `pgd.enums.PolicyCmd.INSERT` forbids `using=`; `pgd.enums.PolicyCmd.SELECT` and `pgd.enums.PolicyCmd.DELETE` forbid `with_check=`.
- **Closed-world role & table checks:** Every role in `roles=(...)` (other than `"PUBLIC"`) must be registered in `pgd.Registry(..., roles=...)`, and every table referenced inside a policy subquery must belong to the same `pgd.Registry`.
- **Static leftmost-index linting:** Correlated subqueries inside RLS policies run per candidate row. `pgdorm` verifies that at least one filtered column on the subquery target is the leftmost column of a PK, `Unique`, `TemporalUnique`, `Index`, or auto-indexed `pgd.fk(...)` — failing with `pgd.errors.SchemaLintError` otherwise unless you opt in explicitly with `.allow_seq_scan(reason="...")` on the subquery `Select`.

> [!WARNING]
> **PostgreSQL physical foreign keys bypass RLS policies:** Foreign-key referential checks execute internally as the table owner without evaluating row-level security policies. In a multi-tenant schema, a single-column FK (`room_id → room.room_id`) allows a row in tenant A to reference a row belonging to tenant B. Always include the tenant key in composite foreign keys (`(tenant_id, room_id)` referencing `(tenant_id, room_id)`) — see **[Chapter 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md)** for the full composite-FK pattern.

### When to use `pgd.Policy` vs `Table.__default_filter__`

| Mechanism | Enforced where | Bypassable from Python? | Best suited for |
| :--- | :--- | :--- | :--- |
| **`pgd.Policy` (`__policies__`)** | Inside PostgreSQL (`ENABLE + FORCE ROW LEVEL SECURITY`) | No — enforced for every statement on the role | Multi-tenant isolation, authorization, and security boundaries |
| **`Table.__default_filter__`** | Compiled into `SELECT`, `JOIN`, `UPDATE`, and `DELETE` predicates | Yes, explicitly via `.unfiltered(reason="...")` (never bypasses STI discriminators) | Soft-delete (`deleted_at IS NULL`), active-row defaults, and application-level visibility filters |

For a runnable `SoftDeleteMixin` recipe using `__default_filter__` and `.unfiltered(reason=...)`, see **[Soft-Delete & Default Scoping](coming-from-other-orms.md#soft-delete-default-scoping-with-__default_filter__)**.

---

## 3. Zero-`psql` Bootstrap & Declarative RBAC/RLS Migrations

Because roles, grants, `FORCE RLS`, and policies live in your `pgd.Registry`:

- **Local tests & fresh databases:** `await pool.create_all(RBAC_REGISTRY)` idempotently creates schemas, tables, `NOLOGIN NOBYPASSRLS` roles, membership grants for the current session user, table/schema/sequence/default grants, `ENABLE + FORCE ROW LEVEL SECURITY`, and policies — zero external SQL scripts required.
- **Production migrations:** `pgdm.MigrationApp(RBAC_REGISTRY)` and `pgdm.plan_migration(pool, RBAC_REGISTRY)` introspect live roles, grants, default privileges, RLS flags, and policies from `pg_catalog` (including previously managed roles recorded in `_pgdm`), emitting topologically ordered operations (`pgdm.CreateRole`, `pgdm.UnmanageRole`, `pgdm.GrantRole`, `pgdm.RevokeRole`, `pgdm.GrantSchema`, `pgdm.RevokeSchema`, `pgdm.GrantTable`, `pgdm.RevokeTable`, `pgdm.GrantSchemaSequences`, `pgdm.RevokeSchemaSequences`, `pgdm.AlterDefaultPrivileges`, `pgdm.EnableRls`, `pgdm.ForceRls`, `pgdm.CreatePolicy`, `pgdm.DropPolicy`) and detecting out-of-band privilege drift — including leftover privileges on removed roles — via `await app.check_drift(pool)`.

<!-- dorm:code rbac_and_rls#declarative_rbac_migrations -->
```python title="examples/rbac_and_rls.py · declarative_rbac_migrations" hl_lines="59"
async def declarative_rbac_migrations(pool: pgd.Pool) -> None:
    # MigrationApp diffs declarative roles, grants, FORCE RLS, and policies with zero drift.
    app = pgdm.MigrationApp(RBAC_REGISTRY)
    plan = await app.plan(pool, title="verify_rbac_sync")
    assert plan.is_empty

    snap = pgdm.snapshot_from_tables(RBAC_REGISTRY, schema=SCHEMA)
    assert all(isinstance(r, pgdm.RoleSnapshot) for r in snap.roles)
    assert all(isinstance(g, pgdm.GrantSnapshot) for g in snap.grants)

    # Every RBAC migration op compiles statically to canonical PostgreSQL DDL.
    compiled = pgdm.compile_plan(
        (
            pgdm.CreateRole(name=WING_APP_ROLE),
            pgdm.GrantRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
            pgdm.GrantSchema(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.USAGE,),
            ),
            pgdm.GrantTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            pgdm.GrantSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT),
            ),
            pgdm.AlterDefaultPrivileges(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                object_kind=pgd.enums.DefaultPrivilegeObject.TABLES,
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            pgdm.RevokeTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            pgdm.RevokeSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT),
            ),
            pgdm.RevokeSchema(
                schema=SCHEMA, role=WING_AUDITOR_ROLE, privileges=(pgd.enums.Privilege.USAGE,)
            ),
            pgdm.RevokeRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
            pgdm.UnmanageRole(name=WING_AUDITOR_ROLE),
        ),
        schema=SCHEMA,
    )
    print(
        f"rbac sync empty={plan.is_empty} roles={len(snap.roles)} "
        f"grants={len(snap.grants)} compiled_ops={len(compiled.steps)}"
    )
    # => rbac sync empty=True roles=2 grants=14 compiled_ops=10
```
<!-- /dorm:code -->

---

## 4. 1-RTT Runtime Scoping: `pool.as_role(...)` & `ReadTransaction.pipeline(commit=True)`

Switching roles and tenant settings at runtime never requires extra round trips or session-polluting `SET ROLE`:

- **`pool.as_role(APP_ROLE, local_settings={...})`** returns a zero-cost, slotted **`pgd.ScopedPool`** (and `scoped.read_only()` narrows to **`pgd.ScopedReadPool`**). Every query, `pipeline()`, or transaction fuses `BEGIN` + `set_config('role', ..., true)` + your typed `pgd.setting(...)` values + SQL + `COMMIT` into **1 RTT** — 100% safe behind PgBouncer in `PoolMode.TRANSACTION`.
- **Typed `role=` on transactions:** Pass `role=WING_AUDITOR_ROLE` directly to `pool.transaction(...)` or `pool.read_transaction(...)`, and pair `ReadTransaction.pipeline(commit=True)` to execute multiple audited reads in a single wire flush.

<!-- dorm:code rbac_and_rls#scoped_pool_isolation -->
```python title="examples/rbac_and_rls.py · scoped_pool_isolation" hl_lines="23 30 47"
async def scoped_pool_isolation(pool: pgd.Pool, lis_id: int, opo_id: int) -> None:
    # Bind a zero-cost, PgBouncer-safe role + tenant view for request handlers.
    maya_db: pgd.ScopedPool = pool.as_role(
        WING_APP_ROLE,
        local_settings={CURRENT_WING: lis_id, CURRENT_STAFF: "maya"},
    )
    maya_ro: pgd.ScopedReadPool = maya_db.read_only()

    async with maya_db.trace() as tr_w:
        created = await maya_db.one(
            pgd.insert(WingJournal)
            .values(
                WingJournal(
                    dorm_wing_id=lis_id,
                    is_public=False,
                    entry="Lisbon night shift handoff",
                )
            )
            .returning(WingJournal)
        )
    assert tr_w.rtts == 1
    print(f"scoped write in {tr_w.rtts} RTT: {created.entry}")
    # => scoped write in 1 RTT: Lisbon night shift handoff

    # Correlated EXISTS policy exposes Lisbon private rows + public announcements only.
    async with maya_ro.trace() as tr_r:
        visible = await maya_ro.all(pgd.select(WingJournal).order_by(WingJournal.entry.asc()))
    assert tr_r.rtts == 1
    print(f"Maya sees ({tr_r.rtts} RTT): {[r.entry for r in visible]}")
    # => Maya sees (1 RTT): ['Lisbon night shift handoff', 'Porto public menu']

    # Child table WingJournalNote inherits WingJournal's SELECT policy via pgd.policy_of().
    visible_notes = await maya_ro.all(
        pgd.select(WingJournalNote).order_by(WingJournalNote.note.asc())
    )
    assert [n.note for n in visible_notes] == ["Public menu note"]

    # Cross-wing INSERT fails WITH CHECK (SQLSTATE 42501).
    try:
        await maya_db.execute(
            pgd.insert(WingJournal).values(
                WingJournal(dorm_wing_id=opo_id, is_public=False, entry="Cross-wing write")
            )
        )
    except pgd.errors.PostgresError as err:
        print(f"cross-wing insert blocked: sqlstate={err.sqlstate}")
        # => cross-wing insert blocked: sqlstate=42501

    # Verify both `allowed` and `filtered_out` branches of `wing_read` USING policy via admin_pool.
    rls_report = await assert_rls_coverage(
        pool,
        WingJournal,
        role=WING_APP_ROLE,
        local_settings={CURRENT_STAFF: "maya"},
    )
    assert rls_report.coverage_pct == 100.0
```
<!-- /dorm:code -->

> [!NOTE]
> **`pgd.policy_of(...)` and data-modifying CTEs (`WITH ... AS (INSERT ...)`):** PostgreSQL executes every sub-statement in a single `WITH` query against the same pre-statement snapshot. If one writable CTE inserts a parent row and a child row whose `WITH CHECK` policy uses `pgd.policy_of(Parent)` (an `EXISTS` check on the parent table), the child policy cannot see the newly inserted parent row and PostgreSQL rejects the insert with `42501`. Instead, execute the parent and child `INSERT`s as separate pipelined statements inside one transaction (`async with tx.pipeline(commit=True) as pipe:`) so each statement sees the previous statement's command ID in 1 RTT.

<!-- dorm:code rbac_and_rls#typed_role_read_pipeline -->
```python title="examples/rbac_and_rls.py · typed_role_read_pipeline" hl_lines="30"
async def typed_role_read_pipeline(pool: pgd.Pool) -> None:
    # Combine typed role= with ReadTransaction.pipeline(commit=True) for 1-RTT audited reads.
    async with (
        pool.trace() as tr,
        pool.read_transaction(
            pgd.TxOptions(local_settings={CURRENT_STAFF: "maya"}),
            role=WING_AUDITOR_ROLE,
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_entries = pipe.add(
            pgd.select(WingJournal).columns(WingJournal.entry).order_by(WingJournal.entry.asc())
        )
        h_summary = pipe.add(
            pgd.select(WingJournal).columns(
                pgd.fn.count(),
                pgd.fn.current_user(),
                pgd.fn.current_role(),
                pgd.fn.session_user(),
                pgd.fn.current_catalog(),
            )
        )

    assert tr.rtts == 1
    entries = h_entries.scalars()
    row_count, cur_user, cur_role, sess_user, catalog = h_summary.one()
    assert cur_user == cur_role == WING_AUDITOR_ROLE.name
    assert sess_user != cur_user and bool(catalog)
    print(f"auditor ({tr.rtts} RTT): count={row_count} entries={entries}")
    # => auditor (1 RTT): count=2 entries=['Lisbon night shift handoff', 'Porto public menu']
```
<!-- /dorm:code -->

### Wiring `ScopedPool` into FastAPI `Depends`

Inject a request-scoped `pgd.ScopedPool` (or `pgd.ScopedReadPool` for read-only routes) once in a FastAPI dependency using a **verified authentication claim** (never an untrusted client header). Pass `required_settings=(TENANT_ID,)` on `pgd.Role` so forgetting `local_settings={TENANT_ID: ...}` fails before touching the wire, and rely on `TENANT_ID.current()`'s fail-closed default (`empty_as_null=True`, which wraps `current_setting(...)` in `nullif(..., '')` so unset or empty session variables evaluate to SQL `NULL`) — pair it with `Select.into(ResponseModel)` and `pgd.Create[T]` / `pgd.Patch[T]` from **[Production Apps & Wiring](production-apps.md#1-fastapi-starlette-lifespan-typed-responses-http-error-mapping)**:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prod_fastapi_scoped_role -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prod_fastapi_scoped_role"
TENANT_ID = pgd.setting("app.tenant_id", int)
APP_ROLE = pgd.Role("app_user", required_settings=(TENANT_ID,))


def get_verified_tenant_id(request: Request) -> int:
    # Populate `request.state.auth_tenant_id` in your JWT/session auth middleware —
    # never trust raw client headers like `x-tenant-id`.
    tenant_id = request.state.auth_tenant_id
    assert isinstance(tenant_id, int)
    return tenant_id


def get_scoped_db(
    pool: PoolDep,
    tenant_id: Annotated[int, Depends(get_verified_tenant_id)],
) -> pgd.ScopedPool:
    return pool.as_role(APP_ROLE, local_settings={TENANT_ID: tenant_id})


type ScopedDbDep = Annotated[pgd.ScopedPool, Depends(get_scoped_db)]


def create_scoped_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.get("/guests")
    async def list_guests(db: ScopedDbDep) -> list[str]:
        # Fuses BEGIN READ ONLY + set_config('role' + tenant) + SELECT + COMMIT in 1 RTT.
        return await db.read_only().scalars(pgd.select(Guest).columns(Guest.email))

    return app
```
<!-- /dorm:test-code -->

---

## Live wire transcript

Expand the live PostgreSQL capture from `examples/rbac_and_rls.py` to inspect every fused `set_config('role', ..., true)` pipeline and `42501` `WITH CHECK` enforcement:

<!-- dorm:wire rbac_and_rls -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 60 statements in 10 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 3 rows
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3)
RETURNING wing_journal_id, dorm_wing_id, is_public, entry;
-- → 1 row
COMMIT;

-- ── round trip 2 · 4 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 3 rows
SELECT wing_journal_id, dorm_wing_id, is_public, entry
FROM rbac_wing.wing_journal
ORDER BY entry ASC;
-- → 2 rows
COMMIT;

-- ── round trip 3 · 4 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 3 rows
SELECT wing_journal_note_id, wing_journal_id, note
FROM rbac_wing.wing_journal_note
ORDER BY note ASC;
-- → 1 row
COMMIT;

-- ── round trip 4 · 4 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3);
COMMIT;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 42501

-- ── round trip 5 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 1 row
SELECT count(*) FILTER (WHERE is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($1, $2), $3)
)), count(*) FILTER (WHERE NOT (is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($4, $5), $6)
)))
FROM rbac_wing.wing_journal;
-- → 1 row

-- ── round trip 6 ──
COMMIT;

-- ── round trip 7 · 5 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
SELECT entry
FROM rbac_wing.wing_journal
ORDER BY entry ASC;
-- → 2 rows
SELECT count(*), CURRENT_USER, CURRENT_ROLE, SESSION_USER, CURRENT_CATALOG
FROM rbac_wing.wing_journal;
-- → 1 row
COMMIT;

-- ── round trip 8 · 4 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 1 row
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 9 · 17 statements pipelined ──
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6);
-- → 1 row
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 12 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 1 row
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 21 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 9 rows
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1);
-- → 3 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2);
SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
FROM pg_catalog.pg_trigger
JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2;
SELECT set_config($1, current_setting($2), $3);
-- → 1 row
SELECT rolname
FROM pg_catalog.pg_roles
WHERE rolname = ANY($1)
ORDER BY rolname ASC;
-- → 2 rows
SELECT r_parent.rolname AS parent_role, r_member.rolname AS member_role
FROM pg_catalog.pg_auth_members
JOIN pg_catalog.pg_roles AS r_parent ON pg_auth_members.roleid = r_parent.oid
JOIN pg_catalog.pg_roles AS r_member ON pg_auth_members.member = r_member.oid
WHERE r_parent.rolname = ANY($1) AND r_member.rolname = ANY($2);
SELECT nspname, cast(nspacl AS TEXT[])
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 1 row
SELECT pg_namespace.nspname, pg_class.relname, pg_class.relkind, cast(pg_class.relacl AS TEXT[])
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 8 rows
SELECT pg_namespace.nspname, pg_class.relname, pg_attribute.attname, cast(pg_attribute.attacl AS TEXT[])
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4 AND pg_attribute.attacl IS NOT NULL;
SELECT pg_namespace.nspname, pg_default_acl.defaclobjtype, cast(pg_default_acl.defaclacl AS TEXT[])
FROM pg_catalog.pg_default_acl
JOIN pg_catalog.pg_namespace ON pg_default_acl.defaclnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 2 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1;
-- → 11 rows

-- … 14 more statements in examples/__wire__/rbac_and_rls.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **Summary**
>
> - Model capability roles with `pgd.Role` (`NOLOGIN NOBYPASSRLS`) and `pgd.Grant` (`tables`, `schema`, `table`, `sequences`) inside `pgd.Registry(..., roles=...)`.
> - Declare `pgd.Policy` inside `@classmethod def __policies__(cls)` for automatic `ENABLE + FORCE RLS`, abstract-base policy inheritance, correlated `EXISTS`/`IN` subqueries, and static leftmost-index linting.
> - Bootstrap dev/test environments in one call with `pool.create_all(REGISTRY)` and track production RBAC/RLS evolution via `pgdm.MigrationApp(REGISTRY)`.
> - Enforce roles and tenant settings in **1 RTT** behind PgBouncer with `pool.as_role(...)`, typed `role=` transactions, and `ReadTransaction.pipeline(commit=True)`.
> - See also: [Production Apps & Wiring](production-apps.md), [Chapter 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md), and the [Models & Types Reference](../reference/models-and-types.md#Role).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Production Apps & Wiring](production-apps.md) | [Extensions & Typed JSONB →](extensions-and-jsonb.md) |
<!-- /dorm:nav -->
