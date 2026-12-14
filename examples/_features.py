"""Canonical feature ownership ledger for `examples/schema.py`.

Every PostgreSQL / ORM feature taught, tested, or benchmarked has a single canonical owner
table (and optional column) in `examples/schema.py`. Verified by
`tests/architecture/test_schema_consistency.py`.
"""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class FeatureOwner:
    table: str
    column: str | None = None
    note: str = ""


FEATURES: frozendict[str, FeatureOwner] = frozendict(
    {
        "identity_pk": FeatureOwner(table="Region", column="region_id"),
        "deferrable_self_fk": FeatureOwner(table="Region", column="parent_region_id"),
        "uuidv7": FeatureOwner(table="Guest", column="public_id"),
        "type_decorator": FeatureOwner(table="Guest", column="email"),
        "jsonb_dataclass": FeatureOwner(table="Guest", column="preferences"),
        "virtual_generated": FeatureOwner(table="Guest", column="full_name"),
        "array_column": FeatureOwner(table="Room", column="amenities"),
        "type_table_fk": FeatureOwner(table="Room", column="room_category_type_id"),
        "composite_unique_partial_index_check": FeatureOwner(table="Room"),
        "stored_generated": FeatureOwner(table="Charge", column="amount"),
        "temporal_pk": FeatureOwner(table="RoomAssignment"),
        "temporal_unique": FeatureOwner(table="Rate"),
        "range_date": FeatureOwner(table="Booking", column="stay"),
        "created_at_stamp": FeatureOwner(
            table="Guest", column="created_at", note="server clock on INSERT, never written"
        ),
        "updated_at_stamp": FeatureOwner(
            table="Booking", column="updated_at", note="re-stamped by every pgdorm UPDATE/MERGE"
        ),
        "many_to_many": FeatureOwner(table="BookingGuest"),
        "sti_hierarchy": FeatureOwner(table="Payment"),
        "cti_hierarchy": FeatureOwner(table="Task"),
        "optimistic_lock_and_rls": FeatureOwner(table="FrontDeskNote"),
        "range_partitioning": FeatureOwner(table="DoorEvent", column="scanned_at"),
        "temp_staging": FeatureOwner(table="StageGuestFeed"),
        "fts_jsonpath_and_archive": FeatureOwner(table="GuestReview", column="body"),
        "dml_archive": FeatureOwner(table="GuestReviewArchive"),
        "open_cti_multi_level": FeatureOwner(
            table="RoomFixture", note="Bath -> MudBath chain; TrunkShower overlaps as a second role"
        ),
        "list_partitioning": FeatureOwner(table="SecurityAlert", column="wing"),
        "hash_partitioning": FeatureOwner(table="KeycardIssue", column="guest_id"),
        "abstract_mixin": FeatureOwner(
            table="SecurityAlert", column="logged_by", note="SecurityDeskLog mixin"
        ),
        "read_only_relation": FeatureOwner(
            table="DoorEventDefault", note="DoorEvent's catch-all partition"
        ),
        "composite_fk_set_null_columns": FeatureOwner(table="StayQuote", column="rate_plan_id"),
        "sql_view": FeatureOwner(
            table="DormitoryHeadcount", note="pg.View rollup over desk.booking"
        ),
        "materialized_view": FeatureOwner(
            table="DormitoryRevenue",
            note="pg.MaterializedView with unique index for CONCURRENTLY refresh",
        ),
        "sql_function_expression_index": FeatureOwner(
            table="Guest",
            column="last_name",
            note="@pg.function immutable_unaccent + GIN gin_trgm_ops expression index",
        ),
        "sql_function_begin_atomic": FeatureOwner(
            table="Rate",
            column="nightly_price",
            note="@pg.function nightly_price BEGIN ATOMIC scalar lookup",
        ),
        "trigger_presets_immutable_stamp": FeatureOwner(
            table="Booking",
            column="reference_code",
            note="pg.triggers.immutable_columns + pg.triggers.stamp",
        ),
        "trigger_preset_forbid": FeatureOwner(
            table="GuestReviewArchive", note="pg.triggers.forbid append-only archive"
        ),
        "trigger_plpgsql_custom": FeatureOwner(
            table="SecurityShift",
            column="closed_at",
            note="closed_shift_guard @pg.trigger_function on SecurityDeskLog",
        ),
        "unlogged_table": FeatureOwner(
            table="RoomAvailability",
            note="OpsTable with unlogged=True ephemeral availability cache",
        ),
    }
)
