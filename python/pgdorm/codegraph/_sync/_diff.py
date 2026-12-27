"""Pure-Python sync protocols, DSN resolution, workspace detection, and CoW diff calculators."""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pgdorm.codegraph._schema import BASE_WORKSPACE, ENV_DSN_VAR, ENV_WORKSPACE_VAR


class FileRecordProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def language_id(self) -> int: ...
    @property
    def content_hash(self) -> str: ...
    @property
    def size_bytes(self) -> int: ...
    @property
    def mtime_ns(self) -> int: ...
    @property
    def source_text(self) -> str: ...


class SymbolRecordProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def symbol_key(self) -> str: ...
    @property
    def kind_id(self) -> int: ...
    @property
    def language_id(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def qualified_name(self) -> str: ...
    @property
    def signature(self) -> str: ...
    @property
    def start_line(self) -> int: ...
    @property
    def end_line(self) -> int: ...
    @property
    def is_exported(self) -> bool: ...
    @property
    def metadata(self) -> tuple[tuple[str, str | int | bool], ...]: ...
    @property
    def cognitive_complexity(self) -> int | None: ...
    @property
    def param_count(self) -> int | None: ...


class EdgeRecordProto(Protocol):
    @property
    def file_path(self) -> str: ...
    @property
    def source_key(self) -> str: ...
    @property
    def target_key(self) -> str: ...
    @property
    def kind_id(self) -> int: ...
    @property
    def provenance_id(self) -> int: ...
    @property
    def line(self) -> int: ...
    @property
    def confidence(self) -> int: ...
    @property
    def detail(self) -> str: ...


class ExtractionResultProto(Protocol):
    @property
    def files(self) -> Sequence[FileRecordProto]: ...
    @property
    def symbols(self) -> Sequence[SymbolRecordProto]: ...
    @property
    def edges(self) -> Sequence[EdgeRecordProto]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncStats:
    workspace: str
    is_base: bool
    files_upserted: int
    files_tombstoned: int
    files_deleted: int
    files_unchanged: int
    symbols_written: int
    edges_written: int


@dataclass(frozen=True, kw_only=True, slots=True)
class BaseDiff:
    upsert_files: tuple[FileRecordProto, ...]
    delete_files: tuple[str, ...]
    unchanged_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class OverlayDiff:
    upsert_files: tuple[FileRecordProto, ...]
    tombstone_files: tuple[str, ...]
    delete_overlay_files: tuple[str, ...]
    unchanged_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class DeltaBatch:
    present_paths: frozenset[str]
    changed_files: tuple[FileRecordProto, ...]
    symbols: tuple[SymbolRecordProto, ...]
    edges: tuple[EdgeRecordProto, ...]


def resolve_dsn(dsn: str | None = None) -> str:
    if dsn is not None:
        cleaned = dsn.strip()
        if cleaned:
            return cleaned
        raise ValueError(f"Empty DSN; pass --dsn or set {ENV_DSN_VAR}")
    env_val = os.environ.get(ENV_DSN_VAR, "").strip()
    if env_val:
        return env_val
    raise ValueError(f"Missing CodeGraph DSN; pass --dsn or set {ENV_DSN_VAR}")


def _detect_jj_base_repo(root: Path) -> Path | None:
    repo_ptr = root / ".jj" / "repo"
    if not repo_ptr.is_file():
        return None
    try:
        raw = repo_ptr.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    target = Path(raw)
    resolved = target.resolve() if target.is_absolute() else (root / ".jj" / target).resolve()
    if resolved.name == "repo" and resolved.parent.name == ".jj":
        return resolved.parent.parent
    return None


def _detect_git_worktree_base(root: Path) -> Path | None:
    git_file = root / ".git"
    if not git_file.is_file():
        return None
    try:
        first_line = git_file.read_text(encoding="utf-8").splitlines()[0].strip()
    except OSError, IndexError:
        return None
    if not first_line.startswith("gitdir:"):
        return None
    raw = first_line[len("gitdir:") :].strip()
    if not raw:
        return None
    target = Path(raw)
    resolved = target.resolve() if target.is_absolute() else (root / target).resolve()
    if resolved.parent.name == "worktrees" and resolved.parent.parent.name == ".git":
        return resolved.parent.parent.parent
    return None


def detect_workspace_context(root: Path | None = None) -> tuple[str, str]:
    cur = (Path(root) if root is not None else Path.cwd()).resolve()
    env_ws = os.environ.get(ENV_WORKSPACE_VAR, "").strip()
    jj_base = _detect_jj_base_repo(cur)
    if jj_base is not None:
        return jj_base.name, (env_ws or cur.name)
    git_base = _detect_git_worktree_base(cur)
    if git_base is not None:
        return git_base.name, (env_ws or cur.name)
    return cur.name, (env_ws or BASE_WORKSPACE)


def compute_base_diff(
    existing: Mapping[str, str],
    incoming: Sequence[FileRecordProto],
) -> BaseDiff:
    upsert: list[FileRecordProto] = []
    seen: set[str] = set()
    unchanged = 0
    for rec in incoming:
        seen.add(rec.file_path)
        if existing.get(rec.file_path) == rec.content_hash:
            unchanged += 1
        else:
            upsert.append(rec)
    deleted = tuple(fp for fp in existing if fp not in seen)
    return BaseDiff(upsert_files=tuple(upsert), delete_files=deleted, unchanged_count=unchanged)


def compute_base_delta_diff(
    existing: Mapping[str, str],
    present_paths: frozenset[str],
    changed_files: Sequence[FileRecordProto],
) -> BaseDiff:
    upsert: list[FileRecordProto] = []
    changed_paths: set[str] = set()
    unchanged = 0
    for rec in changed_files:
        changed_paths.add(rec.file_path)
        if existing.get(rec.file_path) == rec.content_hash:
            unchanged += 1
        else:
            upsert.append(rec)
    unchanged += sum(1 for fp in present_paths if fp not in changed_paths and fp in existing)
    deleted = tuple(fp for fp in existing if fp not in present_paths)
    return BaseDiff(upsert_files=tuple(upsert), delete_files=deleted, unchanged_count=unchanged)


def _classify_overlay_file(
    rec: FileRecordProto,
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    upsert: list[FileRecordProto],
    delete_overlay: list[str],
) -> int:
    fp = rec.file_path
    base_h = base_hashes.get(fp)
    ov = overlay_rows.get(fp)
    if base_h is not None and base_h == rec.content_hash:
        if ov is not None:
            delete_overlay.append(fp)
            return 0
        return 1
    if ov is not None and not ov[1] and ov[0] == rec.content_hash:
        return 1
    upsert.append(rec)
    return 0


def _collect_overlay_deletions(
    present: set[str] | frozenset[str],
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    delete_overlay: list[str],
) -> tuple[tuple[str, ...], int]:
    tombstones: list[str] = []
    unchanged = 0
    for fp in base_hashes:
        if fp not in present:
            ov = overlay_rows.get(fp)
            if ov is not None and ov[1]:
                unchanged += 1
            else:
                tombstones.append(fp)
    for fp in overlay_rows:
        if fp not in present and fp not in base_hashes:
            delete_overlay.append(fp)
    return tuple(tombstones), unchanged


def compute_overlay_diff(
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    incoming: Sequence[FileRecordProto],
) -> OverlayDiff:
    upsert: list[FileRecordProto] = []
    delete_overlay: list[str] = []
    seen: set[str] = set()
    unchanged = 0
    for rec in incoming:
        seen.add(rec.file_path)
        unchanged += _classify_overlay_file(rec, base_hashes, overlay_rows, upsert, delete_overlay)
    tombstones, extra_unchanged = _collect_overlay_deletions(
        seen, base_hashes, overlay_rows, delete_overlay
    )
    return OverlayDiff(
        upsert_files=tuple(upsert),
        tombstone_files=tombstones,
        delete_overlay_files=tuple(delete_overlay),
        unchanged_count=unchanged + extra_unchanged,
    )


def compute_overlay_delta_diff(
    base_hashes: Mapping[str, str],
    overlay_rows: Mapping[str, tuple[str, bool]],
    present_paths: frozenset[str],
    changed_files: Sequence[FileRecordProto],
) -> OverlayDiff:
    upsert: list[FileRecordProto] = []
    delete_overlay: list[str] = []
    changed_paths: set[str] = set()
    unchanged = 0
    for rec in changed_files:
        changed_paths.add(rec.file_path)
        unchanged += _classify_overlay_file(rec, base_hashes, overlay_rows, upsert, delete_overlay)
    unchanged += sum(1 for fp in present_paths if fp not in changed_paths)
    tombstones, extra_unchanged = _collect_overlay_deletions(
        present_paths, base_hashes, overlay_rows, delete_overlay
    )
    return OverlayDiff(
        upsert_files=tuple(upsert),
        tombstone_files=tombstones,
        delete_overlay_files=tuple(delete_overlay),
        unchanged_count=unchanged + extra_unchanged,
    )
