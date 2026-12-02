from docsgen.story_types import Page

GUIDE_PAGES: tuple[Page, ...] = (
    Page(
        path="guide/first-shift.md",
        title="Before Your First Shift",
        nav="Before Your First Shift",
        kind="guide",
        section="Get Started",
        tech_nav="60-Second Quickstart & 5 House Rules",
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
        path="guide/coming-from-other-orms.md",
        title="Coming From Another ORM?",
        nav="Coming From Another ORM?",
        kind="guide",
        section="Get Started",
        tech_nav="SQLAlchemy, Django, Prisma & SQLModel Map",
    ),
    Page(
        path="guide/hall-of-shame.md",
        title="Zero-SQL Hall of Shame",
        nav="Zero-SQL Hall of Shame",
        kind="guide",
        section="Get Started",
        example="hall_of_shame",
        wire=True,
        difficulty=4,
        features=(
            "generate_series() + FILTER",
            "Gap-and-Island Windows",
            "Recursive CTE + CUBE",
            "FTS + JSONPath Hybrid",
            "SKIP LOCKED + Write CTE",
            "LATERAL + PERCENTILE_CONT",
        ),
        pitch=(
            "Six gnarly production PostgreSQL queries that ORMs normally punt to raw SQL — "
            "all expressed 100% typed in pgdorm."
        ),
        tech_nav="6 Gnarly PostgreSQL Queries in 100% Typed Python",
    ),
    Page(
        path="guide/library-authors.md",
        title="Building Libraries on pgdorm",
        nav="Building Libraries on pgdorm",
        kind="guide",
        section="Get Started",
        tech_nav="Registries, Protocols, Migrations & Testing",
    ),
    Page(
        path="guide/cloud-postgres.md",
        title="Cloud & Managed Postgres",
        nav="Cloud & Managed Postgres",
        kind="guide",
        section="Get Started",
        tech_nav="PgBouncer, Transaction Pooling & Cloud Setup",
    ),
)
