"""Act & chapter registry for the `Renovations` (online migrations) story track."""

from docsgen.story_types import Act, ChapterSpec, Page

RENOVATION_ACTS: tuple[Act, ...] = (
    Act(
        number=1,
        title="Blueprints & Guardrails",
        period="Year 2 · Spring",
        tagline=(
            "Read PostgreSQL's own catalog, sync declaratively, catch drift, "
            "and evolve live tables without blocking the lobby."
        ),
        scene="office",
        tech_nav="Catalog Diff, Sync & Online DDL",
    ),
    Act(
        number=2,
        title="Planned Renovations",
        period="Year 2 · Summer",
        tagline=(
            "Code-reviewed versioned work orders, zero-raw-SQL data backfills, "
            "lock-timeout retries, PgBouncer leases, and crash recovery."
        ),
        scene="basement",
        tech_nav="Versioned Apps, Backfills & Locks",
    ),
    Act(
        number=3,
        title="The Whole Estate",
        period="Year 2 · Autumn",
        tagline=(
            "TypeTables, RLS policies, deferrable FK cycles, the pgdorm CLI in CI, "
            "and adopting the legacy hostel next door."
        ),
        scene="lab",
        tech_nav="RLS, CLI Gates & Legacy Adoption",
    ),
)


def _mact(n: int) -> Page:
    a = RENOVATION_ACTS[n - 1]
    return Page(
        path=f"migrations/act{n}/index.md",
        title=f"{a.label} — {a.title}",
        nav=f"{a.label} · {a.title}",
        kind="act",
        section="The Story",
        act=n,
        clock=a.period,
        scene=a.scene,
        tech_nav=a.tech_nav,
    )


def _mch(spec: ChapterSpec) -> Page:
    return spec.to_page(dir_prefix="migrations", act_override=2)


RENOVATION_PAGES: tuple[Page, ...] = (
    Page(
        path="migrations/index.md",
        title="Path 1 — Schema Evolution & Zero-Downtime Migrations",
        nav="Path 1 · Schema Evolution & Migrations",
        kind="act",
        section="The Story",
        act=2,
        clock="Year 2",
        scene="office",
        tech_nav="Online DDL, Versioned Apps & Drift",
    ),
    _mch(
        ChapterSpec(
            number=0,
            path="00_internship.md",
            nav="The Internship",
            act=1,
            clock="Year 2 · Spring · 07:45",
            example="mig_internship",
            difficulty=1,
            features=(
                "plan_migration()",
                "sync_schema()",
                "migration_history()",
                "to_svg_erd(focus=…)",
            ),
            pitch=(
                "Build the Dormitory schema from its first table, one reviewed migration per "
                "step, with a diagram of where you are after each one."
            ),
            scene="office",
            tech_nav="Schema From Scratch, Step by Step",
            deep_dives=("tests/integration/migrations/test_sync_lifecycle.py",),
        )
    ),
    _mch(
        ChapterSpec(
            number=1,
            path="01_blueprints_and_sync.md",
            nav="Opening the Blueprints",
            act=1,
            clock="Year 2 · Spring · 08:30",
            example="mig_blueprints_and_sync",
            difficulty=2,
            features=(
                "baseline_schema()",
                "plan_migration()",
                "sync_schema()",
                "check_drift()",
                "PgClass / _pgdorm",
            ),
            pitch=(
                "Query pg_catalog with typed models, baseline an existing schema, "
                "sync declaratively, and catch out-of-band drift."
            ),
            scene="office",
            tech_nav="Catalog Diff, Sync & Drift",
            deep_dives=("tests/integration/migrations/test_sync_lifecycle.py",),
        )
    ),
    _mch(
        ChapterSpec(
            number=2,
            path="02_online_ddl_and_hazards.md",
            nav="Knocking Down Walls Safely",
            act=1,
            clock="Year 2 · Spring · 14:10",
            example="mig_online_ddl_and_hazards",
            difficulty=3,
            features=(
                "LockMode",
                "HazardLevel",
                "UnsafeMigrationError",
                "NOT NULL NOT VALID",
                "view_dependency",
            ),
            pitch=(
                "Expand DDL into CONCURRENTLY and NOT VALID steps, "
                "block table rewrites and drops, and guard dependent views."
            ),
            scene="lobby",
            tech_nav="Online DDL, Locks & Hazards",
            deep_dives=(
                "tests/integration/migrations/test_online_ddl_and_hazards.py",
                "tests/integration/migrations/test_view_dependency_hazards.py",
            ),
        )
    ),
    _mch(
        ChapterSpec(
            number=3,
            path="03_versioned_migrations.md",
            nav="Signed Work Orders",
            act=2,
            clock="Year 2 · Summer · 09:00",
            example="mig_versioned_migrations",
            difficulty=3,
            features=(
                "Migration",
                "MigrationApp",
                "upgrade_schema()",
                "render_python_migration()",
                "ChecksumMismatchError",
            ),
            pitch=(
                "Ship code-reviewed Python migrations with explicit renames, "
                "MD5 UUID checksums, and history-divergence guards."
            ),
            scene="desk",
            tech_nav="Versioned Apps & Checksums",
            deep_dives=("tests/integration/migrations/test_versioned_and_evolution.py",),
        )
    ),
    _mch(
        ChapterSpec(
            number=4,
            path="04_backfills_expand_contract.md",
            nav="Moving Elephants Mid-Renovation",
            act=2,
            clock="Year 2 · Summer · 11:30",
            example="mig_backfills_expand_contract",
            difficulty=3,
            features=(
                "RunPython",
                "add_column() / set_not_null()",
                "Expand-Contract",
                "apply_ddl()",
                "apply_ops()",
            ),
            pitch=(
                "Split columns zero-downtime via Expand -> RunPython Backfill -> Enforce "
                "-> Contract and replay ops in memory."
            ),
            scene="closet",
            tech_nav="RunPython & Expand-Contract",
            deep_dives=(
                "tests/integration/migrations/test_data_preservation.py",
                "tests/integration/migrations/test_versioned_and_evolution.py",
            ),
        )
    ),
    _mch(
        ChapterSpec(
            number=5,
            path="05_locks_pgbouncer_recovery.md",
            nav="Hard Hats, Locks & Power Cuts",
            act=2,
            clock="Year 2 · Summer · 02:15",
            example="mig_locks_pgbouncer_recovery",
            difficulty=4,
            features=(
                "lock_timeout / lock_retries",
                "MigrationLockError",
                "PgBouncer leases",
                "invalid_indexes",
                "unvalidated_constraints",
            ),
            pitch=(
                "Survive lock queues, PgBouncer transaction pooling, and interrupted CONCURRENTLY "
                "indexes with self-healing recovery."
            ),
            scene="basement",
            tech_nav="Lock Retries, Leases & Recovery",
            deep_dives=(
                "tests/integration/migrations/test_locks_and_recovery.py",
                "tests/integration/migrations/test_pool_mode_roundtrip.py",
            ),
        )
    ),
    _mch(
        ChapterSpec(
            number=6,
            path="06_advanced_pg_evolution.md",
            nav="Wings, Policies & Living Lookups",
            act=3,
            clock="Year 2 · Autumn · 10:00",
            example="mig_advanced_pg_evolution",
            difficulty=4,
            features=(
                "SyncTypeTable",
                "DEFERRABLE FKs",
                "enable_rls() / create_policy()",
                "PartitionBy.range()",
                "order_ops_by_dependencies()",
            ),
            pitch=(
                "Evolve TypeTables lock-free, manage RLS policies and deferrable FK graphs, "
                "and introspect partitioned tables."
            ),
            scene="arctic",
            tech_nav="TypeTables, RLS & Partitions",
            deep_dives=(
                "tests/integration/migrations/test_deferrable_fks.py",
                "tests/integration/migrations/test_versioned_and_evolution.py",
            ),
        )
    ),
    _mch(
        ChapterSpec(
            number=7,
            path="07_cli_and_ci_gates.md",
            nav="The Foreman's Toolkit",
            act=3,
            clock="Year 2 · Autumn · 15:00",
            example="mig_cli_and_ci_gates",
            difficulty=2,
            features=(
                "pgdorm doctor",
                "plan / render / sync",
                "pgdorm drift (exit 2)",
                "--json & --pool-mode",
                "ReadPool static guard",
            ),
            pitch=(
                "Drive migrations from the pgdorm CLI in CI/CD with --json plans, "
                "exit-code-2 drift alarms, and static ReadPool checks."
            ),
            scene="lab",
            tech_nav="pgdorm CLI, JSON & CI Gates",
            deep_dives=(
                "tests/integration/migrations/test_cli.py",
                "tests/integration/migrations/test_versioned_and_evolution.py",
            ),
        )
    ),
    _mch(
        ChapterSpec(
            number=8,
            path="08_adopting_legacy_schemas.md",
            nav="Buying the Building Next Door",
            act=3,
            clock="Year 2 · Autumn · 17:30",
            example="mig_adopting_legacy_schemas",
            difficulty=4,
            features=(
                "audit_schema()",
                "scaffold_from_db()",
                "AdoptionMap",
                "plan_adoption()",
                "split_plan_phases()",
            ),
            pitch=(
                "Audit legacy schemas, plan a full assimilation with an AdoptionMap, "
                "and migrate in place with zero data loss."
            ),
            scene="launch",
            tech_nav="Audit, Scaffold & AdoptionMap",
            deep_dives=(
                "tests/integration/migrations/test_adoption_atomicity.py",
                "tests/integration/migrations/test_brownfield_bind_roundtrip.py",
            ),
        )
    ),
)
