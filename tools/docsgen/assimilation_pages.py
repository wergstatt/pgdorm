"""Registry entries for the Assimilation section (`docs/assimilation/**`)."""

from docsgen.story_types import Page

ASSIMILATION_PAGES: tuple[Page, ...] = (
    Page(
        path="assimilation/index.md",
        title="Assimilation — Migrating Existing PostgreSQL Databases",
        nav="Assimilation",
        kind="ref",
        section="Assimilation",
    ),
    *(
        Page(
            path=f"assimilation/frameworks/{slug}.md",
            title=f"Assimilating {label}",
            nav=label,
            kind="ref",
            section="Assimilation",
            group="By Source Framework",
        )
        for slug, label in (
            ("pure-sql", "Pure SQL"),
            ("sqlalchemy", "SQLAlchemy 2"),
            ("sqlmodel", "SQLModel"),
            ("django", "Django ORM"),
            ("tortoise", "Tortoise ORM"),
            ("piccolo", "Piccolo ORM"),
            ("peewee", "Peewee"),
        )
    ),
    Page(
        path="assimilation/patterns/serial-to-identity.md",
        title="Serials, Plural Tables & Primary Keys",
        nav="Serials, Plurals & PKs",
        kind="ref",
        section="Assimilation",
        group="Hard Patterns (Pure SQL)",
    ),
    Page(
        path="assimilation/patterns/type-tables.md",
        title="TypeTables & _type Naming Clashes",
        nav="TypeTables & _type Clashes",
        kind="ref",
        section="Assimilation",
        group="Hard Patterns (Pure SQL)",
    ),
    Page(
        path="assimilation/patterns/unmanaged-objects.md",
        title="Views, Triggers, Functions & GIN Indexes",
        nav="Views, Triggers & GIN Indexes",
        kind="ref",
        section="Assimilation",
        group="Hard Patterns (Pure SQL)",
    ),
    Page(
        path="assimilation/patterns/types-and-defaults.md",
        title="Native Enums, Timestamps & Defaults",
        nav="Enums, Timestamps & Defaults",
        kind="ref",
        section="Assimilation",
        group="Hard Patterns (Pure SQL)",
    ),
    Page(
        path="assimilation/patterns/composite-and-natural-pks.md",
        title="Composite PKs, Natural Keys & Self-Cycles",
        nav="Composite & Natural PKs",
        kind="ref",
        section="Assimilation",
        group="Hard Patterns (Pure SQL)",
    ),
    Page(
        path="assimilation/patterns/table-renames.md",
        title="Renaming Concatenated Table Names",
        nav="Renaming Table Names",
        kind="ref",
        section="Assimilation",
        group="Hard Patterns (Pure SQL)",
    ),
    Page(
        path="assimilation/deal-breakers.md",
        title="Deal Breakers & Support Matrix",
        nav="Deal Breakers & Matrix",
        kind="ref",
        section="Assimilation",
    ),
    Page(
        path="assimilation/corpora/pgbench.md",
        title="Benchmark Schema · pgbench (TPC-B-Like)",
        nav="pgbench (TPC-B-Like)",
        kind="ref",
        section="Assimilation",
        group="Real-World Benchmark Schemas",
    ),
    Page(
        path="assimilation/corpora/tpcc-derived.md",
        title="Benchmark Schema · Derived from TPC-C",
        nav="Derived from TPC-C",
        kind="ref",
        section="Assimilation",
        group="Real-World Benchmark Schemas",
    ),
    Page(
        path="assimilation/corpora/pagila.md",
        title="Benchmark Schema · Pagila",
        nav="Pagila (DVD Rental)",
        kind="ref",
        section="Assimilation",
        group="Real-World Benchmark Schemas",
    ),
    Page(
        path="assimilation/corpora/chinook.md",
        title="Benchmark Schema · Chinook",
        nav="Chinook (Media Store)",
        kind="ref",
        section="Assimilation",
        group="Real-World Benchmark Schemas",
    ),
)
