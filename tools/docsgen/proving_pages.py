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
            "Real open-source Python backends running end-to-end on pgdorm against live "
            "PostgreSQL 18+: LangGraph Checkpointer and FastAPI-Users."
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
            "PgdormCheckpointSaver: 5 of 5 rungs green on PostgreSQL 18+."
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
            "directly on pgdorm via PgdormUserDatabase (4 of 4 rungs green)."
        ),
    ),
)
