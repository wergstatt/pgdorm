from docsgen.story_types import Page

FEATURE_MODEL_PAGES: tuple[Page, ...] = (
    Page(
        path="story/field_notes_type_tables_and_enums.md",
        title="TypeTable vs. ENUM Evolution",
        nav="TypeTable vs. ENUM Evolution",
        kind="guide",
        section="Feature Guides",
        group="Models, Types & Guardrails",
        clock="Post-Launch · 15:10",
        example="type_table_evolution",
        difficulty=3,
        features=(
            "TypeTable",
            "SyncTypeTable",
            "LockMode.NONE",
            "RESTRICT 23001",
            "assimilate_enums",
        ),
        pitch=(
            "Lock-free enum evolution on PostgreSQL: adding, renaming, and retiring categories "
            "via TypeTable DML vs. native CREATE TYPE ... AS ENUM rewrites."
        ),
        scene="basement",
        deep_dives=("tests/integration/docs/test_field_notes_enums.py",),
    ),
    Page(
        path="story/field_notes_schema_guardrails.md",
        title="Schema Guardrails & Null-Safe Uniqueness",
        nav="Schema Guardrails & UniqueNulls",
        kind="guide",
        section="Feature Guides",
        group="Models, Types & Guardrails",
        clock="Post-Launch · 18:15",
        example="schema_guardrails",
        difficulty=3,
        features=(
            "UniqueNulls",
            "on_delete",
            "Multi-role TypeTable FKs",
            "Topological create_all/drop_all",
            "Default-only INSERT",
        ),
        pitch=(
            "Opinionated schema seatbelts in action: mandatory on_delete, <role>_<ref_col> FK "
            "naming, NULLS [NOT] DISTINCT uniqueness, default-only INSERT, and topological DDL."
        ),
        scene="basement",
        deep_dives=("tests/integration/features/pg18/test_pg18.py",),
    ),
    Page(
        path="story/21_programmable_postgres.md",
        title="Programmable Postgres — Views, Functions & Triggers",
        nav="Views, Functions & Triggers",
        kind="guide",
        section="Feature Guides",
        group="Models, Types & Guardrails",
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
    ),
)

FEATURE_QUERY_PAGES: tuple[Page, ...] = (
    Page(
        path="story/field_notes_nested_hydration.md",
        title="Nested Hydration & Graphs (Select.include, .into & split_load)",
        nav="Nested Hydration & Graphs",
        kind="guide",
        section="Feature Guides",
        group="Queries, Joins & Hydration",
        clock="Post-Launch · 15:40",
        example="nested_hydration_and_graphs",
        difficulty=4,
        features=(
            "Select.into()",
            "LEFT JOIN SubDto | None",
            "split_load()",
            "pool.json()",
            "__slots__",
        ),
        pitch=(
            "Explicit multi-hop nested dataclass hydration in 1 RTT, avoiding M\u00d7N Cartesian "
            "traps with 2-RTT split_load() and 1-RTT pool.json()."
        ),
        scene="basement",
        deep_dives=("tests/integration/docs/test_field_notes_hydration.py",),
    ),
    Page(
        path="story/field_notes_wire_and_json.md",
        title="Wire Hydration, JSON Modes & Concierge Search",
        nav="Wire Hydration & JSON Modes",
        kind="guide",
        section="Feature Guides",
        group="Queries, Joins & Hydration",
        clock="Post-Launch · 17:00",
        example="wire_slots_and_json_modes",
        difficulty=4,
        features=(
            "Direct Slot Hydration",
            'pool.json(mode="client"|"server")',
            "copy_to_arrow()",
            "ts_match() & jsonb_path_exists()",
            "INSERT ... SELECT",
        ),
        pitch=(
            "Matching output paths to consumers: Direct Slot Hydration, Wire JSON Transcoding "
            "vs. Server JSON Aggregation, Arrow COPY, FTS/jsonpath, and INSERT ... SELECT."
        ),
        scene="basement",
        deep_dives=("tests/integration/docs/test_field_notes_wire_json.py",),
    ),
    Page(
        path="story/field_notes_search_json_and_dml.md",
        title="Search, JSONPath, LATERAL & Multi-Table DML",
        nav="Search, JSONPath & DML",
        kind="guide",
        section="Feature Guides",
        group="Queries, Joins & Hydration",
        clock="Post-Launch · 17:45",
        example="fts_jsonpath_and_dml",
        difficulty=4,
        features=(
            "ts_match() & ts_rank()",
            "jsonb_path_exists()",
            "LATERAL & QUALIFY",
            "WITHIN GROUP percentiles",
            "Data-modifying CTEs",
            "DEFERRABLE FKs",
        ),
        pitch=(
            "Full-text search, SQL/JSON path queries, LATERAL subqueries, QUALIFY, "
            "ordered-set percentiles, multi-table DML, and DEFERRABLE constraints."
        ),
        scene="basement",
    ),
    Page(
        path="story/field_notes_semi_and_anti_joins.md",
        title="Semi-Joins & Anti-Joins",
        nav="Semi-Joins & Anti-Joins",
        kind="guide",
        section="Feature Guides",
        group="Queries, Joins & Hydration",
        clock="Post-Launch · 18:45",
        example="semi_and_anti_joins",
        difficulty=3,
        features=(
            "Select.semi_join()",
            "Select.anti_join()",
            "NULL-safe NOT EXISTS",
            "Self-join Table.alias()",
            "EXPLAIN Anti Join",
        ),
        pitch=(
            "Zero-duplication existence checks and NULL-safe exclusions via Select.semi_join() "
            "and Select.anti_join(), backed by live PostgreSQL EXPLAIN proofs."
        ),
        scene="basement",
        deep_dives=("tests/integration/query/test_semi_anti_joins.py",),
    ),
    Page(
        path="story/field_notes_asof_and_knn_joins.md",
        title="Point-in-Time & Closest-K (asof_join & knn_join)",
        nav="ASOF & k-NN Joins",
        kind="guide",
        section="Feature Guides",
        group="Queries, Joins & Hydration",
        clock="Post-Launch · 19:15",
        example="asof_and_knn_joins",
        difficulty=4,
        features=(
            "Select.asof_join()",
            "Select.knn_join(k=...)",
            "Composite B-tree JoinLintError",
            "2-way UNION ALL lateral",
            "EXPLAIN zero-Sort proof",
        ),
        pitch=(
            "Point-in-time ASOF lookups and bidirectional k-NN joins in O(k log N) on plain "
            "B-tree indexes, guarded at compile time by composite-index JoinLintError."
        ),
        scene="basement",
        deep_dives=("tests/integration/query/test_asof_and_nearest_joins.py",),
    ),
)

ASSIMILATION_FIELD_NOTE_PAGES: tuple[Page, ...] = (
    Page(
        path="story/field_notes_uow_and_identity_map.md",
        title="Field Note 1 — The Phantom Guestbook (Unit of Work & Identity Map)",
        nav="Unit of Work & Identity Map",
        kind="guide",
        section="Assimilation",
        group="Field Notes · Assimilation & Design",
        clock="Post-Launch · 14:30",
        example="uow_and_identity_map",
        difficulty=4,
        features=("Patch[T]", "RETURNING OLD/NEW", "currval() 1-RTT", "by_name=True", "__slots__"),
        pitch=(
            "Why pgdorm skips Identity Maps and Unit of Work — compared live against "
            "SQLAlchemy 2 AsyncSession across four Elephant Dormitory shifts."
        ),
        scene="basement",
        deep_dives=("tests/integration/docs/test_field_notes_uow.py",),
    ),
    Page(
        path="story/field_notes_legacy_assimilation.md",
        title="Field Note 4 — Buying the Neighbouring Hostel (Legacy Assimilation)",
        nav="Legacy Assimilation",
        kind="guide",
        section="Assimilation",
        group="Field Notes · Assimilation & Design",
        clock="Post-Launch · 16:15",
        example="assimilating_legacy_hostel",
        difficulty=4,
        features=(
            "audit_schema()",
            "scaffold_from_db()",
            "CONCURRENTLY",
            "DISTINCT ON",
            "PostgresError",
        ),
        pitch=(
            "Opinionated legacy adoption: auditing, scaffolding, lock-safe online hardening, "
            "SELECT DISTINCT ON deduplication, and structured PostgresError fields."
        ),
        scene="basement",
        deep_dives=("tests/integration/docs/test_field_notes_assimilation.py",),
    ),
)

FIELD_NOTE_PAGES: tuple[Page, ...] = (
    *FEATURE_MODEL_PAGES,
    *FEATURE_QUERY_PAGES,
    *ASSIMILATION_FIELD_NOTE_PAGES,
)

STORY_CLOSER_PAGES: tuple[Page, ...] = (
    Page(
        path="story/schema_reference.md",
        title="Schema Reference",
        nav="Dormitory Schema",
        kind="ref",
        section="The Story",
    ),
)

BACKSTAGE_PAGES: tuple[Page, ...] = (
    Page(
        path="backstage/index.md",
        title="Backstage — How This Book Is Built",
        nav="How This Book Is Built",
        kind="ref",
        section="Reference",
        group="Backstage · Architecture & Verification",
    ),
    Page(
        path="backstage/architecture.md",
        title="Backstage — Architecture Map & Code Health",
        nav="Architecture & Code Health",
        kind="ref",
        section="Reference",
        group="Backstage · Architecture & Verification",
    ),
)
