"""Proving Grounds entries of the docs nav (spliced into `story.PAGES`)."""

from docsgen.story_types import Page

PROVING_PAGES: tuple[Page, ...] = (
    Page(
        path="proving/index.md",
        title="Proving Grounds — Drop-In Python Backends on Live PostgreSQL 18+",
        nav="Proving Grounds",
        kind="ref",
        section="Proving Grounds",
        description=(
            "Five real open-source Python backends running end-to-end on pgdorm against live "
            "PostgreSQL 18+: LangGraph Checkpointer, LangGraph Store, FastAPI-Users, "
            "APScheduler 4, and Python eventsourcing."
        ),
    ),
    Page(
        path="proving/langgraph.md",
        title="LangGraph Checkpointer on pgdorm — 1-RTT Agent State & Lineage",
        nav="LangGraph Checkpointer",
        kind="ref",
        section="Proving Grounds",
        group="Case Studies",
        description=(
            "Real LangGraph StateGraph workflows running end-to-end on pgdorm via "
            "PgdormCheckpointSaver: 1-RTT aput and zero-N+1 history on PostgreSQL 18+."
        ),
    ),
    Page(
        path="proving/langgraph-store.md",
        title="LangGraph Store on pgdorm — 1-RTT Fused abatch Long-Term Memory",
        nav="LangGraph Store",
        kind="ref",
        section="Proving Grounds",
        group="Case Studies",
        description=(
            "Real LangGraph StateGraph long-term memory on pgdorm via PgdormStore(BaseStore): "
            "fusing UNNEST PutOp + GetOp + SearchOp + ListNamespacesOp into 1 wire RTT."
        ),
    ),
    Page(
        path="proving/fastapi-users.md",
        title="FastAPI-Users on pgdorm — Real Auth & JWT Endpoints via BaseUserDatabase",
        nav="FastAPI-Users",
        kind="ref",
        section="Proving Grounds",
        group="Case Studies",
        description=(
            "FastAPI-Users running real registration, JWT login, and /users/me endpoints "
            "directly on pgdorm via PgdormUserDatabase."
        ),
    ),
    Page(
        path="proving/apscheduler.md",
        title="APScheduler 4 on pgdorm — 1-RTT release_job, SKIP LOCKED & LISTEN/NOTIFY",
        nav="APScheduler 4",
        kind="ref",
        section="Proving Grounds",
        group="Case Studies",
        description=(
            "Real APScheduler 4 AsyncScheduler running on pgdorm via PgdormDataStore + "
            "PgdormEventBroker: 1-RTT release_job pipeline, SKIP LOCKED leases, and TypeTables."
        ),
    ),
    Page(
        path="proving/eventsourcing.md",
        title="Python eventsourcing on pgdorm — 1-RTT UNNEST Event Store & Keyset Log",
        nav="Python eventsourcing",
        kind="ref",
        section="Proving Grounds",
        group="Case Studies",
        description=(
            "Real eventsourcing.application.Application aggregate lifecycle on pgdorm via "
            "PgdormApplicationRecorder: 1-RTT UNNEST append and 1-RTT keyset notification log."
        ),
    ),
)
