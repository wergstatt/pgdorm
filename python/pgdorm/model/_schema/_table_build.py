"""Table metaclass build pipeline: column attachment, PK/generated/filter lints, and IR builder."""

import inspect
from collections.abc import Callable
from enum import IntEnum
from typing import Annotated, ClassVar, get_args, get_origin

from pgdorm.enums import DeferMode, GeneratedMode, OnDelete
from pgdorm.model._expr import (
    MAX_PG_IDENT_BYTES,
    ExprBase,
    ResolvedType,
    SchemaLintError,
    ValueExpr,
    _FieldSpec,
    finalize_field_defaults,
    resolve_pg_type,
    validate_snake_ident,
)
from pgdorm.model._fields import Col, ColBase, FkRef, GeneratedSpec, resolve_jsonb_type
from pgdorm.model._rules import (
    DiscriminatedRootInfo,
    Generated,
    Policy,
    TableConstraint,
    resolve_target_owner_and_col,
    table_info,
    try_table_info,
    validate_fk_col_name,
    validate_fk_col_type,
)


def validate_class_namespace_guardrails(cls_name: str, namespace: dict[str, object]) -> None:
    if "__indexes__" in namespace:
        raise SchemaLintError(
            f"{cls_name}: `__indexes__` is not supported; "
            "return `pg.Index(...)` from `__constraints__()`."
        )
    if "__checks__" in namespace:
        raise SchemaLintError(
            f"{cls_name}: `__checks__` is not supported; "
            "return `pg.Check(...)` from `__constraints__()`."
        )
    for hook in ("__constraints__", "__preserved_constraints__"):
        if hook in namespace and not isinstance(namespace[hook], classmethod):
            raise SchemaLintError(f"{cls_name}.{hook} must be declared as a `@classmethod`.")
    if "__default_filter__" in namespace:
        raw_df = namespace.get("__default_filter__")
        if raw_df is not None and not isinstance(raw_df, classmethod):
            raise SchemaLintError(
                f"{cls_name}.__default_filter__ must be a `@classmethod` (or None)."
            )
    for attr_name, val in namespace.items():
        if attr_name.startswith("__"):
            continue
        _reject_inline_constraint_or_policy(cls_name, attr_name, val)


def _reject_inline_constraint_or_policy(cls_name: str, attr_name: str, val: object) -> None:
    if isinstance(val, (TableConstraint, Policy)):
        raise SchemaLintError(
            f"{cls_name}.{attr_name}: {type(val).__name__} cannot be assigned as a class "
            "attribute; return it from `__constraints__()` or `__policies__()`."
        )
    if isinstance(val, tuple):
        for item in val:
            if isinstance(item, (TableConstraint, Policy)):
                raise SchemaLintError(
                    f"{cls_name}.{attr_name}: {type(item).__name__} cannot be assigned as a class "
                    "attribute; return it from `__constraints__()` or `__policies__()`."
                )


def _is_classvar(ann: object) -> bool:
    return ann is ClassVar or get_origin(ann) is ClassVar


def _contains_col_origin(ann: object) -> bool:
    if get_origin(ann) is Col:
        return True
    if get_origin(ann) is Annotated:
        args = get_args(ann)
        return bool(args) and _contains_col_origin(args[0])
    return False


def is_column_annotation(name: str, ann: object) -> bool:
    """Return True when an annotated class attribute declares a table column."""
    if name.startswith("__") or _is_classvar(ann):
        return False
    return not name.startswith("_") or _contains_col_origin(ann)


def _should_include_own_col(cls: type[object], cname: str, ann: object) -> bool:
    if _is_classvar(ann):
        return False
    if cname.startswith("__"):
        if _contains_col_origin(ann):
            raise SchemaLintError(
                f"{cls.__name__}.{cname}: column names starting with '__' are not allowed."
            )
        return False
    stripped = cls.__name__.lstrip("_")
    mangle_prefix = f"_{stripped}__" if stripped else ""
    if mangle_prefix and cname.startswith(mangle_prefix) and _contains_col_origin(ann):
        orig = f"__{cname.removeprefix(mangle_prefix)}"
        raise SchemaLintError(
            f"{cls.__name__}.{orig}: column names starting with '__' are not allowed "
            f"(Python name-mangled to '{cname}')."
        )
    return not cname.startswith("_") or _contains_col_origin(ann)


def _resolve_col_annotation(
    col_name: str, ann: object, spec: _FieldSpec, *, check_ident: bool
) -> ResolvedType:
    if check_ident:
        validate_snake_ident(col_name, kind="column name")
    if spec.is_jsonb:
        return resolve_jsonb_type(ann, col_origin=Col)
    return resolve_pg_type(ann, col_origin=Col)


def build_table_columns(
    cls: type[object],
    own_anns: dict[str, object],
    own_specs: dict[str, _FieldSpec],
    inherited_cols: dict[str, ColBase],
    inherited_order: list[str],
    *,
    is_read_only: bool,
    is_temp: bool,
    mode: str = "concrete",
) -> tuple[dict[str, ColBase], list[str], dict[str, ColBase]]:
    is_abstract = mode == "abstract"
    is_sti_variant = mode == "sti_variant"
    check_ident = not is_read_only and not is_abstract
    cols: dict[str, ColBase] = {}
    col_order: list[str] = []
    for cname in inherited_order:
        if check_ident:
            validate_snake_ident(cname, kind="column name")
        cloned = inherited_cols[cname].for_alias("")
        cloned.table_alias = None
        cloned.owner = cls
        cols[cname] = cloned
        col_order.append(cname)

    own_built: dict[str, ColBase] = {}
    for cname, ann in own_anns.items():
        if not _should_include_own_col(cls, cname, ann):
            continue
        spec = own_specs.get(cname, _FieldSpec())
        resolved = _resolve_col_annotation(cname, ann, spec, check_ident=check_ident)
        spec = finalize_field_defaults(spec, resolved.pg_type)
        col = Col(name=cname, resolved=resolved, owner=cls, spec=spec)
        _validate_special_field_spec(cls, col, spec, is_read_only=is_read_only, is_temp=is_temp)
        _attach_column_fk(
            cls,
            col,
            spec,
            is_read_only=is_read_only,
            is_temp=is_temp,
            is_sti_variant=is_sti_variant,
        )
        cols[cname] = col
        own_built[cname] = col
        if cname not in col_order:
            col_order.append(cname)

    _check_63_byte_col_collisions(cls, col_order)
    _check_updated_at_ignores(cls, cols)
    return cols, col_order, own_built


def _check_updated_at_ignores(cls: type[object], cols: dict[str, ColBase]) -> None:
    for col in cols.values():
        if not col.is_updated_at or not col.updated_at_ignore:
            continue
        if col.name in col.updated_at_ignore:
            raise SchemaLintError(
                f"{cls.__name__}.{col.name}: updated_at(ignore=...) cannot ignore itself."
            )
        unknown = [name for name in col.updated_at_ignore if name not in cols]
        if unknown:
            raise SchemaLintError(
                f"{cls.__name__}.{col.name}: updated_at(ignore=...) references unknown "
                f"column(s): {unknown}."
            )


def _check_63_byte_col_collisions(cls: type[object], col_order: list[str]) -> None:
    seen: dict[str, str] = {}
    for cname in col_order:
        trunc = cname.encode("utf-8")[:MAX_PG_IDENT_BYTES].decode("utf-8", errors="ignore")
        if trunc in seen:
            raise SchemaLintError(
                f"{cls.__name__}: columns '{seen[trunc]}' and '{cname}' collide after "
                "PostgreSQL 63-byte identifier truncation."
            )
        seen[trunc] = cname


def _validate_pk_and_public_id(
    cls: type[object], col: ColBase, spec: _FieldSpec, *, is_read_only: bool, is_temp: bool
) -> None:
    if spec.primary_key and col.nullable:
        raise SchemaLintError(f"{cls.__name__}.{col.name}: primary key column cannot be nullable.")
    if spec.primary_key:
        col.identity = not spec.is_partition_key and not is_read_only and not is_temp
    if spec.is_public_id and (col.pg_type != "uuid" or col.nullable):
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: pg.public_id() requires `Col[UUID]` (non-nullable)."
        )


def _validate_special_field_spec(
    cls: type[object],
    col: ColBase,
    spec: _FieldSpec,
    *,
    is_read_only: bool,
    is_temp: bool,
) -> None:
    _validate_pk_and_public_id(cls, col, spec, is_read_only=is_read_only, is_temp=is_temp)
    if spec.is_created_at and (col.pg_type not in ("timestamptz", "timestamp") or col.nullable):
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: pg.created_at() requires `Col[datetime]` (non-nullable)."
        )
    if spec.is_updated_at and (col.pg_type not in ("timestamptz", "timestamp") or col.nullable):
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: pg.updated_at() requires `Col[datetime]` (non-nullable)."
        )
    if spec.discriminator_target is not None:
        _validate_discriminator_col(cls, col, spec.discriminator_target)


def _validate_discriminator_col(cls: type[object], col: ColBase, target: object) -> None:
    if col.nullable:
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: discriminator column cannot be nullable."
        )
    if col.pg_type == "text" or col.pg_type.startswith("varchar"):
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: discriminator column cannot be a string type."
        )
    expected_name = f"{table_info(target).table}_id"
    if col.name != expected_name:
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: discriminator column must be named '{expected_name}'."
        )
    if col.enum_type is not target:
        t_name = target.__name__ if isinstance(target, type) else target
        raise SchemaLintError(
            f"{cls.__name__}.{col.name}: discriminator column must be annotated with Col[{t_name}]."
        )


def _attach_column_fk(
    cls: type[object],
    col: ColBase,
    spec: _FieldSpec,
    *,
    is_read_only: bool,
    is_temp: bool,
    is_sti_variant: bool,
) -> None:
    if spec.fk_target is not None:
        ref_owner, ref_col, is_pk_target = resolve_target_owner_and_col(spec.fk_target)
        ref_meta = table_info(ref_owner)
        ref_table = ref_meta.table
        if not is_sti_variant:
            validate_fk_col_name(
                cls,
                col.name,
                ref_table,
                ref_col.name,
                is_pk_or_logical=is_pk_target or spec.is_logical_fk,
            )
            validate_fk_col_type(cls, col, ref_owner, ref_col, is_logical=spec.is_logical_fk)
        defer = spec.fk_defer if isinstance(spec.fk_defer, DeferMode) else DeferMode.NOT_DEFERRABLE
        col.fk = FkRef(
            ref_schema=ref_meta.schema,
            ref_table=ref_table,
            ref_column=ref_col.name,
            on_delete=spec.fk_on_delete or OnDelete.RESTRICT,
            deferrable=defer.is_deferrable,
            initially_deferred=defer.is_initially_deferred,
            auto_index=spec.fk_auto_index,
            enforced=spec.fk_enforced,
            ref_owner=ref_owner,
        )
        return
    tt_meta = try_table_info(col.enum_type) if col.enum_type is not None else None
    if (
        tt_meta is not None
        and tt_meta.is_type_table
        and not is_read_only
        and not is_temp
        and spec.generated_mode is None
    ):
        ref_table = tt_meta.table
        ref_col_name = f"{ref_table}_id"
        if not is_sti_variant:
            validate_fk_col_name(cls, col.name, ref_table, ref_col_name, is_pk_or_logical=True)
        col.fk = FkRef(
            ref_schema=tt_meta.schema,
            ref_table=ref_table,
            ref_column=ref_col_name,
            on_delete=OnDelete.RESTRICT,
            ref_owner=col.enum_type,
        )


def validate_primary_key_rules(
    cls: type[object],
    cols: dict[str, ColBase],
    col_order: list[str],
    *,
    is_read_only: bool,
    is_temp: bool,
) -> None:
    if is_read_only or is_temp:
        return
    tbl_name = table_info(cls).table
    expected_pk = f"{tbl_name}_id"
    own_pks = [cols[c] for c in col_order if cols[c].primary_key and not cols[c].partition_key]
    if not own_pks:
        raise SchemaLintError(
            f"{cls.__name__}: managed table must declare primary key '{expected_pk}'."
        )
    if len(own_pks) > 1:
        raise SchemaLintError(
            f"{cls.__name__}: composite PK is forbidden on managed tables "
            "(use a surrogate BIGINT identity PK + pg.Unique(...) or pg.partition_key())."
        )
    pk_col = own_pks[0]
    if pk_col.name != expected_pk:
        raise SchemaLintError(
            f"{cls.__name__}: primary key must be named '{expected_pk}', got '{pk_col.name}'."
        )
    if pk_col.pg_type != "int8" or not pk_col.identity:
        raise SchemaLintError(
            f"{cls.__name__}.{pk_col.name}: managed primary key must be "
            f"`Col[int]` (BIGINT GENERATED BY DEFAULT AS IDENTITY), got {pk_col.pg_type!r}."
        )


def _resolve_inline_generated(
    cls: type[object], cols: dict[str, ColBase], specs: dict[str, _FieldSpec]
) -> tuple[list[Generated], set[str]]:
    resolved: list[Generated] = []
    seen: set[str] = set()
    for cname, sp in specs.items():
        if sp.generated_expr is None:
            continue
        expr_res = sp.generated_expr(cls)
        if not isinstance(expr_res, ValueExpr):
            raise TypeError(
                f"{cls.__name__}.{cname}: pg.generated(lambda t: ...) must return a Col or Expr, "
                f"got {type(expr_res).__name__}"
            )
        item = Generated(cols[cname], expr_res)
        mode = sp.generated_mode or GeneratedMode.VIRTUAL
        cols[cname].generated = GeneratedSpec(mode=mode, expr_sql=item.expr_sql, expr=item.expr)
        seen.add(cname)
        resolved.append(item)
    return resolved, seen


def resolve_generated_columns(
    cls: type[object], cols: dict[str, ColBase], specs: dict[str, _FieldSpec]
) -> tuple[Generated, ...]:
    gen_declared = {name for name, sp in specs.items() if sp.generated_mode is not None}
    resolved_list, seen = _resolve_inline_generated(cls, cols, specs)
    gen_fn = getattr(cls, "__generated__", None)
    raw_gens = gen_fn() if callable(gen_fn) else ()
    for item in raw_gens:
        if not isinstance(item, Generated):
            raise TypeError(
                f"{cls.__name__}.__generated__() items must be pg.Generated, "
                f"got {type(item).__name__}"
            )
        cname = item.col.name
        if cname not in gen_declared:
            raise SchemaLintError(
                f"{cls.__name__}.{cname}: __generated__() entry is not declared "
                "with pg.generated()."
            )
        if cname in seen:
            raise SchemaLintError(
                f"{cls.__name__}.{cname}: duplicate expression in __generated__()."
            )
        seen.add(cname)
        mode = specs[cname].generated_mode or GeneratedMode.VIRTUAL
        cols[cname].generated = GeneratedSpec(mode=mode, expr_sql=item.expr_sql, expr=item.expr)
        resolved_list.append(item)
    missing = gen_declared - seen
    if missing:
        raise SchemaLintError(
            f"{cls.__name__}: generated column(s) {sorted(missing)} has no entry "
            "in __generated__()."
        )
    return tuple(resolved_list)


def resolve_default_filters(
    cls: type[object],
) -> tuple[Callable[[type[object]], ExprBase | None], ...]:
    filters: list[Callable[[type[object]], ExprBase | None]] = []
    seen_funcs: set[object] = set()
    for base in reversed(cls.__mro__):
        if "__default_filter__" not in base.__dict__:
            continue
        raw = base.__dict__.get("__default_filter__")
        if raw is None:
            filters.clear()
            continue
        if not isinstance(raw, classmethod):
            raise SchemaLintError(
                f"{base.__name__}.__default_filter__ must be a `@classmethod` (or None)."
            )
        fn = raw.__func__
        if fn in seen_funcs or base.__name__ == "Table":
            continue
        seen_funcs.add(fn)
        probe = fn(cls)
        if probe is not None and not isinstance(probe, ExprBase):
            raise SchemaLintError(
                f"{base.__name__}.__default_filter__ must return pg.Expr[bool] or None, "
                f"got {type(probe).__name__}"
            )
        filters.append(fn)
    return tuple(filters)


def resolve_preserved_constraints(cls: type[object]) -> tuple[str, ...]:
    fn = getattr(cls, "__preserved_constraints__", None)
    raw = fn() if callable(fn) else ()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise SchemaLintError(
                f"{cls.__name__}.__preserved_constraints__() items must be non-empty str, "
                f"got {item!r}"
            )
        out.append(item.strip())
    return tuple(out)


def resolve_discriminator_info(
    cls: type[object], specs: dict[str, _FieldSpec]
) -> DiscriminatedRootInfo | None:
    disc_entries = [
        (name, sp.discriminator_target)
        for name, sp in specs.items()
        if sp.discriminator_target is not None
    ]
    if len(disc_entries) > 1:
        raise SchemaLintError(
            f"{cls.__name__}: cannot declare more than one pg.discriminator(...) column."
        )
    if not disc_entries:
        return None
    cname, tt = disc_entries[0]
    tt_cls: type[object] = tt if isinstance(tt, type) else type(tt)
    assert issubclass(tt_cls, IntEnum)
    return DiscriminatedRootInfo(discriminator_col=cname, type_table=tt_cls)


def capture_source_location(cls: type[object]) -> tuple[str, int] | None:
    try:
        src_file = inspect.getsourcefile(cls)
        _, lineno = inspect.getsourcelines(cls)
    except OSError, TypeError:
        return None
    else:
        return (src_file, lineno) if src_file else None
