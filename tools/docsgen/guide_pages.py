from docsgen.story_types import Page

GUIDE_PAGES: tuple[Page, ...] = (
    Page(
        path="guide/first-shift.md",
        title="Quickstart",
        nav="Quickstart",
        kind="guide",
        section="Get Started",
        tech_nav="60-Second Install, Multi-Schema Table & pgdorm init",
    ),
    Page(
        path="guide/why-pgdorm.md",
        title="Why pgdorm?",
        nav="Why pgdorm?",
        kind="guide",
        section="Get Started",
        tech_nav="Architectural Trade-Offs, Guardrails & Benchmarks",
    ),
    Page(
        path="guide/house-rules-and-errors.md",
        title="House Rules & Error Fixes",
        nav="House Rules & Error Fixes",
        kind="guide",
        section="Get Started",
        tech_nav="Symptom-to-Fix Hub for Lint & Runtime Errors",
    ),
    Page(
        path="guide/production-apps.md",
        title="Production Apps & Wiring",
        nav="Production Apps & Wiring",
        kind="guide",
        section="Get Started",
        group="Production Guides",
        tech_nav="FastAPI Lifespan, Error Mapping, Telemetry & Boundaries",
    ),
    Page(
        path="guide/cloud-postgres.md",
        title="Cloud & Managed Postgres",
        nav="Cloud & Managed Postgres",
        kind="guide",
        section="Get Started",
        group="Production Guides",
        tech_nav="PgBouncer, Transaction Pooling & Cloud Setup",
    ),
    Page(
        path="guide/prepared-queries.md",
        title="Prepared Queries",
        nav="Prepared Queries",
        kind="guide",
        section="Get Started",
        group="Production Guides",
        example="prepared_queries",
        wire=True,
        tech_nav="Compile-Once pg.prepare(), Typed pg.param() & Poolers",
    ),
    Page(
        path="guide/library-authors.md",
        title="Building Libraries on pgdorm",
        nav="Building Libraries on pgdorm",
        kind="guide",
        section="Get Started",
        group="Production Guides",
        tech_nav="Registries, Protocols, Migrations & Testing",
    ),
)

MIGRATION_GUIDE_PAGES: tuple[Page, ...] = (
    Page(
        path="guide/migrations-quickstart.md",
        title="Migrations Quickstart",
        nav="Migrations Quickstart",
        kind="guide",
        section="Feature Guides",
        group="Zero-Downtime Migrations",
        tech_nav="Default Mode B Loop, Starter & Mode A -> B",
    ),
    Page(
        path="migrations/cookbook.md",
        title="Migration Cookbook",
        nav="Migration Cookbook",
        kind="guide",
        section="Feature Guides",
        group="Zero-Downtime Migrations",
        tech_nav="Copy-Paste Recipes for Every Schema Change",
    ),
)

TESTING_GUIDE_PAGES: tuple[Page, ...] = (
    Page(
        path="guide/sql-branch-coverage.md",
        title="SQL Branch Coverage",
        nav="SQL Branch Coverage",
        kind="guide",
        section="Feature Guides",
        group="SQL Branch Coverage & Testing",
        example="sql_branch_coverage",
        wire=True,
        tech_nav="Structural SQL AST Branch Coverage, Pytest Plugin & xdist",
    ),
    Page(
        path="story/20_testing_your_app.md",
        title="Moby's Test Lab — Testing Your App",
        nav="Moby's Test Lab",
        kind="guide",
        section="Feature Guides",
        group="SQL Branch Coverage & Testing",
        clock="Launch Day · 18:00",
        example="testing_your_app",
        difficulty=2,
        features=(
            "pool.trace()",
            "tr.rtts",
            "assert_uses_index()",
            "compile()",
            "to_svg_erd()",
        ),
        pitch="Round-trip budgets, index assertions and SQL shape checks that run in CI.",
        scene="lab",
        tech_nav="1-RTT & Schema Test Lab",
        deep_dives=("tests/integration/plans/test_plans.py", "tests/README.md"),
    ),
)

ASSIMILATION_GUIDE_PAGES: tuple[Page, ...] = (
    Page(
        path="guide/coming-from-other-orms.md",
        title="Coming From Another ORM?",
        nav="Coming From Another ORM?",
        kind="guide",
        section="Assimilation",
        tech_nav="SQLAlchemy, Django, Prisma & SQLModel Map",
    ),
)
