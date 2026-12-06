from collections.abc import Callable
from typing import Any

from pgdorm.enums import TriggerEvent, TriggerLevel, TriggerTiming, _require_enum
from pgdorm.model import ColBase, Expr, ExprBase, QueryBuildError, now
from pgdorm.plpgsql import Body, Stmt, assign, block, if_, raise_exception, return_
from pgdorm.query import Select, exists
from pgdorm.trigger._context import TriggerContext
from pgdorm.trigger._function import TriggerFunction
from pgdorm.trigger._trigger import Trigger


def _col_name(col: ColBase | str) -> str:
    return col.name if isinstance(col, ColBase) else col


def forbid(
    *events: TriggerEvent,
    message: str | None = None,
    errcode: str = "restrict_violation",
    name: str | None = None,
) -> Trigger:
    """Reject the given DML events on a table with `RAISE EXCEPTION`."""
    if not events:
        raise QueryBuildError("triggers.forbid() requires at least one TriggerEvent.")
    for ev in events:
        _require_enum(ev, TriggerEvent, param="events")
    ev_label = "/".join(str(ev).upper() for ev in events)
    msg = message or f"{ev_label} is forbidden on this table"
    slug = "_".join(str(ev) for ev in events)
    fn_name = name or f"forbid_{slug}"

    def _body(_tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        return block(raise_exception(msg, errcode=errcode))

    fn = TriggerFunction(name=fn_name, fn=_body, per_table_name=True)
    return Trigger(
        fn=fn,
        timing=TriggerTiming.BEFORE,
        events=events,
        for_each=TriggerLevel.ROW,
        name=name or f"tr_forbid_{slug}",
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
    fn_name = name or f"immutable_{'_'.join(col_names)}"

    def _body(tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        stmts: list[Stmt] = []
        for col in col_names:
            msg = message or f"column {col!r} is immutable"
            stmts.append(
                if_(
                    tg.new.col(col).is_distinct_from(tg.old.col(col)),
                    raise_exception(msg, errcode=errcode),
                )
            )
        stmts.append(return_(tg.new))
        return block(*stmts)

    fn = TriggerFunction(name=fn_name, fn=_body, per_table_name=True)
    return Trigger(
        fn=fn,
        timing=TriggerTiming.BEFORE,
        events=(TriggerEvent.UPDATE,),
        for_each=TriggerLevel.ROW,
        name=name or f"tr_immutable_{'_'.join(col_names)}",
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
    fn_name = name or f"mutable_only_{'_'.join(sorted(allowed))}"

    def _body(tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        if tg.table is None:
            raise QueryBuildError("triggers.mutable_only() must be attached to a concrete Table.")
        stmts: list[Stmt] = []
        for col in tg.table.__pg_column_order__:
            if col in allowed:
                continue
            msg = message or f"column {col!r} is immutable"
            stmts.append(
                if_(
                    tg.new.col(col).is_distinct_from(tg.old.col(col)),
                    raise_exception(msg, errcode=errcode),
                )
            )
        stmts.append(return_(tg.new))
        return block(*stmts)

    fn = TriggerFunction(name=fn_name, fn=_body, per_table_name=True)
    return Trigger(
        fn=fn,
        timing=TriggerTiming.BEFORE,
        events=(TriggerEvent.UPDATE,),
        for_each=TriggerLevel.ROW,
        name=name or f"tr_mutable_only_{'_'.join(sorted(allowed))}",
    )


def stamp(
    col: ColBase | str,
    *,
    on: tuple[TriggerEvent, ...] = (TriggerEvent.INSERT, TriggerEvent.UPDATE),
    value: ExprBase | None = None,
    name: str | None = None,
) -> Trigger:
    """Stamp `NEW.<col> := now()` (or `value`) before the given events."""
    if not on:
        raise QueryBuildError("triggers.stamp() requires at least one TriggerEvent in `on`.")
    for ev in on:
        _require_enum(ev, TriggerEvent, param="on")
    col_name = _col_name(col)
    stamp_expr: ExprBase = now() if value is None else value
    fn_name = name or f"stamp_{col_name}"

    def _body(tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        return block(
            assign(tg.new.col(col_name), stamp_expr),
            return_(tg.new),
        )

    fn = TriggerFunction(name=fn_name, fn=_body, per_table_name=True)
    return Trigger(
        fn=fn,
        timing=TriggerTiming.BEFORE,
        events=on,
        for_each=TriggerLevel.ROW,
        name=name or f"tr_stamp_{col_name}",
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
    if not events:
        raise QueryBuildError("triggers.write_protect_when() requires at least one TriggerEvent.")
    for ev in events:
        _require_enum(ev, TriggerEvent, param="events")
    fn_name = name or "write_protect_when"

    def _body(tg: TriggerContext[Any]) -> Body:  # typing-boundary: generic preset
        pred: Expr[bool]
        if isinstance(condition, Select):
            pred = exists(condition)
        elif isinstance(condition, Expr):
            pred = condition
        else:
            pred = condition(tg)
        ret_stmt = if_(tg.is_delete(), return_(tg.old), else_=return_(tg.new))
        return block(
            if_(pred, raise_exception(message, errcode=errcode)),
            ret_stmt,
        )

    fn = TriggerFunction(name=fn_name, fn=_body, per_table_name=True)
    return Trigger(
        fn=fn,
        timing=TriggerTiming.BEFORE,
        events=events,
        for_each=TriggerLevel.ROW,
        name=name or "tr_write_protect_when",
    )
