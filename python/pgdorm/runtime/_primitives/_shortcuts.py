"""Shared shortcut query builders (get/exists/insert/update/delete) and PipeHandle."""

from collections.abc import Mapping, Sequence
from dataclasses import fields as dc_fields
from dataclasses import is_dataclass

from pgdorm.model import (
    BoolPredicate,
    ColBase,
    Create,
    Expr,
    ExprArg,
    FuncNode,
    LitNode,
    OptimisticLockError,
    ParamRef,
    Patch,
    QueryBuildError,
    SchemaLintError,
    SlotBinder,
    Table,
    TypeTable,
    and_,
    func,
    lit,
    xmin,
)
from pgdorm.query import (
    CompiledQuery,
    Delete,
    Insert,
    InsertMany,
    PreparedQuery,
    Returning,
    Select,
    Update,
    delete,
    insert,
    insert_many,
    prepare,
    select,
    select_expr,
    update,
)
from pgdorm.query import exists as exists_expr
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._primitives._options import AdvisoryLockKey
from pgdorm.runtime._primitives._pipe_handle import PipeHandle, extract_scalar_row

_I32_MIN, _I32_MAX = -(1 << 31), (1 << 31) - 1
_I64_MIN, _I64_MAX = -(1 << 63), (1 << 63) - 1
_ADVISORY_LOCK_FNS = {
    (False, False): "pg_advisory_xact_lock",
    (False, True): "pg_advisory_xact_lock_shared",
    (True, False): "pg_try_advisory_xact_lock",
    (True, True): "pg_try_advisory_xact_lock_shared",
}


def _advisory_lock_args(key: AdvisoryLockKey) -> tuple[ExprArg, ...]:
    if isinstance(key, bool):
        raise TypeError("Advisory lock key must be int, str, or tuple[int, int], got bool")
    if isinstance(key, int):
        if not (_I64_MIN <= key <= _I64_MAX):
            raise ValueError(f"Advisory lock integer key must fit 64-bit signed BIGINT, got {key}")
        return (lit(key, pg_type="int8"),)
    if isinstance(key, str):
        return (func("hashtextextended", lit(key, pg_type="text"), lit(0, pg_type="int8")),)
    if isinstance(key, tuple) and len(key) == 2:
        k1, k2 = key
        if (
            isinstance(k1, bool)
            or isinstance(k2, bool)
            or not isinstance(k1, int)
            or not isinstance(k2, int)
        ):
            raise TypeError("Advisory lock key must be int, str, or tuple[int, int]")
        if not (_I32_MIN <= k1 <= _I32_MAX and _I32_MIN <= k2 <= _I32_MAX):
            raise ValueError(f"Advisory lock pair keys must fit 32-bit signed INTEGER, got {key!r}")
        return (lit(k1, pg_type="int4"), lit(k2, pg_type="int4"))
    raise TypeError(
        f"Advisory lock key must be int, str, or tuple[int, int], got {type(key).__name__}"
    )


def build_advisory_lock_stmt(
    key: AdvisoryLockKey, *, shared: bool = False, try_lock: bool = False
) -> Select[tuple[object]]:
    return select_expr(func(_ADVISORY_LOCK_FNS[(try_lock, shared)], *_advisory_lock_args(key)))


def build_notify_stmt(channel_name: str, wire_payload: str) -> Select[tuple[object]]:
    node = FuncNode(
        name="pg_notify",
        args=(
            LitNode(value=channel_name, pg_type="text"),
            LitNode(value=wire_payload, pg_type="text"),
        ),
    )
    return select_expr(Expr(node, pg_type="void"))


_GET_CACHE: dict[
    tuple[type[Table], str, str | None],
    tuple[ColBase, Select[Table], PreparedQuery[Table]],
] = {}
_EXISTS_CACHE: dict[tuple[type[Table], str, str | None], PreparedQuery[object]] = {}


def _require_concrete_table(tbl: object, verb: str) -> type[Table]:
    if not (isinstance(tbl, type) and issubclass(tbl, Table)) or issubclass(tbl, TypeTable):
        raise QueryBuildError(f"{verb}() requires a concrete pg.Table class, got {tbl!r}")
    if getattr(tbl, "__pg_read_only__", False) and verb in ("update", "delete"):
        raise QueryBuildError(f"{verb}() cannot mutate read_only table {tbl.__name__}")
    if getattr(tbl, "__pg_abstract__", False) or not getattr(tbl, "__pg_table__", ""):
        raise QueryBuildError(f"{verb}() requires a concrete pg.Table class, got {tbl!r}")
    return tbl


def _single_pk_col(tbl: type[Table], verb: str) -> ColBase:
    pk_cols: tuple[str, ...] = getattr(tbl, "__pg_pk_order__", ())
    if len(pk_cols) != 1:
        raise QueryBuildError(
            f"{verb}() requires a single-column primary key on {tbl.__name__}, found {pk_cols!r}"
        )
    return getattr(tbl, pk_cols[0])


def _is_single_unique_col(tbl: type[Table], col_name: str) -> bool:
    pk_cols: tuple[str, ...] = getattr(tbl, "__pg_pk_order__", ())
    if pk_cols == (col_name,):
        return True
    col_obj = getattr(tbl, "__pg_columns__", {}).get(col_name)
    if col_obj is not None and getattr(col_obj, "unique", False):
        return True
    for uq in getattr(tbl, "__pg_resolved_uniques__", ()):
        if getattr(uq, "columns", ()) == (col_name,) and getattr(uq, "where", None) is None:
            return True
    return False


def _validate_bound_col(
    col: ColBase,
    verb: str,
    *,
    require_unique: bool,
) -> tuple[type[Table], str]:
    if getattr(col, "table_alias", None) is not None:
        raise QueryBuildError(f"{verb}() does not accept aliased columns: {col!r}")
    owner = getattr(col, "owner", None)
    if not (isinstance(owner, type) and issubclass(owner, Table)) or issubclass(owner, TypeTable):
        raise QueryBuildError(f"{verb}() requires a concrete pg.Table column, got {col!r}")
    if not getattr(owner, "__pg_table__", ""):
        raise QueryBuildError(f"{verb}() requires a concrete pg.Table column, got {col!r}")
    col_name: str = col.name
    if require_unique and not _is_single_unique_col(owner, col_name):
        raise QueryBuildError(
            f"{verb}(): column {owner.__name__}.{col_name} is not a single-column primary key "
            "or UNIQUE column"
        )
    return owner, col_name


def _col_param_ref(col: ColBase) -> ParamRef[object]:
    return ParamRef(name="k", pg_type=col.pg_type, binder=SlotBinder.from_col(col))


def get_pk_template(
    tbl: type[Table], search_path: str | None
) -> tuple[ColBase, Select[Table], PreparedQuery[Table]]:
    col = _single_pk_col(tbl, "get")
    key = (tbl, col.name, search_path)
    cached = _GET_CACHE.get(key)
    if cached is None:
        stmt = select(tbl).where(col == _col_param_ref(col))
        cached = (col, stmt, prepare(stmt))
        _GET_CACHE[key] = cached
    return cached


def prepare_get_query(
    target: object,
    value: object,
    *,
    search_path: str | None,
) -> tuple[type[Table], str, CompiledQuery]:
    if value is None:
        raise QueryBuildError("get() cannot look up NULL")
    if isinstance(target, ColBase):
        tbl, col_name = _validate_bound_col(target, "get", require_unique=True)
        col = target
        key = (tbl, col_name, search_path)
        cached = _GET_CACHE.get(key)
        if cached is None:
            stmt = select(tbl).where(col == _col_param_ref(col))
            cached = (col, stmt, prepare(stmt))
            _GET_CACHE[key] = cached
        prep = cached[2]
    else:
        tbl = _require_concrete_table(target, "get")
        col, _, prep = get_pk_template(tbl, search_path)
        col_name = col.name
    compiled = compile_statement(prep.bind(k=value), search_path=search_path)
    return tbl, col_name, compiled


def prepare_exists_query(
    target: object,
    value: object,
    *,
    has_value: bool,
    search_path: str | None,
) -> tuple[object, CompiledQuery]:
    if isinstance(target, Select):
        if has_value:
            raise QueryBuildError("exists(select(...)) does not accept a second argument")
        stmt = select_expr(exists_expr(target))
        return stmt, compile_statement(stmt, search_path=search_path)
    if not has_value:
        raise QueryBuildError("exists(Table | Col, value) require a lookup value")
    if value is None:
        raise QueryBuildError("exists() cannot look up NULL")
    if isinstance(target, ColBase):
        tbl, col_name = _validate_bound_col(target, "exists", require_unique=False)
        col = target
    else:
        tbl = _require_concrete_table(target, "exists")
        col = _single_pk_col(tbl, "exists")
        col_name = col.name
    key = (tbl, col_name, search_path)
    prep = _EXISTS_CACHE.get(key)
    if prep is None:
        prep = prepare(select_expr(exists_expr(select(tbl).where(col == _col_param_ref(col)))))
        _EXISTS_CACHE[key] = prep
    bound = prep.bind(k=value)
    return bound, compile_statement(bound, search_path=search_path)


def _apply_returning(
    stmt: Insert[Table] | InsertMany[Table] | Update[Table] | Delete[Table],
    tbl: type[Table],
    into: object,
) -> Returning[object]:
    if into is None or into is tbl:
        return stmt.returning(tbl)
    fnames: tuple[str, ...] = ()
    if is_dataclass(into):
        fnames = tuple(f.name for f in dc_fields(into))
    elif isinstance(raw_fields := getattr(into, "_fields", None), (tuple, list)):
        fnames = tuple(str(x) for x in raw_fields)
    elif isinstance(model_fields := getattr(into, "model_fields", None), dict):
        fnames = tuple(str(x) for x in model_fields)
    if fnames and all(hasattr(tbl, fn) for fn in fnames):
        return stmt.returning(*(getattr(tbl, fn) for fn in fnames)).into(into)  # ty: ignore[invalid-argument-type]
    return stmt.returning(tbl).into(into)  # ty: ignore[invalid-argument-type]


def is_insert_row_sequence(row: object) -> bool:
    """Return True when `row` is a sequence of rows (excluding str/bytes/Mapping/NamedTuple)."""
    return (
        isinstance(row, Sequence)
        and not isinstance(row, (str, bytes, bytearray, Mapping))
        and not hasattr(type(row), "_fields")
    )


def build_insert_stmt(
    row: object,
    *,
    into: object = None,
    tag: str | None = None,
) -> Returning[object]:
    if isinstance(row, Create):
        tbl: type[Table] = row._target
        stmt = insert(tbl).values(row)
    elif isinstance(row, Table):
        tbl = type(row)
        stmt = insert(tbl).values(row)
    else:
        raise QueryBuildError(f"insert() expects a Table instance or Create DTO, got {row!r}")
    ret = _apply_returning(stmt, tbl, into)
    return ret.tag(tag) if tag is not None else ret


def build_insert_many_stmt(
    rows: Sequence[object],
    *,
    into: object = None,
    tag: str | None = None,
) -> Returning[object]:
    first = rows[0]
    if isinstance(first, Create):
        tbl: type[Table] = first._target
    elif isinstance(first, Table):
        tbl = type(first)
    else:
        raise QueryBuildError(
            f"insert() expects a Table instance or Create DTO sequence, got {first!r}"
        )
    ret = _apply_returning(insert_many(tbl, rows), tbl, into)
    return ret.tag(tag) if tag is not None else ret


def _pk_predicates_for_instance(instance: Table, verb: str) -> list[BoolPredicate]:
    tbl = type(instance)
    pk_cols: tuple[str, ...] = getattr(tbl, "__pg_pk_order__", ())
    if not pk_cols:
        raise QueryBuildError(f"{verb}(): table {tbl.__name__} has no primary key")
    preds: list[BoolPredicate] = []
    for col_name in pk_cols:
        val = getattr(instance, col_name, None)
        if val is None:
            raise QueryBuildError(
                f"{verb}(): instance of {tbl.__name__} has unset primary key {col_name!r}"
            )
        preds.append(getattr(tbl, col_name) == val)
    return preds


def _update_key_preds(tbl: type[Table], target: object, by: object) -> list[BoolPredicate]:
    if target is None:
        raise QueryBuildError("update() key cannot be None")
    if by is not None:
        if not isinstance(by, ColBase):
            raise QueryBuildError(f"update(by=...) expects a Table column, got {by!r}")
        owner, _ = _validate_bound_col(by, "update", require_unique=True)
        if owner is not tbl:
            raise QueryBuildError(
                f"update(by=...): column {by!r} does not belong to patch target {tbl.__name__}"
            )
        return [by == target]
    return [_single_pk_col(tbl, "update") == target]


def _optimistic_lock_version(instance: Table, *, verb: str) -> int | None:
    tbl = type(instance)
    if not getattr(tbl, "__pg_optimistic_lock__", False):
        return None
    cur_ver: object = getattr(instance, "_pg_xmin", None)
    if not isinstance(cur_ver, int):
        raise OptimisticLockError(f"Cannot call {verb}() on {tbl.__name__} without a hydrated xmin")
    return cur_ver


def optimistic_lock_conflict_msg(target: object, *, action: str) -> str | None:
    """Return an optimistic-lock conflict message if `target` is a locked Table instance."""
    if isinstance(target, Table) and getattr(type(target), "__pg_optimistic_lock__", False):
        cur_ver = getattr(target, "_pg_xmin", None)
        return (
            f"Concurrent modification (optimistic lock conflict) {action} "
            f"{type(target).__name__} at version {cur_ver}"
        )
    return None


def build_update_stmt(
    target: object,
    patch: object,
    *,
    by: object = None,
    into: object = None,
    tag: str | None = None,
) -> Returning[object]:
    if isinstance(target, Patch):
        raise QueryBuildError("Use update(key, patch) instead of update(patch, key)")
    if not isinstance(patch, Patch):
        raise QueryBuildError(
            f"update() expects a Patch instance as second argument, got {patch!r}"
        )
    tbl: type[Table] = patch._target
    if isinstance(target, Table):
        if by is not None:
            raise QueryBuildError("update(instance, patch) does not accept by=")
        if type(target) is not tbl:
            raise QueryBuildError(
                f"update() table mismatch: instance is {type(target).__name__}, "
                f"patch targets {tbl.__name__}"
            )
        preds = _pk_predicates_for_instance(target, "update")
        if (cur_ver := _optimistic_lock_version(target, verb="update")) is not None:
            preds.append(xmin(tbl) == cur_ver)
    else:
        preds = _update_key_preds(tbl, target, by)
    pred = preds[0] if len(preds) == 1 else and_(*preds)
    ret = _apply_returning(update(tbl).patch(patch).where(pred), tbl, into)
    return ret.tag(tag) if tag is not None else ret


def _resolve_delete_target(
    target: object, value: object, *, has_value: bool
) -> tuple[type[Table], list[BoolPredicate]]:
    if isinstance(target, Table):
        if has_value:
            raise QueryBuildError("delete(instance) does not accept a second positional argument")
        preds = _pk_predicates_for_instance(target, "delete")
        if (cur_ver := _optimistic_lock_version(target, verb="delete")) is not None:
            preds.append(xmin(type(target)) == cur_ver)
        return type(target), preds
    if isinstance(target, ColBase):
        tbl, _ = _validate_bound_col(target, "delete", require_unique=True)
        if not has_value or value is None:
            raise QueryBuildError("delete(Col, value) requires a non-None value")
        return tbl, [target == value]
    if isinstance(target, type) and issubclass(target, Table):
        tbl = _require_concrete_table(target, "delete")
        if not has_value or value is None:
            raise QueryBuildError("delete(Table, key) requires a non-None key")
        return tbl, [_single_pk_col(tbl, "delete") == value]
    raise QueryBuildError(
        f"delete() expects a Table instance, Table class + key, or unique Col + value, "
        f"got {target!r}"
    )


def build_delete_stmt(
    target: object,
    value: object,
    *,
    has_value: bool,
    into: object = None,
    tag: str | None = None,
) -> Delete[object] | Returning[object]:
    tbl, preds = _resolve_delete_target(target, value, has_value=has_value)
    pred = preds[0] if len(preds) == 1 else and_(*preds)
    stmt: Delete[object] | Returning[object] = delete(tbl).where(pred)
    if into is not None:
        stmt = _apply_returning(stmt, tbl, into)
    return stmt.tag(tag) if tag is not None else stmt


def build_versioned_update_stmt[T: Table](
    instance: T,
    patch: Patch[T],
    *,
    into: object = None,
    tag: str | None = None,
) -> tuple[Returning[object], object]:
    tbl = type(instance)
    if not getattr(tbl, "__pg_optimistic_lock__", False):
        raise SchemaLintError(f"Table {tbl.__name__} does not declare optimistic_lock=True")
    cur_ver = getattr(instance, "_pg_xmin", None)
    if cur_ver is None:
        raise OptimisticLockError(
            f"Cannot call update_versioned() on {tbl.__name__} without a hydrated xmin"
        )
    preds = [*_pk_predicates_for_instance(instance, "update_versioned"), xmin(tbl) == cur_ver]
    pred = preds[0] if len(preds) == 1 else and_(*preds)
    ret = _apply_returning(update(tbl).patch(patch).where(pred), tbl, into)
    return (ret.tag(tag) if tag is not None else ret), cur_ver


def build_versioned_delete_stmt[T: Table](
    instance: T,
    *,
    tag: str | None = None,
) -> tuple[Delete[T], object]:
    tbl = type(instance)
    if not getattr(tbl, "__pg_optimistic_lock__", False):
        raise SchemaLintError(f"Table {tbl.__name__} does not declare optimistic_lock=True")
    cur_ver = getattr(instance, "_pg_xmin", None)
    if cur_ver is None:
        raise OptimisticLockError(
            f"Cannot call delete_versioned() on {tbl.__name__} without a hydrated xmin"
        )
    preds = [*_pk_predicates_for_instance(instance, "delete_versioned"), xmin(tbl) == cur_ver]
    pred = preds[0] if len(preds) == 1 else and_(*preds)
    stmt: Delete[T] = delete(tbl).where(pred)
    if tag is not None:
        stmt = stmt.tag(tag)
    return stmt, cur_ver


__all__ = [
    "PipeHandle",
    "build_advisory_lock_stmt",
    "build_delete_stmt",
    "build_insert_many_stmt",
    "build_insert_stmt",
    "build_notify_stmt",
    "build_update_stmt",
    "build_versioned_delete_stmt",
    "build_versioned_update_stmt",
    "extract_scalar_row",
    "get_pk_template",
    "is_insert_row_sequence",
    "optimistic_lock_conflict_msg",
    "prepare_exists_query",
    "prepare_get_query",
]
