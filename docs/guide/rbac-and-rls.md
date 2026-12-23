# Declarative RBAC & Row-Level Security

Declare PostgreSQL capability roles, least-privilege grants, and Row-Level Security (RLS) policies right next to your `pg.Table` models — then enforce them in **1 RTT** with PgBouncer-safe `pool.as_role(...)` and zero raw SQL or `psql` bootstrap scripts.

*Prefer a story walkthrough of multi-tenant RLS basics? See [Chapter 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) in **The Elephant Dormitory**.*

---

## 1. Declarative Capability Roles & Grants (`pg.Role`, `pg.Grant`)

`pg.Role` models PostgreSQL **capability roles** (`NOLOGIN NOBYPASSRLS`) with strict safety boundaries:

- **Zero passwords or login credentials** in schemas or migrations — login accounts (`CREATE ROLE ... LOGIN PASSWORD ...`) belong in your secrets manager or infrastructure IaC, which grants membership in these capability roles (`GRANT dorm_wing_app TO app_login`).
- **Never auto-dropped across clusters:** Because PostgreSQL roles are cluster-global (shared across databases), `pgdorm` migrations create and grant roles declaratively but never emit `DROP ROLE` automatically.
- **Wise defaults on `pg.Grant`:**
  - `pg.Grant.tables("rbac_wing")` grants `SELECT, INSERT, UPDATE, DELETE` on every managed table in the schema, **plus** `USAGE` on the schema (`include_schema=True`), `USAGE, SELECT` on schema sequences (`include_sequences=True`), and `ALTER DEFAULT PRIVILEGES` for future tables and sequences (`default_privileges=True`).
  - `pg.Grant.schema("rbac_wing")` grants `USAGE` on the schema (and sequence `USAGE, SELECT` by default; pass `include_sequences=False` to opt out).
  - `pg.Grant.table(WingJournal, privileges=(pg.enums.Privilege.SELECT,))` grants explicit privileges on a single concrete permanent `pg.Table` or `pg.TypeTable`.
  - `pg.Grant.sequences("rbac_wing", privileges=...)` grants explicit sequence privileges.

Register roles alongside tables in your single-source `pg.Registry(..., roles=...)`:

<!-- dorm:code rbac_and_rls#WING_APP_ROLE -->
```python title="examples/rbac_and_rls.py · WING_APP_ROLE"
WING_APP_ROLE = pg.Role("dorm_wing_app").grant(pg.Grant.tables(SCHEMA))
```
<!-- /dorm:code -->

<!-- dorm:code rbac_and_rls#RBAC_REGISTRY -->
```python title="examples/rbac_and_rls.py · RBAC_REGISTRY"
RBAC_REGISTRY = pg.Registry(
    DormWing,
    WingStaff,
    WingJournal,
    roles=(WING_APP_ROLE, WING_AUDITOR_ROLE),
)
```
<!-- /dorm:code -->

Every `pg.Grant` is statically validated when freezing the registry (`RBAC_REGISTRY.freeze()`) and during `create_all(...)`, `to_svg_erd(...)`, or migration planning: granting privileges on an unregistered table or unmanaged schema raises `pg.SchemaLintError` immediately.

---

## 2. Declarative `pg.Policy` with Subquery & Index Linting

Declare RLS policies in their own dedicated `@classmethod def __policies__(cls) -> tuple[pg.Policy, ...]` hook (kept cleanly separate from relational DDL constraints in `__constraints__`, and inheritable from abstract base mixins — pass `rls=False` on a subclass to opt out). Attaching any `pg.Policy` to a table **automatically enables both `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`** (pass `force_rls=False` on the table class only if table-owner bypass is intentionally required):

<!-- dorm:code rbac_and_rls#WingJournal -->
```python title="examples/rbac_and_rls.py · WingJournal"
class WingJournal(pg.Table, schema=SCHEMA):
    wing_journal_id: pg.Col[int] = pg.pk()
    dorm_wing_id: pg.Col[int] = pg.fk(DormWing, on_delete=pg.enums.OnDelete.CASCADE)
    is_public: pg.Col[bool] = pg.col(default=False)
    entry: pg.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "wing_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(WING_APP_ROLE, _AUDITOR_BASE),
                using=cls.is_public
                | pg.exists(
                    pg.select(WingStaff)
                    .columns(WingStaff.wing_staff_id)
                    .where(
                        (WingStaff.dorm_wing_id == cls.dorm_wing_id)
                        & (WingStaff.staff_handle == CURRENT_STAFF.current())
                    )
                ),
            ),
            pg.Policy(
                "wing_write",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=(WING_APP_ROLE,),
                with_check=cls.dorm_wing_id == CURRENT_WING.current(),
            ),
        )
```
<!-- /dorm:code -->

**Compile-time safety checks on `pg.Policy`:**

- **Typed predicates & subqueries:** Both `using=` and `with_check=` accept typed `pg.Expr[bool]` or bare `pg.Col[bool]` columns — including correlated `pg.exists(...)` and `pg.in_subquery(...)` expressions compiled through PostgreSQL-canonical policy SQL.
- **Command hygiene:** `pg.enums.PolicyCmd.INSERT` forbids `using=`; `pg.enums.PolicyCmd.SELECT` and `pg.enums.PolicyCmd.DELETE` forbid `with_check=`.
- **Closed-world role & table checks:** Every role in `roles=(...)` (other than `"PUBLIC"`) must be registered in `pg.Registry(..., roles=...)`, and every table referenced inside a policy subquery must belong to the same `pg.Registry`.
- **Static leftmost-index linting:** Correlated subqueries inside RLS policies run per candidate row. `pgdorm` verifies that at least one filtered column on the subquery target is the leftmost column of a PK, `Unique`, `TemporalUnique`, `Index`, or auto-indexed `pg.fk(...)` — failing with `pg.SchemaLintError` otherwise unless you opt in explicitly with `.allow_seq_scan(reason="...")` on the subquery `Select`.

### When to use `pg.Policy` vs `Table.__default_filter__`

| Mechanism | Enforced where | Bypassable from Python? | Best suited for |
| :--- | :--- | :--- | :--- |
| **`pg.Policy` (`__policies__`)** | Inside PostgreSQL (`ENABLE + FORCE ROW LEVEL SECURITY`) | No — enforced for every statement on the role | Multi-tenant isolation, authorization, and security boundaries |
| **`Table.__default_filter__`** | Compiled into `SELECT`, `JOIN`, `UPDATE`, and `DELETE` predicates | Yes, explicitly via `.unfiltered(reason="...")` (never bypasses STI discriminators) | Soft-delete (`deleted_at IS NULL`), active-row defaults, and application-level visibility filters |

For a runnable `SoftDeleteMixin` recipe using `__default_filter__` and `.unfiltered(reason=...)`, see **[Soft-Delete & Default Scoping](coming-from-other-orms.md#soft-delete-default-scoping-with-__default_filter__)**.

---

## 3. Zero-`psql` Bootstrap & Declarative RBAC/RLS Migrations

Because roles, grants, `FORCE RLS`, and policies live in your `pg.Registry`:

- **Local tests & fresh databases:** `await pool.create_all(RBAC_REGISTRY)` idempotently creates schemas, tables, `NOLOGIN NOBYPASSRLS` roles, membership grants for the current session user, table/schema/sequence/default grants, `ENABLE + FORCE ROW LEVEL SECURITY`, and policies — zero external SQL scripts required.
- **Production migrations:** `pgm.MigrationApp(RBAC_REGISTRY)` and `pgm.plan_migration(pool, RBAC_REGISTRY)` introspect live roles, grants, default privileges, RLS flags, and policies from `pg_catalog`, emitting topologically ordered operations (`pgm.CreateRole`, `pgm.GrantRole`, `pgm.RevokeRole`, `pgm.GrantSchema`, `pgm.RevokeSchema`, `pgm.GrantTable`, `pgm.RevokeTable`, `pgm.GrantSchemaSequences`, `pgm.RevokeSchemaSequences`, `pgm.AlterDefaultPrivileges`, `pgm.EnableRls`, `pgm.ForceRls`, `pgm.CreatePolicy`, `pgm.DropPolicy`) and detecting out-of-band privilege drift via `await app.check_drift(pool)`.

<!-- dorm:code rbac_and_rls#declarative_rbac_migrations -->
```python title="examples/rbac_and_rls.py · declarative_rbac_migrations" hl_lines="58"
async def declarative_rbac_migrations(pool: pg.Pool) -> None:
    # MigrationApp diffs declarative roles, grants, FORCE RLS, and policies with zero drift.
    app = pgm.MigrationApp(RBAC_REGISTRY)
    plan = await app.plan(pool, title="verify_rbac_sync")
    assert plan.is_empty

    snap = pgm.snapshot_from_tables(RBAC_REGISTRY, schema=SCHEMA)
    assert all(isinstance(r, pgm.RoleSnapshot) for r in snap.roles)
    assert all(isinstance(g, pgm.GrantSnapshot) for g in snap.grants)

    # Every RBAC migration op compiles statically to canonical PostgreSQL DDL.
    compiled = pgm.compile_plan(
        (
            pgm.CreateRole(name=WING_APP_ROLE),
            pgm.GrantRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
            pgm.GrantSchema(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.USAGE,),
            ),
            pgm.GrantTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.SELECT,),
            ),
            pgm.GrantSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.USAGE, pg.enums.Privilege.SELECT),
            ),
            pgm.AlterDefaultPrivileges(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                object_kind=pg.enums.DefaultPrivilegeObject.TABLES,
                privileges=(pg.enums.Privilege.SELECT,),
            ),
            pgm.RevokeTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.SELECT,),
            ),
            pgm.RevokeSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.USAGE, pg.enums.Privilege.SELECT),
            ),
            pgm.RevokeSchema(
                schema=SCHEMA, role=WING_AUDITOR_ROLE, privileges=(pg.enums.Privilege.USAGE,)
            ),
            pgm.RevokeRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
        ),
        schema=SCHEMA,
    )
    print(
        f"rbac sync empty={plan.is_empty} roles={len(snap.roles)} "
        f"grants={len(snap.grants)} compiled_ops={len(compiled.steps)}"
    )
    # => rbac sync empty=True roles=2 grants=11 compiled_ops=10
```
<!-- /dorm:code -->

---

## 4. 1-RTT Runtime Scoping: `pool.as_role(...)` & `ReadTransaction.pipeline(commit=True)`

Switching roles and tenant settings at runtime never requires extra round trips or session-polluting `SET ROLE`:

- **`pool.as_role(APP_ROLE, local_settings={...})`** returns a zero-cost, slotted **`pg.ScopedPool`** (and `scoped.read_only()` narrows to **`pg.ScopedReadPool`**). Every query, `pipeline()`, or transaction fuses `BEGIN` + `set_config('role', ..., true)` + your typed `pg.setting(...)` values + SQL + `COMMIT` into **1 RTT** — 100% safe behind PgBouncer in `PoolMode.TRANSACTION`.
- **Typed `role=` on transactions:** Pass `role=WING_AUDITOR_ROLE` directly to `pool.transaction(...)` or `pool.read_transaction(...)`, and pair `ReadTransaction.pipeline(commit=True)` to execute multiple audited reads in a single wire flush.

<!-- dorm:code rbac_and_rls#scoped_pool_isolation -->
```python title="examples/rbac_and_rls.py · scoped_pool_isolation" hl_lines="23 30 41"
async def scoped_pool_isolation(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # Bind a zero-cost, PgBouncer-safe role + tenant view for request handlers.
    maya_db: pg.ScopedPool = pool.as_role(
        WING_APP_ROLE,
        local_settings={CURRENT_WING: lis_id, CURRENT_STAFF: "maya"},
    )
    maya_ro: pg.ScopedReadPool = maya_db.read_only()

    async with maya_db.trace() as tr_w:
        created = await maya_db.one(
            pg.insert(WingJournal)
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
        visible = await maya_ro.all(pg.select(WingJournal).order_by(WingJournal.entry.asc()))
    assert tr_r.rtts == 1
    print(f"Maya sees ({tr_r.rtts} RTT): {[r.entry for r in visible]}")
    # => Maya sees (1 RTT): ['Lisbon night shift handoff', 'Porto public menu']

    # Cross-wing INSERT fails WITH CHECK (SQLSTATE 42501).
    try:
        await maya_db.execute(
            pg.insert(WingJournal).values(
                WingJournal(dorm_wing_id=opo_id, is_public=False, entry="Cross-wing write")
            )
        )
    except pg.PostgresError as err:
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

<!-- dorm:code rbac_and_rls#typed_role_read_pipeline -->
```python title="examples/rbac_and_rls.py · typed_role_read_pipeline" hl_lines="30"
async def typed_role_read_pipeline(pool: pg.Pool) -> None:
    # Combine typed role= with ReadTransaction.pipeline(commit=True) for 1-RTT audited reads.
    async with (
        pool.trace() as tr,
        pool.read_transaction(
            pg.TxOptions(local_settings={CURRENT_STAFF: "maya"}),
            role=WING_AUDITOR_ROLE,
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_entries = pipe.add(
            pg.select(WingJournal).columns(WingJournal.entry).order_by(WingJournal.entry.asc())
        )
        h_summary = pipe.add(
            pg.select(WingJournal).columns(
                pg.count(),
                pg.current_user(),
                pg.current_role(),
                pg.session_user(),
                pg.current_catalog(),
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

Inject a request-scoped `pg.ScopedPool` (or `pg.ScopedReadPool` for read-only routes) once in a FastAPI dependency using a **verified authentication claim** (never an untrusted client header). Chain `.require_settings(TENANT_ID)` on `pg.Role` so forgetting `local_settings={TENANT_ID: ...}` fails before touching the wire, and rely on `TENANT_ID.current()`'s fail-closed default (`empty_as_null=True`, which wraps `current_setting(...)` in `nullif(..., '')` so unset or empty session variables evaluate to SQL `NULL`) — pair it with `Select.into(ResponseModel)` and `pg.Create[T]` / `pg.Patch[T]` from **[Production Apps & Wiring](production-apps.md#1-fastapi-starlette-lifespan-typed-responses-http-error-mapping)**:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prod_fastapi_scoped_role -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prod_fastapi_scoped_role"
TENANT_ID = pg.setting("app.tenant_id", int)
APP_ROLE = pg.Role("app_user").grant(pg.Grant.tables("desk")).require_settings(TENANT_ID)


def get_verified_tenant_id(request: Request) -> int:
    # Populate `request.state.auth_tenant_id` in your JWT/session auth middleware —
    # never trust raw client headers like `x-tenant-id`.
    tenant_id = request.state.auth_tenant_id
    assert isinstance(tenant_id, int)
    return tenant_id


def get_scoped_db(
    pool: PoolDep,
    tenant_id: Annotated[int, Depends(get_verified_tenant_id)],
) -> pg.ScopedPool:
    return pool.as_role(APP_ROLE, local_settings={TENANT_ID: tenant_id})


type ScopedDbDep = Annotated[pg.ScopedPool, Depends(get_scoped_db)]


def create_scoped_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.get("/guests")
    async def list_guests(db: ScopedDbDep) -> list[str]:
        # Fuses BEGIN READ ONLY + set_config('role' + tenant) + SELECT + COMMIT in 1 RTT.
        return await db.read_only().scalars(pg.select(Guest).columns(Guest.email))

    return app
```
<!-- /dorm:test-code -->

---

## Live wire transcript

Expand the live PostgreSQL capture from `examples/rbac_and_rls.py` to inspect every fused `set_config('role', ..., true)` pipeline and `42501` `WITH CHECK` enforcement:

<!-- dorm:wire rbac_and_rls -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 54 statements in 15 round trips (captured live on PostgreSQL)</summary>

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
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3);
COMMIT;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 42501

-- ── round trip 4 ──
ROLLBACK;

-- ── round trip 5 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT bool_or((is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($1, $2), $3)
)) IS TRUE), bool_or((is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($4, $5), $6)
)) IS NOT TRUE)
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
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 1 row
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 3 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 9 · 7 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 9 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 1 row
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 16 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 4 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
-- → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2);

-- ── round trip 10 ──
SELECT oid, rolname
FROM pg_catalog.pg_roles
WHERE oid = ANY($1);
-- → 2 rows

-- ── round trip 11 · 5 statements pipelined ──
SELECT rolname
FROM pg_catalog.pg_roles
WHERE rolname = ANY($1)
ORDER BY rolname ASC;
-- → 2 rows
SELECT nspname, cast(nspacl AS TEXT[])
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 1 row
SELECT pg_roles.rolname, pg_namespace.nspname, pg_class.relname, pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $1), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $2), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $3), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $4), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $5), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $6), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $7)
FROM pg_catalog.pg_roles
CROSS JOIN pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_roles.rolname = ANY($8) AND pg_class.oid = ANY($9);
-- → 6 rows
SELECT pg_roles.rolname, pg_namespace.nspname, pg_class.relname, pg_catalog.has_sequence_privilege(pg_roles.oid, pg_class.oid, $1), pg_catalog.has_sequence_privilege(pg_roles.oid, pg_class.oid, $2), pg_catalog.has_sequence_privilege(pg_roles.oid, pg_class.oid, $3)
FROM pg_catalog.pg_roles
CROSS JOIN pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_roles.rolname = ANY($4) AND pg_namespace.nspname = ANY($5) AND pg_class.relkind = $6;
-- → 6 rows
SELECT pg_namespace.nspname, pg_default_acl.defaclobjtype, cast(pg_default_acl.defaclacl AS TEXT[])
FROM pg_catalog.pg_default_acl
JOIN pg_catalog.pg_namespace ON pg_default_acl.defaclnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 2 rows

-- ── round trip 12 ──
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- … 14 more statements in examples/__wire__/rbac_and_rls.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **Summary**
>
> - Model capability roles with `pg.Role` (`NOLOGIN NOBYPASSRLS`) and `pg.Grant` (`tables`, `schema`, `table`, `sequences`) inside `pg.Registry(..., roles=...)`.
> - Declare `pg.Policy` inside `@classmethod def __policies__(cls)` for automatic `ENABLE + FORCE RLS`, abstract-base policy inheritance, correlated `EXISTS`/`IN` subqueries, and static leftmost-index linting.
> - Bootstrap dev/test environments in one call with `pool.create_all(REGISTRY)` and track production RBAC/RLS evolution via `pgm.MigrationApp(REGISTRY)`.
> - Enforce roles and tenant settings in **1 RTT** behind PgBouncer with `pool.as_role(...)`, typed `role=` transactions, and `ReadTransaction.pipeline(commit=True)`.
> - See also: [Production Apps & Wiring](production-apps.md), [Chapter 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md), and the [Models & Types Reference](../reference/models-and-types.md#Role).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Production Apps & Wiring](production-apps.md) | [Extensions & Typed JSONB →](extensions-and-jsonb.md) |
<!-- /dorm:nav -->
