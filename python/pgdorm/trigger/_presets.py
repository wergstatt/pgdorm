from collections.abc import Callable
from typing import Any

from pgdorm.enums import TriggerEvent, TriggerLevel, TriggerTiming, _require_enum
from pgdorm.model import ColBase, Expr, ExprBase, QueryBuildError, now
from pgdorm.plpgsql import Body, Stmt, assign, block, if_, raise_exception, return_
from pgdorm.query import Select, exists
from pgdorm.trigger._trigger import Trigger, TriggerContext, TriggerFunction


def _col_name(col: ColBase | str) -> str:
    return col.name if isinstance(col, ColBase) else col


def _preset_trigger(
    preset_name: str,
    events: tuple[TriggerEvent, ...],
    slug: str,
    body_fn: Callable[[TriggerContext[Any]], Body],  # typing-boundary: generic preset
    *,
    name: str | None = None,
    for_each: TriggerLevel = TriggerLevel.ROW,
    events_param: str = "events",
) -> Trigger:
    if not events:
        raise QueryBuildError(f"triggers.{preset_name}() requires at least one TriggerEvent.")
    for ev in events:
        _require_enum(ev, TriggerEvent, param=events_param)
    fn = TriggerFunction(name=name or slug, fn=body_fn, per_table_name=True)
    return Trigger(
        fn=fn,
        timing=TriggerTiming.BEFORE,
        events=events,
        for_each=for_each,
        name=name or f"tr_{slug}",
    )


def _immutable_guard_stmts(
    tg: TriggerContext[Any],  # typing-boundary: generic preset
    cols: tuple[str, ...],
    message: str | None,
    errcode: str,
) -> Body:
    stmts: list[Stmt] = [
        if_(
            tg.new.col(col).is_distinct_from(tg.old.col(col)),
            raise_exception(message or f"column {col!r} is immutable", errcode=errcode),
        )
        for col in cols
    ]
    stmts.append(return_(tg.new))
    return block(*stmts)


def forbid(
    *events: TriggerEvent,
    message: str | None = None,
    errcode: str = "restrict_violation",
    name: str | None = None,
) -> Trigger:
    """Reject the given DML events on a table with `RAISE EXCEPTION`."""
    ev_label = "/".join(str(ev).upper() for ev in events)
    msg = message or f"{ev_label} is forbidden on this table"
    slug = f"forbid_{'_'.join(str(ev) for ev in events)}"
    level = TriggerLevel.STATEMENT if TriggerEvent.TRUNCATE in events else TriggerLevel.ROW
    return _preset_trigger(
        "forbid",
        events,
        slug,
        lambda _tg: block(raise_exception(msg, errcode=errcode)),
        name=name,
        for_each=level,
    )


def immutable_columns(
    *cols: ColBase | str,
    message: str | None = None,
    errcode: str = "restrict_violation",
    name: str | None = None,
) -> Trigger:
    """Reject `UPDATE` statements that modify any of the listed columns."""
    if not cols:
        raise QueryBuildError("triggers.immutable_columns() requires at least one column.")
    col_names = tuple(_col_name(c) for c in cols)
    return _preset_trigger(
        "immutable_columns",
        (TriggerEvent.UPDATE,),
        f"immutable_{'_'.join(col_names)}",
        lambda tg: _immutable_guard_stmts(tg, col_names, message, errcode),
        name=name,
    )


def mutable_only(
    *cols: ColBase | str,
    message: str | None = None,
    errcode: str = "restrict_violation",
    name: str | None = None,
) -> Trigger:
    """Allow `UPDATE` to modify ONLY the listed columns; all other table columns are immutable."""
    if not cols:
        raise QueryBuildError("triggers.mutable_only() requires at least one column.")
    allowed = frozenset(_col_name(c) for c in cols)

    def _body(tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        if tg.table is None:
            raise QueryBuildError("triggers.mutable_only() must be attached to a concrete Table.")
        locked = tuple(c for c in tg.table.__pg_column_order__ if c not in allowed)
        return _immutable_guard_stmts(tg, locked, message, errcode)

    return _preset_trigger(
        "mutable_only",
        (TriggerEvent.UPDATE,),
        f"mutable_only_{'_'.join(sorted(allowed))}",
        _body,
        name=name,
    )


def stamp(
    col: ColBase | str,
    *,
    on: tuple[TriggerEvent, ...] = (TriggerEvent.INSERT, TriggerEvent.UPDATE),
    value: ExprBase | None = None,
    name: str | None = None,
) -> Trigger:
    """Stamp `NEW.<col> := now()` (or `value`) before the given events."""
    col_name = _col_name(col)
    stamp_expr: ExprBase = now() if value is None else value
    return _preset_trigger(
        "stamp",
        on,
        f"stamp_{col_name}",
        lambda tg: block(assign(tg.new.col(col_name), stamp_expr), return_(tg.new)),
        name=name,
        events_param="on",
    )


def write_protect_when(
    condition: Select[Any]  # typing-boundary: polymorphic predicate
    | Expr[bool]
    | Callable[[TriggerContext[Any]], Expr[bool]],  # typing-boundary: polymorphic predicate
    *,
    events: tuple[TriggerEvent, ...] = (
        TriggerEvent.INSERT,
        TriggerEvent.UPDATE,
        TriggerEvent.DELETE,
    ),
    message: str = "write forbidden by trigger policy",
    errcode: str = "restrict_violation",
    name: str | None = None,
) -> Trigger:
    """Reject writes when `condition` (an `EXISTS (SELECT ...)` query or `Expr[bool]`) holds."""

    def _body(tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        match condition:
            case Select():
                pred: Expr[bool] = exists(condition)
            case Expr():
                pred = condition
            case _:
                pred = condition(tg)
        return block(
            if_(pred, raise_exception(message, errcode=errcode)),
            if_(tg.is_delete(), return_(tg.old), else_=return_(tg.new)),
        )

    return _preset_trigger("write_protect_when", events, "write_protect_when", _body, name=name)
