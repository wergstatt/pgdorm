# Act IV · Chapter 14 — Multi-Dormitory Isolation (Row-Level Security)

With both **Lisbon (`LIS`)** and **Porto (`OPO`)** sharing one PostgreSQL 18 cluster, management lays down a hard rule: a bug in a `WHERE` clause at the Lisbon front desk must **never** leak or mutate Porto's shift notes.

Application-level tenant filters can be forgotten. PostgreSQL **Row-Level Security (RLS)** enforces tenant isolation inside the database engine itself — and `pgdorm` fuses transaction-scoped `set_config(..., true)` right into the same **1-RTT** pipeline wave so it stays **100% safe behind PgBouncer `pool_mode="transaction"`**.

## Enabling `FORCE ROW LEVEL SECURITY` via Typed DDL

{{code: multitenancy_rls#DeskNote}}

{{code: multitenancy_rls#configure_rls}}

## 1-RTT `local_settings` & Cross-Tenant Write Blocking

Passing `local_settings={"role": "pgdorm_rls_user", "app.dorm_code": "LIS"}` to `pool.transaction(...)` emits transaction-local `set_config(..., true)` calls that automatically reset on `COMMIT` or `ROLLBACK` — zero session state leaks across pooled connections:

{{code: multitenancy_rls#exercise_tenant_isolation}}

!!! note "Running standalone locally"
    The test container bootstraps `pgdorm_rls_user` automatically. Against your own local Docker container, run once:
    ```sql
    CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;
    ```
    See `tests/pipelining/README.md` and `tests/pgbouncer/README.md` for full PgBouncer transaction-pooling specs.
