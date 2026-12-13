"""Canonical SQL object mirror (`<migrations_dir>/objects/<schema>/<kind>/`) sync & check."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pgdorm.migrate._catalog import SchemaSnapshot, identity_args_sig8, sql_body_sha256

_SAFE_PATH_SEG_RE = re.compile(r"[^A-Za-z0-9_-]+")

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


def _safe_segment(raw: str, fallback: str) -> str:
    return _SAFE_PATH_SEG_RE.sub("_", raw).strip("._-") or fallback


def object_mirror_path(
    migrations_dir: Path | str,
    *,
    schema: str,
    kind: ObjectMirrorKind,
    name: str,
    identity: str = "",
) -> Path:
    """Return `<migrations_dir>/objects/<schema>/<kind>/<name>__<sig8>.sql`."""
    safe_schema = _safe_segment(schema, "schema")
    safe_name = _safe_segment(name, "object")
    sig_src = (
        identity
        if (safe_schema == schema and safe_name == name)
        else f"{schema}\0{name}\0{identity}"
    )
    return (
        Path(migrations_dir)
        / "objects"
        / safe_schema
        / kind
        / f"{safe_name}__{identity_args_sig8(sig_src)}.sql"
    )


def _canonical_sql_content(sql: str) -> str:
    body = sql.strip()
    if body and not body.endswith(";"):
        body = f"{body};"
    return f"{body}\n" if body else ""


def canonical_object_files(snapshot: SchemaSnapshot, migrations_dir: Path | str) -> dict[Path, str]:
    """Compute the deterministic map of canonical mirror paths -> normalized SQL text."""
    entries: list[tuple[str, ObjectMirrorKind, str, str, str]] = [
        *(
            (fn.schema, "functions", fn.name, fn.identity_args, fn.definition)
            for fn in sorted(snapshot.functions, key=lambda f: f.key)
        ),
        *(
            (v.schema, "views", v.name, "materialized" if v.materialized else "", v.definition)
            for v in sorted(snapshot.views, key=lambda v: v.key)
        ),
        *(
            (t.schema, "triggers", t.name, t.table, t.definition)
            for t in sorted(snapshot.triggers, key=lambda t: t.key)
        ),
    ]
    return {
        object_mirror_path(
            migrations_dir, schema=s, kind=k, name=n, identity=ident
        ): _canonical_sql_content(defn)
        for s, k, n, ident, defn in entries
    }


def _existing_mirror_files(migrations_dir: Path | str) -> set[Path]:
    root = Path(migrations_dir) / "objects"
    return {p for p in root.rglob("*.sql") if p.is_file()} if root.is_dir() else set()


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
        written=tuple(written), removed=tuple(removed), unchanged=tuple(unchanged)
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
        elif sql_body_sha256(path.read_text(encoding="utf-8")) != sql_body_sha256(content):
            drifts.append(ObjectMirrorDrift(path=path, kind="modified"))
    drifts.extend(
        ObjectMirrorDrift(path=extra, kind="extra") for extra in sorted(existing - set(desired))
    )
    return ObjectMirrorCheckResult(drifts=tuple(drifts))
