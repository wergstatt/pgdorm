"""Unified topological planning for programmable objects (routines -> views -> triggers)."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    identity_args_sig8,
    sql_body_sha256,
)
from pgdorm.model import AnyTable
from pgdorm.routine import SqlFunction
from pgdorm.trigger import Trigger
from pgdorm.view import MaterializedView, View, compile_create_view, compile_drop_view

_SAFE_PATH_SEG_RE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True, kw_only=True, slots=True)
class ProgrammableDefs:
    views: Mapping[str, str] = frozendict()
    functions: Mapping[str, str] = frozendict()
    triggers: Mapping[str, str] = frozendict()


class LegacyRoutineLike(Protocol):
    """Structural protocol for `pgm.legacy_routines(...)` carriers in `MigrationApp.routines`."""

    @property
    def checksum(self) -> str: ...

    def to_ddl(self) -> RustCompiledDdl: ...


def _norm(sql: str | None) -> str:
    return " ".join((sql or "").strip().split()).rstrip(";").lower()


def _unchanged(cur: str | None, des: str | None) -> bool:
    return cur is not None and des is not None and _norm(cur) == _norm(des)


def _step(op_kind: str, description: str, ddl: RustCompiledDdl) -> MigrationStep:
    return MigrationStep(op_kind=op_kind, description=description, action=DdlAction(ddl=ddl))


def _plan_sql_function(
    routine: SqlFunction[object],
    *,
    existing: Mapping[str, str],
    canonical: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    for variant in routine.variants:
        sig = f"{variant.schema}.{variant.name}({','.join(variant.arg_types)})"
        cur = existing.get(sig)
        if _unchanged(cur, canonical.get(sig)):
            continue
        if cur is not None:
            hazards.append(
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="REBUILD",
                    message=f"Function {sig!r} definition changed and will be replaced.",
                )
            )
        steps.extend(
            _step("CreateFunction", f"Create or replace function {sig}", ddl)
            for ddl in variant.to_ddl(or_replace=True)
        )


def _plan_routines(
    routines: Sequence[SqlFunction[object] | LegacyRoutineLike],
    *,
    existing: Mapping[str, str],
    canonical: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    for routine in routines:
        if isinstance(routine, SqlFunction):
            _plan_sql_function(
                routine, existing=existing, canonical=canonical, steps=steps, hazards=hazards
            )
            continue
        ddl = routine.to_ddl()
        body_hash = sql_body_sha256(ddl.sql)
        hit = existing.get(f"legacy:{routine.checksum}") or existing.get(body_hash)
        if hit is not None and hit in (routine.checksum, body_hash):
            continue
        steps.append(
            _step("LegacyRoutines", f"Apply legacy routines ({routine.checksum[:12]})", ddl)
        )


def _plan_views(
    views: Sequence[type[View]],
    *,
    default_schema: str,
    existing: Mapping[str, str],
    canonical: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    for view_cls in views:
        key = f"{view_cls.__pg_schema__ or default_schema}.{view_cls.__pg_table__}"
        cur = existing.get(key)
        if _unchanged(cur, canonical.get(key)):
            continue
        is_mat = issubclass(view_cls, MaterializedView)
        if is_mat and cur is not None:
            hazards.append(
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="REBUILD",
                    message=(
                        f"MaterializedView {key!r} definition changed and requires "
                        "DROP + CREATE rebuild."
                    ),
                )
            )
            steps.append(
                _step(
                    "DropMaterializedView",
                    f"Drop materialized view {key}",
                    compile_drop_view(view_cls, if_exists=True),
                )
            )
        op_kind = "CreateMaterializedView" if is_mat else "CreateView"
        desc = f"Create {'materialized ' if is_mat else ''}view {key}"
        steps.extend(
            _step(op_kind, desc, ddl)
            for ddl in compile_create_view(view_cls, or_replace=not is_mat, if_not_exists=is_mat)
        )


def _plan_triggers(
    tables: Sequence[AnyTable],
    *,
    default_schema: str,
    existing: Mapping[str, str],
    canonical: Mapping[str, str],
    steps: list[MigrationStep],
) -> None:
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        t_schema = tbl.__pg_schema__ or default_schema
        for tr in getattr(tbl, "__pg_triggers__", ()):
            if not isinstance(tr, Trigger):
                continue  # pragma: no cover - non-Trigger TriggerSpec protocol
            key = f"{t_schema}.{tbl.__pg_table__}.{tr.name}"
            if _unchanged(existing.get(key), canonical.get(key)):
                continue
            fn_ddl, tr_ddl = tr.compile_ddl(tbl, default_schema=default_schema, or_replace=True)
            steps.extend(
                (
                    _step(
                        "CreateTriggerFunction",
                        f"Create or replace trigger function for {key}",
                        fn_ddl,
                    ),
                    _step("CreateTrigger", f"Create or replace trigger {key}", tr_ddl),
                )
            )


def plan_programmable_objects(
    *,
    tables: Sequence[AnyTable] = (),
    views: Sequence[type[View]] = (),
    routines: Sequence[SqlFunction[object] | LegacyRoutineLike] = (),
    default_schema: str = "public",
    existing: ProgrammableDefs = ProgrammableDefs(),
    canonical: ProgrammableDefs = ProgrammableDefs(),
) -> tuple[tuple[MigrationStep, ...], tuple[MigrationHazard, ...]]:
    """Plan programmable object DDL in unified order: routines -> views -> triggers."""
    steps: list[MigrationStep] = []
    hazards: list[MigrationHazard] = []
    _plan_routines(
        routines,
        existing=existing.functions,
        canonical=canonical.functions,
        steps=steps,
        hazards=hazards,
    )
    _plan_views(
        views,
        default_schema=default_schema,
        existing=existing.views,
        canonical=canonical.views,
        steps=steps,
        hazards=hazards,
    )
    _plan_triggers(
        tables,
        default_schema=default_schema,
        existing=existing.triggers,
        canonical=canonical.triggers,
        steps=steps,
    )
    return tuple(steps), tuple(hazards)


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
