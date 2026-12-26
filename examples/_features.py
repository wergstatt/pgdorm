"""Canonical feature ownership ledger for `examples/schema.py`.

Every PostgreSQL / ORM feature taught, tested, or benchmarked has a single canonical owner
table (and optional column) in `examples/schema.py`. Verified by
`tests/architecture/test_schema_consistency.py`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, kw_only=True, slots=True)
class FeatureOwner:
    table: str
    column: str | None = None
    note: str = ""


FEATURES: Mapping[str, FeatureOwner] = MappingProxyType(
    {
        "identity_pk": FeatureOwner(table="Region", column="region_id"),
        "deferrable_self_fk": FeatureOwner(table="Region", column="parent_region_id"),
        "public_id_uuidv7": FeatureOwner(table="Guest", column="public_id"),
        "type_decorator": FeatureOwner(table="Guest", column="email"),
        "relational_preferences": FeatureOwner(
            table="Guest",
            column="reinforced_floor",
            note="Typed relational boolean/text columns instead of opaque JSONB blobs",
        ),
        "virtual_generated": FeatureOwner(table="Guest", column="full_name"),
        "expression_index_trgm": FeatureOwner(
            table="Guest",
            column="last_name",
            note="GIN gin_trgm_ops expression index on lower(last_name)",
        ),
        "array_column": FeatureOwner(table="Room", column="amenities"),
        "type_table_fk": FeatureOwner(table="Room", column="room_category_type_id"),
        "composite_unique_partial_index_check": FeatureOwner(table="Room"),
        "stored_generated": FeatureOwner(table="Charge", column="amount"),
        "temporal_unique_room": FeatureOwner(
            table="RoomAssignment",
            note="BIGINT identity PK with PG 18 TemporalUnique (room_id, stay WITHOUT OVERLAPS)",
        ),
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
        "sti_task_queue": FeatureOwner(
            table="Task", note="STI Task -> CleaningTask / MaintenanceTask"
        ),
        "optimistic_lock_and_rls": FeatureOwner(table="FrontDeskNote"),
        "range_partitioning": FeatureOwner(table="DoorEvent", column="scanned_at"),
        "temp_staging": FeatureOwner(table="StageGuestFeed"),
        "fts_and_archive": FeatureOwner(table="GuestReview", column="body"),
        "review_tags_include": FeatureOwner(
            table="GuestReviewTag", note="1:N relational tags loaded via 1-RTT Select.include()"
        ),
        "dml_archive": FeatureOwner(table="GuestReviewArchive"),
        "one_to_one_composition": FeatureOwner(
            table="RoomFixture",
            note=(
                "1:1 unique FK composition: Bath -> MudBath chain; "
                "TrunkShower overlaps as a second role"
            ),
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
        "unlogged_table": FeatureOwner(
            table="RoomAvailability",
            note="OpsTable with unlogged=True ephemeral availability cache",
        ),
    }
)
