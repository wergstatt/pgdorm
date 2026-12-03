"""Registry of Assimilation mosaic tiles: one per live onboarding case or corpus."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class AssimilationTile:
    case_rel: str
    doc_path: str
    kicker: str
    title: str
    blurb: str
    cta: str
    tone: str = "primary"
    extra_pill: str | None = None


FRAMEWORK_TILES: tuple[AssimilationTile, ...] = (
    AssimilationTile(
        case_rel="frameworks/01_pure_sql",
        doc_path="assimilation/frameworks/pure-sql.md",
        kicker="Framework 01 · Hand-Written SQL",
        title="Pure SQL",
        blurb=(
            "Plural tables, BIGSERIAL PKs, composite-PK join table, an unmanaged GIN index, "
            "and a live view rewritten atomically via the external transaction bridge."
        ),
        cta="Open Pure SQL walkthrough →",
        tone="ok",
        extra_pill="Atomic external TX",
    ),
    AssimilationTile(
        case_rel="frameworks/02_sqlalchemy",
        doc_path="assimilation/frameworks/sqlalchemy.md",
        kicker="Framework 02 · Declarative + Alembic",
        title="SQLAlchemy 2",
        blurb=(
            "Mapped classes + secondary Table('order_tags') composite PK + unindexed FKs + "
            "alembic_version preserved untouched via --ignore-table."
        ),
        cta="Open SQLAlchemy walkthrough →",
        tone="primary",
        extra_pill="alembic_version ignored",
    ),
    AssimilationTile(
        case_rel="frameworks/03_sqlmodel",
        doc_path="assimilation/frameworks/sqlmodel.md",
        kicker="Framework 03 · FastAPI / Pydantic",
        title="SQLModel",
        blurb=(
            "INT4 SERIAL PKs, VARCHAR lengths, OrderTagLink composite PK, and alembic_version "
            "assimilated into slotted pgdorm models with zero Pydantic import overhead."
        ),
        cta="Open SQLModel walkthrough →",
        tone="primary",
        extra_pill="INT4 SERIAL preserved",
    ),
    AssimilationTile(
        case_rel="frameworks/04_django",
        doc_path="assimilation/frameworks/django.md",
        kicker="Framework 04 · App-Prefixed Models",
        title="Django ORM",
        blurb=(
            "billing_* app-prefixed tables, django_migrations + django_content_type (_type!) "
            "isolated safely, existing FK indexes kept, and M2M table normalized."
        ),
        cta="Open Django walkthrough →",
        tone="primary",
        extra_pill="django_content_type safe",
    ),
    AssimilationTile(
        case_rel="frameworks/05_tortoise",
        doc_path="assimilation/frameworks/tortoise.md",
        kicker="Framework 05 · Async + Aerich",
        title="Tortoise ORM",
        blurb=(
            "INT4 SERIAL PKs, aerich ledger ignored untouched, unindexed FKs indexed online, "
            "and keyless M2M table (orders_tags) promoted with a surrogate IDENTITY PK."
        ),
        cta="Open Tortoise walkthrough →",
        tone="primary",
        extra_pill="Keyless M2M fixed",
    ),
    AssimilationTile(
        case_rel="frameworks/06_piccolo",
        doc_path="assimilation/frameworks/piccolo.md",
        kicker="Framework 06 · Singular Tables",
        title="Piccolo ORM",
        blurb=(
            "Already-singular tables with zero entity renames, naive TIMESTAMP mapped cleanly "
            "to pg.Timestamp, migration ledger ignored, and missing FK indexes added online."
        ),
        cta="Open Piccolo walkthrough →",
        tone="primary",
        extra_pill="Zero entity renames",
    ),
    AssimilationTile(
        case_rel="frameworks/07_peewee",
        doc_path="assimilation/frameworks/peewee.md",
        kicker="Framework 07 · Sync + Auto-Indexed FKs",
        title="Peewee",
        blurb=(
            "Existing FK indexes preserved untouched, migratehistory ignored, naive DateTimeField "
            "mapped to pg.Timestamp, and CompositeKey M2M promoted online."
        ),
        cta="Open Peewee walkthrough →",
        tone="primary",
        extra_pill="FK indexes kept",
    ),
)

PATTERN_TILES: tuple[AssimilationTile, ...] = (
    AssimilationTile(
        case_rel="cases/01_rails_django_plural_id",
        doc_path="assimilation/patterns/serial-to-identity.md",
        kicker="Pattern 01 · Naming & Serials",
        title="Serials, Plurals & Primary Keys",
        blurb=(
            "Rename plural tables and bare id columns to <table_name>_id, preserve BIGSERIAL "
            "or opt into IDENTITY + sync_identity_from_max(), and add missing FK indexes online."
        ),
        cta="Inspect pattern & SQL →",
        tone="ok",
    ),
    AssimilationTile(
        case_rel="cases/02_type_tables_and_naming_clash",
        doc_path="assimilation/patterns/type-tables.md",
        kicker="Pattern 02 · Lookup Namespace",
        title="TypeTables & _type Clashes",
        blurb=(
            "Promote order_statuses into an IntEnum-backed pg.TypeTable while automatically "
            "renaming a colliding regular entity table (content_type → content_kind)."
        ),
        cta="Inspect pattern & SQL →",
        tone="primary",
    ),
    AssimilationTile(
        case_rel="cases/03_unmanaged_functions_triggers_views",
        doc_path="assimilation/patterns/unmanaged-objects.md",
        kicker="Pattern 03 · Unmanaged Objects",
        title="Views, Triggers & GIN Indexes",
        blurb=(
            "Protect GIN, expression, and INCLUDE indexes from drops; export live SQL definitions "
            "for views, matviews, functions, and triggers; rewrite views atomically."
        ),
        cta="Inspect pattern & SQL →",
        tone="warn",
        extra_pill="Atomic external TX",
    ),
    AssimilationTile(
        case_rel="cases/04_types_defaults_and_constraints",
        doc_path="assimilation/patterns/types-and-defaults.md",
        kicker="Pattern 04 · Rich Types & Defaults",
        title="Native Enums, Timestamps & Defaults",
        blurb=(
            "Bind PostgreSQL ENUMs via CustomType, TIMESTAMP WITHOUT TIME ZONE via pg.Timestamp, "
            "declarative column defaults, and online VALIDATE CONSTRAINT for NOT VALID checks."
        ),
        cta="Inspect pattern & SQL →",
        tone="primary",
    ),
    AssimilationTile(
        case_rel="cases/05_composite_pk_and_cycles",
        doc_path="assimilation/patterns/composite-and-natural-pks.md",
        kicker="Pattern 05 · Key Hygiene",
        title="Composite PKs, Natural Keys & Self-Cycles",
        blurb=(
            "Promote composite-PK join tables and natural-text PKs to surrogate IDENTITY keys "
            "with pg.Unique(...), and handle self-referential parent_id foreign keys."
        ),
        cta="Inspect pattern & SQL →",
        tone="primary",
    ),
    AssimilationTile(
        case_rel="cases/07_concatenated_table_names",
        doc_path="assimilation/patterns/table-renames.md",
        kicker="Pattern 06 · Lost Word Boundaries",
        title="Renaming Concatenated Table Names",
        blurb=(
            "Turn Peewee-style ordertag / shippingaddress into order_tag / shipping_address "
            "by naming the target in the AdoptionMap; renames, PKs and FKs follow in one plan."
        ),
        cta="Inspect pattern & SQL →",
        tone="primary",
    ),
    AssimilationTile(
        case_rel="cases/06_unsupported_blockers",
        doc_path="assimilation/deal-breakers.md",
        kicker="Deal Breakers · Exit Code 3",
        title="Unsupported Features & Support Matrix",
        blurb=(
            "INHERITS table inheritance, foreign tables (FDW), non-temporal EXCLUDE constraints, "
            "multi-dimensional arrays, and composite types — plus the full rule matrix."
        ),
        cta="Review deal breakers & matrix →",
        tone="danger",
    ),
)

CORPORA_TILES: tuple[AssimilationTile, ...] = (
    AssimilationTile(
        case_rel="corpora/01_pgbench",
        doc_path="assimilation/corpora/pgbench.md",
        kicker="Corpus 01 · PostgreSQL Built-In",
        title="pgbench (TPC-B-Like)",
        blurb=(
            "4 tables, fixed-width character(84) filler columns, keyless pgbench_history. "
            "Zero-DDL bind keeps external pgbench SQL compatible while running 1-RTT pipelines."
        ),
        cta="Inspect pgbench audit & bind models →",
        tone="ok",
        extra_pill="Bind + Assimilate",
    ),
    AssimilationTile(
        case_rel="corpora/02_tpcc_derived",
        doc_path="assimilation/corpora/tpcc-derived.md",
        kicker="Corpus 02 · Order-Entry OLTP",
        title="Derived from TPC-C",
        blurb=(
            "9 tables, ordered 2- and 3-column composite PKs and composite FKs, keyless history. "
            "Zero false UNINDEXED_FK findings and atomic 1-tx assimilation with zero FK loss."
        ),
        cta="Inspect TPC-C-derived audit & bind →",
        tone="ok",
        extra_pill="0 FK drops · Atomic",
    ),
    AssimilationTile(
        case_rel="corpora/03_pagila",
        doc_path="assimilation/corpora/pagila.md",
        kicker="Corpus 03 · Rich PG Sample",
        title="Pagila (DVD Rental)",
        blurb=(
            "15 tables, partitioned payment table, native enum, domain, aggregate, triggers, "
            "tsvector, text[], and 7 views — audited safely and bound with zero DDL."
        ),
        cta="Inspect Pagila audit & bind models →",
        tone="primary",
        extra_pill="Zero-DDL Bind",
    ),
    AssimilationTile(
        case_rel="corpora/04_chinook",
        doc_path="assimilation/corpora/chinook.md",
        kicker="Corpus 04 · Media Store",
        title="Chinook",
        blurb=(
            "11 tables including media_type (_type suffix!), self-FK employee hierarchy, and "
            "composite-PK playlist_track — bound with zero DDL and full-assimilated cleanly."
        ),
        cta="Inspect Chinook audit & bind models →",
        tone="ok",
        extra_pill="media_type safe",
    ),
)
