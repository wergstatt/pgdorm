"""Shared shortcut query builders (get/exists/insert/update/delete) and PipeHandle."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, is_dataclass
from dataclasses import fields as dc_fields

from pgdorm._compat import HasModelFieldsProto, NamedTupleProto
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
    TableInfo,
    TypeTable,
    and_,
    func,
    lit,
    xmin,
)
from pgdorm.query import (
    CompiledQuery,
    Delete,
    Executable,
    Insert,
    InsertMany,
    PreparedQuery,
    Returning,
    Select,
    Update,
    delete,
    insert,
    prepare,
    select,
    select_expr,
    update,
)
from pgdorm.query import exists as exists_expr
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._primitives._options import MISSING_ARG, AdvisoryLockKey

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
    meta = tbl.__pg_meta__
    if meta.read_only and verb in ("update", "delete"):
        raise QueryBuildError(f"{verb}() cannot mutate read_only table {tbl.__name__}")
    if meta.abstract or not meta.table:
        raise QueryBuildError(f"{verb}() requires a concrete pg.Table class, got {tbl!r}")
    return tbl


def _single_pk_col(tbl: type[Table], verb: str) -> ColBase:
    meta = tbl.__pg_meta__
    if len(meta.pk_order) != 1:
        raise QueryBuildError(
            f"{verb}() requires a single-column primary key on {tbl.__name__}, "
            f"found {meta.pk_order!r}"
        )
    return meta.columns[meta.pk_order[0]]


def _is_single_unique_col(tbl: type[Table], col_name: str) -> bool:
    meta = tbl.__pg_meta__
    if meta.pk_order == (col_name,):
        return True
    col_obj = meta.columns.get(col_name)
    if col_obj is not None and col_obj.unique:
        return True
    return any(uq.columns == (col_name,) for uq in meta.resolved_uniques)


def _validate_bound_col(
    col: ColBase,
    verb: str,
    *,
    require_unique: bool,
) -> tuple[type[Table], str]:
    if col.table_alias is not None:
        raise QueryBuildError(f"{verb}() does not accept aliased columns: {col!r}")
    owner = col.owner
    if not (isinstance(owner, type) and issubclass(owner, Table)) or issubclass(owner, TypeTable):
        raise QueryBuildError(f"{verb}() requires a concrete pg.Table column, got {col!r}")
    if not owner.__pg_meta__.table:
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
) -> tuple[type[Table], Executable[object], CompiledQuery]:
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
        _, _, prep = get_pk_template(tbl, search_path)
    bound = prep.bind(k=value)
    compiled = compile_statement(bound, search_path=search_path)
    return tbl, bound, compiled


def prepare_exists_query(
    target: object,
    value: object,
    *,
    has_value: bool,
    search_path: str | None,
) -> tuple[Executable[object], CompiledQuery]:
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
    elif isinstance(into, NamedTupleProto):
        fnames = tuple(str(x) for x in into._fields)
    elif isinstance(into, HasModelFieldsProto):
        fnames = tuple(str(x) for x in into.model_fields)
    tbl_cols = tbl.__pg_meta__.columns
    if fnames and all(fn in tbl_cols for fn in fnames):
        return stmt.returning(*(tbl_cols[fn] for fn in fnames))._into_dynamic(into)
    return stmt.returning(tbl)._into_dynamic(into)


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
    rows: Sequence[Table | Create[Table]],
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
    ret = _apply_returning(insert(tbl).values(rows), tbl, into)
    return ret.tag(tag) if tag is not None else ret


def _pk_predicates_for_instance(
    instance: Table, verb: str, *, target_tbl: type[Table] | None = None
) -> list[BoolPredicate]:
    tbl = target_tbl or type(instance)
    meta = tbl.__pg_meta__
    if not meta.pk_order:
        raise QueryBuildError(f"{verb}(): table {tbl.__name__} has no primary key")
    preds: list[BoolPredicate] = []
    for col_name in meta.pk_order:
        val = getattr(instance, col_name, None)
        if val is None:
            raise QueryBuildError(
                f"{verb}(): instance of {type(instance).__name__} "
                f"has unset primary key {col_name!r}"
            )
        preds.append(meta.columns[col_name] == val)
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


@dataclass(frozen=True, kw_only=True, slots=True)
class VersionedWritePlan:
    """Shortcut write statement paired with optional optimistic-lock metadata."""

    stmt: Returning[object] | Delete[object]
    conflict_msg: str | None = None
    key_exists_stmt: Select[tuple[bool]] | None = None


def _conflict_msg(tbl: type[Table], *, action: str, version: int) -> str:
    return (
        f"Concurrent modification (optimistic lock conflict) {action} "
        f"{tbl.__name__} at version {version}"
    )


def _optimistic_lock_version(instance: Table, *, verb: str) -> int | None:
    tbl = type(instance)
    if not tbl.__pg_meta__.optimistic_lock:
        return None
    cur_ver = instance._pg_xmin
    if not isinstance(cur_ver, int):
        raise OptimisticLockError(f"Cannot call {verb}() on {tbl.__name__} without a hydrated xmin")
    return cur_ver


def _resolve_key_version(tbl: type[Table], version: object, *, verb: str) -> int | None:
    if not tbl.__pg_meta__.optimistic_lock:
        if version is not MISSING_ARG and version is not None:
            raise SchemaLintError(f"Table {tbl.__name__} does not declare optimistic_lock=True")
        return None
    if version is MISSING_ARG:
        raise QueryBuildError(
            f"{verb}() by key on optimistic_lock=True table {tbl.__name__} requires "
            "version=<int> (pass version=None to explicitly skip the check)"
        )
    if version is None:
        return None
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError(
            f"{verb}(version=...) expects a non-negative integer or None, got {version!r}"
        )
    return version


def _key_exists_stmt(tbl: type[Table], key_preds: Sequence[BoolPredicate]) -> Select[tuple[bool]]:
    pred = key_preds[0] if len(key_preds) == 1 else and_(*key_preds)
    return select_expr(exists_expr(select(tbl).where(pred)))


def _resolve_instance_write_preds(
    target: Table, *, verb: str, action: str, target_tbl: type[Table] | None = None
) -> tuple[list[BoolPredicate], str | None]:
    tbl = target_tbl or type(target)
    cur_ver = _optimistic_lock_version(target, verb=verb)
    preds = _pk_predicates_for_instance(target, verb, target_tbl=tbl)
    if cur_ver is None:
        return preds, None
    preds.append(xmin(tbl) == cur_ver)
    return preds, _conflict_msg(tbl, action=action, version=cur_ver)


def _apply_key_version_preds(
    tbl: type[Table],
    key_preds: Sequence[BoolPredicate],
    version: object,
    *,
    verb: str,
    action: str,
) -> tuple[list[BoolPredicate], str | None, Select[tuple[bool]] | None]:
    preds = list(key_preds)
    ver = _resolve_key_version(tbl, version, verb=verb)
    if ver is None:
        return preds, None, None
    preds.append(xmin(tbl) == ver)
    return preds, _conflict_msg(tbl, action=action, version=ver), _key_exists_stmt(tbl, key_preds)


def build_update_plan(
    target: object,
    patch: object,
    *,
    by: object = None,
    version: object = MISSING_ARG,
    into: object = None,
    tag: str | None = None,
) -> VersionedWritePlan:
    if isinstance(target, Patch):
        raise QueryBuildError("Use update(key, patch) instead of update(patch, key)")
    if not isinstance(patch, Patch):
        raise QueryBuildError(
            f"update() expects a Patch instance as second argument, got {patch!r}"
        )
    tbl: type[Table] = patch._target
    exists_stmt: Select[tuple[bool]] | None = None
    if isinstance(target, Table):
        if by is not None:
            raise QueryBuildError("update(instance, patch) does not accept by=")
        if version is not MISSING_ARG:
            raise QueryBuildError(
                "update(instance, patch) uses the instance's hydrated xmin; do not pass version="
            )
        target_cls = type(target)
        if target_cls is not tbl and TableInfo.of(target_cls).sti_root is not tbl:
            raise QueryBuildError(
                f"update() table mismatch: instance is {target_cls.__name__}, "
                f"patch targets {tbl.__name__}"
            )
        preds, conflict_msg = _resolve_instance_write_preds(
            target, verb="update", action="updating", target_tbl=tbl
        )
    else:
        key_preds = _update_key_preds(tbl, target, by)
        preds, conflict_msg, exists_stmt = _apply_key_version_preds(
            tbl, key_preds, version, verb="update", action="updating"
        )
    pred = preds[0] if len(preds) == 1 else and_(*preds)
    ret = _apply_returning(update(tbl).patch(patch).where(pred), tbl, into)
    stmt = ret.tag(tag) if tag is not None else ret
    return VersionedWritePlan(stmt=stmt, conflict_msg=conflict_msg, key_exists_stmt=exists_stmt)


def _resolve_delete_key_preds(
    target: object, value: object, *, has_value: bool
) -> tuple[type[Table], list[BoolPredicate]]:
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


def _resolve_delete_target(
    target: object,
    value: object,
    *,
    has_value: bool,
    version: object = MISSING_ARG,
) -> tuple[type[Table], list[BoolPredicate], str | None, Select[tuple[bool]] | None]:
    if isinstance(target, Table):
        if has_value:
            raise QueryBuildError("delete(instance) does not accept a second positional argument")
        if version is not MISSING_ARG:
            raise QueryBuildError(
                "delete(instance) uses the instance's hydrated xmin; do not pass version="
            )
        preds, conflict_msg = _resolve_instance_write_preds(
            target, verb="delete", action="deleting"
        )
        return type(target), preds, conflict_msg, None
    tbl, key_preds = _resolve_delete_key_preds(target, value, has_value=has_value)
    preds, conflict_msg, exists_stmt = _apply_key_version_preds(
        tbl, key_preds, version, verb="delete", action="deleting"
    )
    return tbl, preds, conflict_msg, exists_stmt


def build_delete_plan(
    target: object,
    value: object,
    *,
    has_value: bool,
    version: object = MISSING_ARG,
    into: object = None,
    tag: str | None = None,
) -> VersionedWritePlan:
    tbl, preds, conflict_msg, exists_stmt = _resolve_delete_target(
        target, value, has_value=has_value, version=version
    )
    pred = preds[0] if len(preds) == 1 else and_(*preds)
    stmt: Delete[object] | Returning[object] = delete(tbl).where(pred)
    if into is not None:
        stmt = _apply_returning(stmt, tbl, into)
    final = stmt.tag(tag) if tag is not None else stmt
    return VersionedWritePlan(stmt=final, conflict_msg=conflict_msg, key_exists_stmt=exists_stmt)
