from docsgen.renovation_pages import RENOVATION_PAGES
from docsgen.story_acts import ACTS
from docsgen.story_types import ChapterSpec, Page


def chapter_page(spec: ChapterSpec) -> Page:
    return spec.to_page(dir_prefix="story")


def act_page(n: int, *, path: str | None = None) -> Page:
    a = ACTS[n - 1]
    return Page(
        path=path or f"story/act{n}/index.md",
        title=f"{a.label} — {a.title}",
        nav=f"{a.label} · {a.title}",
        kind="act",
        section="The Story",
        act=n,
        clock=a.period,
        scene=a.scene,
        tech_nav=a.tech_nav,
    )


STORY_EARLY_PAGES: tuple[Page, ...] = (
    Page(
        path="story/index.md",
        title="Story Map",
        nav="Story Map",
        kind="story-map",
        section="The Story",
    ),
    Page(
        path="story/cast.md",
        title="Cast of Characters",
        nav="Cast",
        kind="ref",
        section="The Story",
    ),
    Page(
        path="story/00_prologue.md",
        title="Prologue — Night Shift Begins",
        nav="Prologue",
        kind="prologue",
        section="The Story",
        clock="Friday · 23:45",
        scene="basement",
    ),
    act_page(1),
    chapter_page(
        ChapterSpec(
            number=1,
            path="01_hello_dorm.md",
            nav="First Check-In",
            act=1,
            clock="Night 1 · 00:05",
            example="hello_dorm",
            difficulty=1,
            features=(
                "create_all()",
                "insert().returning()",
                "one_or_none()",
                "update().set()",
                "delete()",
            ),
            pitch=(
                "Insert a row and get the ID, UUIDv7, defaults and computed columns "
                "back in the same round trip."
            ),
            scene="lobby",
            tech_nav="INSERT RETURNING & CRUD",
            deep_dives=("tests/integration/crud/test_quickstart.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=2,
            path="02_patch_and_returning.md",
            nav="Partial Updates & Guardrails",
            act=1,
            clock="Night 1 · 00:40",
            example="patch_and_returning",
            difficulty=2,
            features=("pg.UNSET", "RETURNING OLD/NEW", "UnsafeDmlError", "UniqueViolationError"),
            pitch=(
                "PATCH semantics that never wipe a column by accident, "
                "and a DELETE that refuses to delete everything."
            ),
            scene="lobby",
            tech_nav="Partial PATCH & Guardrails",
            deep_dives=("tests/integration/crud/test_quickstart.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=3,
            path="03_bulk_insert_and_upsert.md",
            nav="The 01:00 Herd",
            act=1,
            clock="Night 1 · 01:00",
            example="bulk_insert_and_upsert",
            difficulty=2,
            features=(
                "insert_many()",
                "UNNEST WITH ORDINALITY",
                "in_any() → = ANY($1)",
                "on_conflict_do_update()",
            ),
            pitch=(
                "Insert 3 or 3,000 rows with one SQL text, one prepared statement "
                "and one round trip."
            ),
            scene="lobby",
            tech_nav="UNNEST Bulk Insert & Upsert",
            deep_dives=("tests/integration/crud/test_quickstart.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=4,
            path="04_column_types_and_ddl.md",
            nav="A Mammoth at the Kiosk",
            act=1,
            clock="Night 1 · 02:30",
            example="column_types_and_ddl",
            difficulty=2,
            features=(
                "TypeTable",
                "TypeDecorator",
                "uuidv7()",
                "VIRTUAL columns",
                "Jsonb[T]",
                "partial indexes",
            ),
            pitch=(
                "Enums the database can enforce, typed JSONB, UUIDv7 and PostgreSQL "
                "virtual columns."
            ),
            scene="lobby",
            tech_nav="TypeTable, JSONB & UUIDv7",
            deep_dives=(
                "tests/integration/codecs/test_codecs.py",
                "tests/integration/features/pg18/test_pg18.py",
            ),
        )
    ),
    *RENOVATION_PAGES,
    chapter_page(
        ChapterSpec(
            number=19,
            path="19_online_migrations.md",
            nav="Renovating While Open",
            act=2,
            clock="Launch Day · 12:00",
            example="online_migrations",
            difficulty=4,
            features=(
                "plan_migration()",
                "sync_schema()",
                "check_drift()",
                "CONCURRENTLY",
                "NOT VALID",
            ),
            pitch=(
                "Schema changes planned into lock-friendly steps, applied while the lobby "
                "stays open."
            ),
            scene="launch",
            tech_nav="Lock-Safe Online Migrations",
            deep_dives=(
                "tests/integration/migrations/test_sync_lifecycle.py",
                "tests/integration/migrations/test_online_ddl_and_hazards.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=21,
            path="21_programmable_postgres.md",
            nav="Views, Functions & Triggers",
            act=3,
            clock="Year 2 · Ops · 10:00",
            example="programmable_postgres",
            difficulty=3,
            features=(
                "pg.View / MaterializedView",
                "@pg.function BEGIN ATOMIC",
                "pg.plpgsql & pg.triggers.*",
                "pool.refresh(concurrently=True)",
            ),
            pitch=(
                "Views, CONCURRENTLY-refreshed materialized views, typed SQL functions with GIN "
                "trigram expression indexes, and PL/pgSQL triggers."
            ),
            scene="office",
            tech_nav="Views, Functions & Triggers",
            deep_dives=(
                "tests/integration/view/test_view_live.py",
                "tests/integration/routine/test_routine_pg.py",
                "tests/integration/trigger/test_trigger_pg.py",
            ),
        )
    ),
    act_page(4, path="story/act2/index.md"),
    chapter_page(
        ChapterSpec(
            number=5,
            path="05_joins_and_folios.md",
            nav="Group Bookings & Folios",
            act=4,
            clock="Week 2 · Monday 21:00",
            example="joins_and_folios",
            difficulty=3,
            features=("JOIN … USING", "JoinLintError", "link tables", "split_load()"),
            pitch=(
                "Joins that write themselves, refuse to be ambiguous, "
                "and load parents plus children in 2 round trips."
            ),
            scene="desk",
            tech_nav="FK Joins, USING & split_load",
            deep_dives=("tests/integration/relations/links/test_links.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=6,
            path="06_temporal_bookings.md",
            nav="No Double Bookings",
            act=4,
            clock="Week 2 · Friday 22:10",
            example="temporal_bookings",
            difficulty=3,
            features=(
                "TemporalPrimaryKey",
                "WITHOUT OVERLAPS",
                "Range[date]",
                "ExclusionViolationError",
            ),
            pitch="PostgreSQL makes double bookings impossible inside the primary key itself.",
            scene="desk",
            tech_nav="WITHOUT OVERLAPS Ranges",
            deep_dives=("tests/integration/features/pg18/test_pg18.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=7,
            path="07_inheritance_payments_tasks.md",
            nav="Payments & Chores",
            act=4,
            clock="Week 2 · Saturday 09:30",
            example="inheritance_payments_tasks",
            difficulty=3,
            features=(
                "discriminator()",
                "single-table inheritance",
                "class-table inheritance",
                "polymorphic loads",
            ),
            pitch="Polymorphic models backed by real foreign keys instead of magic strings.",
            scene="closet",
            tech_nav="STI & CTI Polymorphism",
            deep_dives=(
                "tests/integration/models/inheritance/test_inheritance.py",
                "tests/integration/models/grid/test_grid.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=8,
            path="08_transactions_locks_queue.md",
            nav="The 3 AM Task Board",
            act=4,
            clock="Week 2 · Sunday 03:00",
            example="transactions_locks_queue",
            difficulty=4,
            features=(
                "savepoint()",
                "advisory_xact_lock()",
                "retry_transaction()",
                "SKIP LOCKED",
                "LISTEN/NOTIFY",
            ),
            pitch=(
                "A transactional work queue with no broker: "
                "PostgreSQL does the locking and the messaging."
            ),
            scene="closet",
            tech_nav="Locks, SKIP LOCKED & NOTIFY",
            deep_dives=("tests/integration/runtime/listen/test_listen.py",),
        )
    ),
)
