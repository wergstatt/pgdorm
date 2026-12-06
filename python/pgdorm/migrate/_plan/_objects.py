"""Unified topological planning for programmable objects (routines -> views -> triggers)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    MigrationHazard,
    MigrationStep,
    sql_body_sha256,
)
from pgdorm.model import AnyTable
from pgdorm.routine import SqlFunction
from pgdorm.trigger import Trigger
from pgdorm.view import (
    MaterializedView,
    View,
    compile_create_view,
    compile_drop_view,
)

__all__ = ["LegacyRoutineLike", "ProgrammableDefs", "plan_programmable_objects"]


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


def _is_legacy_routine_unchanged(
    routine: LegacyRoutineLike,
    ddl_sql: str,
    existing_functions: Mapping[str, str],
) -> bool:
    body_hash = sql_body_sha256(ddl_sql)
    existing_hash = existing_functions.get(f"legacy:{routine.checksum}") or existing_functions.get(
        body_hash
    )
    return existing_hash is not None and existing_hash in (routine.checksum, body_hash)


def _plan_sql_function(
    routine: SqlFunction[object],
    *,
    existing_functions: Mapping[str, str],
    canonical_functions: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    for variant in routine.variants:
        sig = f"{variant.schema}.{variant.name}({','.join(variant.arg_types)})"
        cur = existing_functions.get(sig)
        des = canonical_functions.get(sig)
        if cur is not None and des is not None and _norm(cur) == _norm(des):
            continue
        if cur is not None:
            hazards.append(
                MigrationHazard(
                    level=HazardLevel.BREAKING,
                    code="REBUILD",
                    message=f"Function {sig!r} definition changed and will be replaced.",
                )
            )
        for ddl in variant.to_ddl(or_replace=True):
            steps.append(
                MigrationStep(
                    op_kind="CreateFunction",
                    description=f"Create or replace function {sig}",
                    action=DdlAction(ddl=ddl),
                )
            )


def _plan_routines(
    routines: Sequence[SqlFunction[object] | LegacyRoutineLike],
    *,
    existing_functions: Mapping[str, str],
    canonical_functions: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    for routine in routines:
        if isinstance(routine, SqlFunction):
            _plan_sql_function(
                routine,
                existing_functions=existing_functions,
                canonical_functions=canonical_functions,
                steps=steps,
                hazards=hazards,
            )
            continue
        ddl = routine.to_ddl()
        if _is_legacy_routine_unchanged(routine, ddl.sql, existing_functions):
            continue
        steps.append(
            MigrationStep(
                op_kind="LegacyRoutines",
                description=f"Apply legacy routines ({routine.checksum[:12]})",
                action=DdlAction(ddl=ddl),
            )
        )


def _plan_single_view(
    view_cls: type[View],
    *,
    default_schema: str,
    existing_views: Mapping[str, str],
    canonical_views: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    schema = view_cls.__pg_schema__ or default_schema
    key = f"{schema}.{view_cls.__pg_table__}"
    cur = existing_views.get(key)
    des = canonical_views.get(key)
    if cur is not None and des is not None and _norm(cur) == _norm(des):
        return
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
            MigrationStep(
                op_kind="DropMaterializedView",
                description=f"Drop materialized view {key}",
                action=DdlAction(ddl=compile_drop_view(view_cls, if_exists=True)),
            )
        )
    op_kind = "CreateMaterializedView" if is_mat else "CreateView"
    desc = f"Create {'materialized ' if is_mat else ''}view {key}"
    for ddl in compile_create_view(view_cls, or_replace=not is_mat, if_not_exists=is_mat):
        steps.append(MigrationStep(op_kind=op_kind, description=desc, action=DdlAction(ddl=ddl)))


def _plan_views(
    views: Sequence[type[View]],
    *,
    default_schema: str,
    existing_views: Mapping[str, str],
    canonical_views: Mapping[str, str],
    steps: list[MigrationStep],
    hazards: list[MigrationHazard],
) -> None:
    for view_cls in views:
        _plan_single_view(
            view_cls,
            default_schema=default_schema,
            existing_views=existing_views,
            canonical_views=canonical_views,
            steps=steps,
            hazards=hazards,
        )


def _plan_triggers(
    tables: Sequence[AnyTable],
    *,
    default_schema: str,
    existing_triggers: Mapping[str, str],
    canonical_triggers: Mapping[str, str],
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
            cur = existing_triggers.get(key)
            des = canonical_triggers.get(key)
            if cur is not None and des is not None and _norm(cur) == _norm(des):
                continue
            fn_ddl, tr_ddl = tr.compile_ddl(tbl, default_schema=default_schema, or_replace=True)
            steps.append(
                MigrationStep(
                    op_kind="CreateTriggerFunction",
                    description=f"Create or replace trigger function for {key}",
                    action=DdlAction(ddl=fn_ddl),
                )
            )
            steps.append(
                MigrationStep(
                    op_kind="CreateTrigger",
                    description=f"Create or replace trigger {key}",
                    action=DdlAction(ddl=tr_ddl),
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
        existing_functions=existing.functions,
        canonical_functions=canonical.functions,
        steps=steps,
        hazards=hazards,
    )
    _plan_views(
        views,
        default_schema=default_schema,
        existing_views=existing.views,
        canonical_views=canonical.views,
        steps=steps,
        hazards=hazards,
    )
    _plan_triggers(
        tables,
        default_schema=default_schema,
        existing_triggers=existing.triggers,
        canonical_triggers=canonical.triggers,
        steps=steps,
    )
    return tuple(steps), tuple(hazards)
