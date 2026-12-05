from docsgen.story_types import Act

ACTS: tuple[Act, ...] = (
    Act(
        number=1,
        label_override="Foundation",
        title="The First Night",
        period="Night 1",
        tagline=(
            "A spreadsheet just crashed under a mammoth. Put the hostel into PostgreSQL by dawn "
            "across explicit core and front_desk schemas."
        ),
        scene="lobby",
        erd="act1",
        tech_nav="Typed CRUD, Bulk & DDL",
    ),
    Act(
        number=2,
        label_override="Path 1",
        title="Schema Evolution & Zero-Downtime Migrations",
        period="Year 2",
        tagline=(
            "Diff live pg_catalog, expand online DDL with CONCURRENTLY & NOT VALID, ship signed "
            "versioned migrations, survive PgBouncer locks, and adopt legacy schemas."
        ),
        scene="office",
        erd="renovated",
        tech_nav="Online DDL, Versioned Apps & Drift",
    ),
    Act(
        number=3,
        label_override="Path 2",
        title="Programmable Postgres",
        period="Year 2 · Ops",
        tagline=(
            "Views, CONCURRENTLY-refreshed materialized views, BEGIN ATOMIC SQL functions, "
            "GIN trigram expression indexes, and typed PL/pgSQL triggers."
        ),
        scene="office",
        tech_nav="Views, Functions & Triggers",
    ),
    Act(
        number=4,
        label_override="Path 3",
        title="Relational Modeling, Concurrency & Queues",
        period="Week 2",
        tagline=(
            "Group bookings, double-booked penthouses, three ways to pay and a task board at 3 AM."
        ),
        scene="closet",
        erd="act2",
        tech_nav="Joins, Temporal Keys & Locks",
    ),
    Act(
        number=5,
        label_override="Path 4",
        title="High-Throughput Wire, Queries & Analytics",
        period="Month 2-6",
        tagline=(
            "Keyset pagination, 1-RTT pipelining, ROLLUP & recursive CTEs, pg_temp MERGE, "
            "RLS behind PgBouncer, and monthly partitioning."
        ),
        scene="cafe",
        erd="act4",
        tech_nav="Pipelines, Analytics, RLS & Partitions",
    ),
    Act(
        number=6,
        label_override="Path 5",
        title="Zero-Copy Arrow, Lakehouse & Web APIs",
        period="Launch Day",
        tagline=(
            "Zero-copy Arrow/Polars, DuckDB/Parquet Reverse ETL, FastAPI Create/Patch & wire JSON, "
            "and 1-RTT plan testing."
        ),
        scene="launch",
        erd="full",
        tech_nav="Arrow, DuckDB, FastAPI & Tests",
    ),
)
