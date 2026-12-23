"""Registry entries for the problem-first Cookbook track (`docs/cookbook/**`)."""

from docsgen.story_types import Page

COOKBOOK_PAGES: tuple[Page, ...] = (
    Page(
        path="cookbook/index.md",
        title="Cookbook — Problem-First PostgreSQL Recipes",
        nav="Cookbook",
        kind="guide",
        section="Cookbook",
        description=(
            "Self-contained, live-verified PostgreSQL recipes solving real production "
            "problems with pgdorm."
        ),
    ),
    Page(
        path="cookbook/disputed_folio_archival.md",
        title="Disputed Folio Archival & Audit Trail",
        nav="Disputed Folio Archival",
        kind="guide",
        section="Cookbook",
        example="cookbook_disputed_folio_archival",
        wire=True,
        description=(
            "Soft-archive and audit disputed guest folios without breaking FK integrity using "
            "select_except, INSERT ... SELECT RETURNING, append-only triggers, and views."
        ),
    ),
    Page(
        path="cookbook/rolling_blue_green_deploy.md",
        title="Rolling Blue/Green Deploy & Object Mirror",
        nav="Rolling Blue/Green Deploy",
        kind="guide",
        section="Cookbook",
        example="cookbook_rolling_blue_green_deploy",
        wire=True,
        description=(
            "Zero-downtime expand/contract migrations across rolling blue/green pods with "
            "allow_newer_migrations=True and canonical SQL object mirror verification."
        ),
    ),
    Page(
        path="cookbook/occupancy_gaps_and_windows.md",
        title="Occupancy Gaps, Islands & Revenue Percentiles",
        nav="Occupancy Gaps & Percentiles",
        kind="guide",
        section="Cookbook",
        example="cookbook_occupancy_gaps_and_windows",
        wire=True,
        description=(
            "Compute room-occupancy gaps, islands, running totals, and revenue percentiles "
            "in 1 RTT with lag, lead, dense_rank, range_between, and percentile_disc."
        ),
    ),
    Page(
        path="cookbook/bulk_reconciliation_staging.md",
        title="1-RTT Bulk Reconciliation, Staging & NOT ENFORCED",
        nav="Bulk Reconciliation & Staging",
        kind="guide",
        section="Cookbook",
        example="cookbook_bulk_reconciliation_staging",
        wire=True,
        description=(
            "Reconcile inbound partner feeds in 1 RTT using pg_temp staging, MERGE ... RETURNING "
            "hydrated into Pydantic models, Assign/excluded/least/greatest, and PG 18 NOT ENFORCED."
        ),
    ),
    Page(
        path="cookbook/optimistic_concurrency_and_algebra.md",
        title="Optimistic Concurrency & Relational Set Algebra",
        nav="Optimistic Concurrency & Algebra",
        kind="guide",
        section="Cookbook",
        example="cookbook_optimistic_concurrency_and_algebra",
        wire=True,
        description=(
            "Guard concurrent front-desk edits with xmin optimistic locking, screen candidate "
            "rooms via EXISTS/IN/UNION/INTERSECT, and rank fleet capacity in 1 RTT."
        ),
    ),
    Page(
        path="cookbook/operational_doctor_and_types.md",
        title="Production Readiness: Doctor, Custom Types & Errors",
        nav="Operational Doctor & Types",
        kind="guide",
        section="Cookbook",
        example="cookbook_operational_doctor_and_types",
        wire=True,
        description=(
            "Verify PostgreSQL 18+ production readiness with pg.doctor, bind TypeDecorator and "
            "CustomType columns, freeze schemas with Registry, and handle typed error contracts."
        ),
    ),
    Page(
        path="cookbook/probing_complex_and_migration_sql.md",
        title="Deep-Dive SQL Branch Coverage: CTEs, MERGE & Migration Internals",
        nav="Probing Complex & Migration SQL",
        kind="guide",
        section="Cookbook",
        example="cookbook_probing_complex_and_migration_sql",
        wire=True,
        description=(
            "Inspect compiled shadow probes for multi-clause CTE/HAVING/FILTER queries, "
            "1-RTT MERGE arms, and pgdorm.migrate's own catalog, lease-lock, and rollback SQL."
        ),
    ),
    Page(
        path="cookbook/fastapi_nested_endpoints.md",
        title="FastAPI Nested Table Projections & Typed CRUD Endpoints",
        nav="FastAPI Nested Endpoints",
        kind="guide",
        section="Cookbook",
        example="cookbook_fastapi_nested_endpoints",
        wire=True,
        description=(
            "Build 100% statically-typed FastAPI CRUD endpoints with nested pg.Table fields in "
            ".into(BaseModel), pg.Create[T]/pg.Patch[T], Returning.into(...), and secret redaction."
        ),
    ),
    Page(
        path="cookbook/composite-fk-subtypes.md",
        title="Composite-FK 1:1 Subtype Composition vs. STI",
        nav="Composite-FK Subtypes",
        kind="guide",
        section="Cookbook",
        example="cookbook_composite_fk_subtypes",
        wire=True,
        description=(
            "Enforce 1:1 subtype exclusivity natively in PostgreSQL with composite FKs and "
            "STORED generated constants, plus 1-RTT single-row pipelines and bulk MERGE CTEs."
        ),
    ),
    Page(
        path="cookbook/graph-topology-and-paths.md",
        title="Userland Graph Algorithms on tx.iterate_keyed()",
        nav="Graph Topology & Shortest Paths",
        kind="guide",
        section="Cookbook",
        example="cookbook_graph_topology_and_paths",
        wire=True,
        description=(
            "Implement multi-source Voronoi shortest paths and Shiloach-Vishkin barrier-cut "
            "connected components 100% in userland on tx.iterate_keyed()."
        ),
    ),
    Page(
        path="cookbook/migration-recovery-and-pgbouncer.md",
        title="Production Runbook: Migration Crash Recovery & PgBouncer DualPool",
        nav="Migration Recovery & DualPool",
        kind="guide",
        section="Cookbook",
        description=(
            "Operator runbook for stale RUNNING _pgdorm.migration_record leases, interrupted "
            "CONCURRENTLY INVALID indexes, and PgBouncer DualPool deployments."
        ),
    ),
    Page(
        path="cookbook/testing_factories_and_matchers.md",
        title="Zero-Mock Testing: Factories, Matchers & Guardrails",
        nav="Zero-Mock Testing & Factories",
        kind="guide",
        section="Cookbook",
        example="cookbook_testing_factories_and_matchers",
        wire=True,
        description=(
            "Test multi-table PostgreSQL services cleanly with zero mocks using graph-aware "
            "factories, composable subtree matchers, 1-RTT traces, plan vetting, and SQL coverage."
        ),
    ),
)
