"""Pure incremental and Copy-on-Write overlay diff computation."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.codegraph._sync._protocols import FileRecordProto


@dataclass(frozen=True, kw_only=True, slots=True)
class BaseDiff:
    """File-level change plan for the base (`main`) workspace."""

    upsert_files: tuple[FileRecordProto, ...]
    delete_files: tuple[str, ...]
    unchanged_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class OverlayDiff:
    """File-level Copy-on-Write delta plan for a secondary workspace."""

    upsert_files: tuple[FileRecordProto, ...]
    tombstone_files: tuple[str, ...]
    delete_overlay_files: tuple[str, ...]
    unchanged_count: int


def compute_base_diff(
    existing_hashes: Mapping[str, str],
    incoming: Sequence[FileRecordProto],
) -> BaseDiff:
    """Compare existing `main` hashes against incoming extracted files."""
    incoming_paths: set[str] = set()
    to_upsert: list[FileRecordProto] = []
    unchanged = 0
    for rec in incoming:
        incoming_paths.add(rec.file_path)
        if existing_hashes.get(rec.file_path) == rec.content_hash:
            unchanged += 1
        else:
            to_upsert.append(rec)
    to_delete = tuple(sorted(fp for fp in existing_hashes if fp not in incoming_paths))
    return BaseDiff(
        upsert_files=tuple(to_upsert),
        delete_files=to_delete,
        unchanged_count=unchanged,
    )


def _classify_overlay_incoming(
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    incoming: Sequence[FileRecordProto],
) -> tuple[set[str], list[FileRecordProto], list[str], int]:
    incoming_paths: set[str] = set()
    to_upsert: list[FileRecordProto] = []
    to_delete: list[str] = []
    unchanged = 0
    for rec in incoming:
        fp = rec.file_path
        incoming_paths.add(fp)
        base_hash = base_hashes.get(fp)
        overlay = overlay_rows.get(fp)
        if base_hash is not None and base_hash == rec.content_hash:
            if overlay is not None:
                to_delete.append(fp)
            else:
                unchanged += 1
        elif overlay == (rec.content_hash, False):
            unchanged += 1
        else:
            to_upsert.append(rec)
    return incoming_paths, to_upsert, to_delete, unchanged


def _collect_overlay_removals(
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    incoming_paths: set[str],
) -> tuple[list[str], list[str], int]:
    to_tombstone: list[str] = []
    extra_delete: list[str] = []
    unchanged = 0
    for fp in sorted(base_hashes):
        if fp in incoming_paths:
            continue
        overlay = overlay_rows.get(fp)
        if overlay is not None and overlay[1]:
            unchanged += 1
        else:
            to_tombstone.append(fp)
    for fp in sorted(overlay_rows):
        if fp not in base_hashes and fp not in incoming_paths:
            extra_delete.append(fp)
    return to_tombstone, extra_delete, unchanged


def compute_overlay_diff(
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    incoming: Sequence[FileRecordProto],
) -> OverlayDiff:
    """Compute minimal CoW overlay rows relative to `main`, tombstones, and reverts."""
    incoming_paths, to_upsert, to_delete, unchanged_in = _classify_overlay_incoming(
        base_hashes, overlay_rows, incoming
    )
    to_tombstone, extra_delete, unchanged_out = _collect_overlay_removals(
        base_hashes, overlay_rows, incoming_paths
    )
    return OverlayDiff(
        upsert_files=tuple(to_upsert),
        tombstone_files=tuple(to_tombstone),
        delete_overlay_files=tuple(sorted(set(to_delete) | set(extra_delete))),
        unchanged_count=unchanged_in + unchanged_out,
    )
