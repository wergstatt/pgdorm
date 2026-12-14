from docsgen.story_types import Act

ACTS: tuple[Act, ...] = (
    Act(
        number=1,
        title="The First Night",
        period="Night 1",
        tagline=(
            "A spreadsheet just crashed under a mammoth. Put the hostel into PostgreSQL by dawn "
            "across explicit core and desk schemas."
        ),
        scene="lobby",
        erd="act1",
        tech_nav="Typed CRUD, Bulk & DDL",
    ),
    Act(
        number=2,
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
        number=3,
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
        number=4,
        title="Zero-Copy Arrow, Lakehouse, APIs & Online Evolution",
        period="Launch Day",
        tagline=(
            "Zero-copy Arrow/Polars, DuckDB/Parquet Reverse ETL, FastAPI Create/Patch & wire JSON, "
            "and lock-safe online migrations."
        ),
        scene="launch",
        erd="full",
        tech_nav="Arrow, DuckDB, FastAPI & Online DDL",
    ),
)
