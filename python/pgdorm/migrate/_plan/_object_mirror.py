"""Canonical on-disk SQL mirror for programmable PostgreSQL objects."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pgdorm.migrate._catalog import (
    SchemaSnapshot,
    identity_args_sig8,
    sql_body_sha256,
)

type ObjectMirrorKind = Literal["functions", "triggers", "views"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectMirrorSyncResult:
    written: tuple[Path, ...]
    removed: tuple[Path, ...]
    unchanged: tuple[Path, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectMirrorDrift:
    path: Path
    kind: Literal["missing", "modified", "extra"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectMirrorCheckResult:
    drifts: tuple[ObjectMirrorDrift, ...]

    @property
    def in_sync(self) -> bool:
        return not self.drifts


def object_mirror_path(
    migrations_dir: Path | str,
    *,
    schema: str,
    kind: ObjectMirrorKind,
    name: str,
    identity: str = "",
) -> Path:
    """Return `<migrations_dir>/objects/<schema>/<kind>/<name>__<sig8>.sql`."""
    sig8 = identity_args_sig8(identity)
    return Path(migrations_dir) / "objects" / schema / kind / f"{name}__{sig8}.sql"


def _canonical_sql_content(sql: str) -> str:
    body = sql.strip()
    if body and not body.endswith(";"):
        body = f"{body};"
    return f"{body}\n" if body else ""


def canonical_object_files(
    snapshot: SchemaSnapshot,
    migrations_dir: Path | str,
) -> dict[Path, str]:
    """Compute the deterministic map of canonical mirror paths -> normalized SQL text."""
    files: dict[Path, str] = {}
    for fn in sorted(snapshot.functions, key=lambda f: f.key):
        path = object_mirror_path(
            migrations_dir,
            schema=fn.schema,
            kind="functions",
            name=fn.name,
            identity=fn.identity_args,
        )
        files[path] = _canonical_sql_content(fn.definition)
    for view in sorted(snapshot.views, key=lambda v: v.key):
        path = object_mirror_path(
            migrations_dir,
            schema=view.schema,
            kind="views",
            name=view.name,
            identity="materialized" if view.materialized else "",
        )
        files[path] = _canonical_sql_content(view.definition)
    for trg in sorted(snapshot.triggers, key=lambda t: t.key):
        path = object_mirror_path(
            migrations_dir,
            schema=trg.schema,
            kind="triggers",
            name=trg.name,
            identity=trg.table,
        )
        files[path] = _canonical_sql_content(trg.definition)
    return files


def _existing_mirror_files(migrations_dir: Path | str) -> set[Path]:
    root = Path(migrations_dir) / "objects"
    if not root.is_dir():
        return set()
    return {p for p in root.rglob("*.sql") if p.is_file()}


def sync_object_mirror(
    snapshot: SchemaSnapshot,
    migrations_dir: Path | str,
    *,
    prune: bool = True,
) -> ObjectMirrorSyncResult:
    """Write canonical SQL object mirror files and optionally prune stale files."""
    desired = canonical_object_files(snapshot, migrations_dir)
    existing = _existing_mirror_files(migrations_dir)
    written: list[Path] = []
    unchanged: list[Path] = []
    removed: list[Path] = []

    for path, content in sorted(desired.items()):
        if path.is_file() and sql_body_sha256(path.read_text(encoding="utf-8")) == sql_body_sha256(
            content
        ):
            unchanged.append(path)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)

    if prune:
        for extra in sorted(existing - set(desired)):
            extra.unlink()
            removed.append(extra)

    return ObjectMirrorSyncResult(
        written=tuple(written),
        removed=tuple(removed),
        unchanged=tuple(unchanged),
    )


def check_object_mirror(
    snapshot: SchemaSnapshot,
    migrations_dir: Path | str,
) -> ObjectMirrorCheckResult:
    """Compare on-disk SQL object mirror against `snapshot` and report any drift."""
    desired = canonical_object_files(snapshot, migrations_dir)
    existing = _existing_mirror_files(migrations_dir)
    drifts: list[ObjectMirrorDrift] = []

    for path, content in sorted(desired.items()):
        if not path.is_file():
            drifts.append(ObjectMirrorDrift(path=path, kind="missing"))
            continue
        disk_sql = path.read_text(encoding="utf-8")
        if sql_body_sha256(disk_sql) != sql_body_sha256(content):
            drifts.append(ObjectMirrorDrift(path=path, kind="modified"))

    for extra in sorted(existing - set(desired)):
        drifts.append(ObjectMirrorDrift(path=extra, kind="extra"))

    return ObjectMirrorCheckResult(drifts=tuple(drifts))
