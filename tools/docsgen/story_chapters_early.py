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
            features=("pgd.UNSET", "RETURNING OLD/NEW", "UnsafeDmlError", "UniqueViolationError"),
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
                "public_id()",
                "VIRTUAL columns",
                "partial indexes",
            ),
            pitch=(
                "Enums the database can enforce, typed codecs, UUIDv7 public IDs and PostgreSQL "
                "virtual columns."
            ),
            scene="lobby",
            tech_nav="TypeTable, Codecs & UUIDv7",
            deep_dives=(
                "tests/integration/codecs/test_codecs.py",
                "tests/integration/features/pg18/test_pg18.py",
            ),
        )
    ),
    act_page(2),
    chapter_page(
        ChapterSpec(
            number=5,
            path="05_joins_and_folios.md",
            nav="Group Bookings & Folios",
            act=2,
            clock="Week 2 · Monday 21:00",
            example="joins_and_folios",
            difficulty=3,
            features=("JOIN … USING", "JoinLintError", "link tables", "Select.include()"),
            pitch=(
                "Joins that write themselves, refuse to be ambiguous, "
                "and load parents plus children in 1 round trip."
            ),
            scene="desk",
            tech_nav="FK Joins, USING & Select.include",
            deep_dives=("tests/integration/relations/links/test_links.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=6,
            path="06_temporal_bookings.md",
            nav="No Double Bookings",
            act=2,
            clock="Week 2 · Friday 22:10",
            example="temporal_bookings",
            difficulty=3,
            features=(
                "TemporalUnique",
                "WITHOUT OVERLAPS",
                "Range[date]",
                "ExclusionViolationError",
            ),
            pitch="PostgreSQL forbids double bookings inside a temporal unique constraint.",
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
            act=2,
            clock="Week 2 · Saturday 09:30",
            example="inheritance_payments_tasks",
            difficulty=3,
            features=(
                "discriminator()",
                "single-table inheritance",
                "1:1 FK composition",
                "polymorphic loads",
            ),
            pitch="Polymorphic models backed by real foreign keys instead of magic strings.",
            scene="closet",
            tech_nav="STI Polymorphism & 1:1 Roles",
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
            act=2,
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
