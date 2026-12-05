from docsgen.story_types import Page

FIELD_NOTE_PAGES: tuple[Page, ...] = (
    Page(
        path="story/field_notes_uow_and_identity_map.md",
        title="Field Note 1 — The Phantom Guestbook (Unit of Work & Identity Map)",
        nav="1 · Unit of Work & Identity Map",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        path="story/field_notes_type_tables_and_enums.md",
        title="Field Note 2 — The Retired Room Category (TypeTable vs. ENUM Evolution)",
        nav="2 · TypeTable vs. ENUM Evolution",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        path="story/field_notes_nested_hydration.md",
        title="Field Note 3 — One Trip Through Seven Tables (Nested .into() & split_load)",
        nav="3 · Nested Hydration & Graphs",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        path="story/field_notes_legacy_assimilation.md",
        title="Field Note 4 — Buying the Neighbouring Hostel (Legacy Assimilation)",
        nav="4 · Legacy Assimilation",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
    Page(
        path="story/field_notes_wire_and_json.md",
        title=(
            "Field Note 5 — Straight From the Wire (Slot Hydration, JSON Modes & Concierge Search)"
        ),
        nav="5 · Wire Hydration & JSON Modes",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        title="Field Note 6 — Search, JSONPath, LATERAL & Multi-Table DML",
        nav="6 · Search, JSONPath & DML",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        path="story/field_notes_schema_guardrails.md",
        title="Field Note 7 — Seatbelts On (Schema Guardrails & Null-Safe Uniqueness)",
        nav="7 · Schema Guardrails & UniqueNulls",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        path="story/field_notes_semi_and_anti_joins.md",
        title="Field Note 8 — Who's Actually Checked In? (Semi-Joins & Anti-Joins)",
        nav="8 · Semi-Joins & Anti-Joins",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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
        title="Field Note 9 — Point-in-Time & Closest-K (asof_join & knn_join)",
        nav="9 · ASOF & k-NN Joins",
        kind="guide",
        section="The Story",
        group="Field Notes · ORM Design",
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

HALL_OF_SHAME_PAGE = Page(
    path="story/hall_of_shame.md",
    title="Zero-SQL Hall of Shame",
    nav="Zero-SQL Hall of Shame",
    kind="guide",
    section="The Story",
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
    scene="basement",
    tech_nav="6 Gnarly 1-RTT PG Queries",
)

STORY_CLOSER_PAGES: tuple[Page, ...] = (
    Page(
        path="story/schema_reference.md",
        title="Schema Reference",
        nav="Dormitory Schema",
        kind="ref",
        section="The Story",
    ),
    HALL_OF_SHAME_PAGE,
)

BACKSTAGE_PAGES: tuple[Page, ...] = (
    Page(
        path="backstage/index.md",
        title="Backstage — How This Book Is Built",
        nav="How This Book Is Built",
        kind="ref",
        section="Backstage",
    ),
    Page(
        path="backstage/architecture.md",
        title="Backstage — Architecture Map & Code Health",
        nav="Architecture & Code Health",
        kind="ref",
        section="Backstage",
    ),
)
