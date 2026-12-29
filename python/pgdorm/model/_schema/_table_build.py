"""Table metaclass build pipeline: column attachment, PK/generated/filter lints, and IR builder."""

import annotationlib
import difflib
import inspect
from collections.abc import Iterable, Mapping
from enum import IntEnum
from typing import Annotated, ClassVar, Generic, Protocol, get_args, get_origin

from pgdorm.enums import DeferMode, GeneratedMode, OnDelete
from pgdorm.model._expr import (
    MAX_PG_IDENT_BYTES,
    ResolvedType,
    SchemaLintError,
    ValueExpr,
    _FieldSpec,
    finalize_field_defaults,
    resolve_pg_type,
    validate_snake_ident,
)
from pgdorm.model._fields import (
    Col,
    ColBase,
    FkRef,
    GeneratedSpec,
    _ShadowedAliasCol,
    resolve_jsonb_type,
)
from pgdorm.model._rules import (
    DiscriminatedRootInfo,
    Generated,
    Policy,
    ResolvedUnique,
    TableConstraint,
    collect_inherited_items,
    resolve_target_owner_and_col,
    table_info,
    try_table_info,
    validate_fk_col_name,
    validate_fk_col_type,
)

_FORBIDDEN_TABLE_ATTRS: dict[str, str] = {
    "__indexes__": "not supported; return `pgd.Index(...)` from `__constraints__()`.",
    "__checks__": "not supported; return `pgd.Check(...)` from `__constraints__()`.",
    "__table_args__": (
        "not supported; declare indexes, unique constraints, and checks in "
        "`@classmethod def __constraints__(cls)`."
    ),
    "__tablename__": (
        "not supported; pgdorm derives the SQL table name in snake_case from the "
        "Python class name (rename the class to change the table name)."
    ),
}

_PGDORM_TABLE_HOOKS: tuple[str, ...] = (
    "__constraints__",
    "__default_filter__",
    "__generated__",
    "__policies__",
    "__preserved_constraints__",
)

_RAW_ALLOWED_DUNDERS = (
    "__abc_impl__ __abstractmethods__ __annotate__ __annotate_func__ "
    "__annotations__ __class_getitem__ __classcell__ __classdictcell__ "
    "__conditional_annotations__ __doc__ __firstlineno__ __get_pydantic_core_schema__ "
    "__get_pydantic_json_schema__ __init_subclass__ __match_args__ __module__ "
    "__mro_entries__ __orig_bases__ __parameters__ __prepare__ __qualname__ __slots__ "
    "__static_attributes__ __subclasshook__ __test__ __type_params__ __weakref__ "
    "__abs__ __add__ __aenter__ __aexit__ __aiter__ __and__ __anext__ __await__ __bool__ "
    "__buffer__ __bytes__ __call__ __ceil__ __complex__ __contains__ __copy__ __deepcopy__ "
    "__del__ __delattr__ __delete__ __delitem__ __dir__ __divmod__ __enter__ __eq__ "
    "__exit__ __float__ __floor__ __floordiv__ __format__ __fspath__ __ge__ __get__ "
    "__getattr__ __getattribute__ __getitem__ __getnewargs__ __getnewargs_ex__ "
    "__getstate__ __gt__ __hash__ __iadd__ __iand__ __ifloordiv__ __ilshift__ __imatmul__ "
    "__imod__ __imul__ __index__ __init__ __int__ __invert__ __ior__ __ipow__ __irshift__ "
    "__isub__ __iter__ __itruediv__ __ixor__ __le__ __len__ __length_hint__ __lshift__ "
    "__lt__ __matmul__ __missing__ __mod__ __mul__ __ne__ __neg__ __new__ __or__ __pos__ "
    "__pow__ __radd__ __rand__ __rdivmod__ __reduce__ __reduce_ex__ __release_buffer__ "
    "__replace__ __repr__ __reversed__ __rfloordiv__ __rlshift__ __rmatmul__ __rmod__ "
    "__rmul__ __ror__ __round__ __rpow__ __rrshift__ __rshift__ __rsub__ __rtruediv__ "
    "__rxor__ __set__ __set_name__ __setattr__ __setitem__ __setstate__ __sizeof__ __str__ "
    "__sub__ __truediv__ __trunc__ __xor__"
)
_ALLOWED_TABLE_DUNDERS: frozenset[str] = frozenset(
    (*_PGDORM_TABLE_HOOKS, *_RAW_ALLOWED_DUNDERS.split())
)


def _check_dunder_namespace_attr(cls_name: str, attr_name: str, val: object) -> None:
    if attr_name in _FORBIDDEN_TABLE_ATTRS:
        raise SchemaLintError(f"{cls_name}: `{attr_name}` is {_FORBIDDEN_TABLE_ATTRS[attr_name]}")
    if isinstance(val, _FieldSpec):
        return
    if attr_name.endswith("__") and len(attr_name) > 4 and attr_name not in _ALLOWED_TABLE_DUNDERS:
        matches = difflib.get_close_matches(attr_name, _PGDORM_TABLE_HOOKS, n=1, cutoff=0.6)
        hint = (
            f"did you mean `{matches[0]}`?"
            if matches
            else f"recognized pgdorm hooks are {', '.join(_PGDORM_TABLE_HOOKS)}."
        )
        raise SchemaLintError(f"{cls_name}: unknown dunder attribute `{attr_name}`; {hint}")


def validate_class_namespace_guardrails(cls_name: str, namespace: dict[str, object]) -> None:
    if isinstance(namespace.get("Meta"), type):
        raise SchemaLintError(
            f"{cls_name}: inner `class Meta` is not supported; pass `schema=...` as a "
            "class keyword argument and return constraints from `__constraints__()`."
        )
    for hook in ("__constraints__", "__generated__", "__preserved_constraints__"):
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
            _check_dunder_namespace_attr(cls_name, attr_name, val)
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


def contains_col_origin(ann: object) -> bool:
    if get_origin(ann) is Col:
        return True
    if get_origin(ann) is Annotated:
        args = get_args(ann)
        return bool(args) and contains_col_origin(args[0])
    return False


def is_column_annotation(name: str, ann: object) -> bool:
    """Return True when an annotated class attribute declares a table column."""
    if name.startswith("__") or _is_classvar(ann):
        return False
    return not name.startswith("_") or contains_col_origin(ann)


def _should_include_own_col(cls: type[object], cname: str, ann: object) -> bool:
    if _is_classvar(ann):
        return False
    if cname.startswith("__"):
        if contains_col_origin(ann):
            raise SchemaLintError(
                f"{cls.__name__}.{cname}: column names starting with '__' are not allowed."
            )
        return False
    stripped = cls.__name__.lstrip("_")
    mangle_prefix = f"_{stripped}__" if stripped else ""
    if mangle_prefix and cname.startswith(mangle_prefix) and contains_col_origin(ann):
        orig = f"__{cname.removeprefix(mangle_prefix)}"
        raise SchemaLintError(
            f"{cls.__name__}.{orig}: column names starting with '__' are not allowed "
            f"(Python name-mangled to '{cname}')."
        )
    return not cname.startswith("_") or contains_col_origin(ann)


_PG_SYSTEM_COL_NAMES: frozenset[str] = frozenset(
    {"cmax", "cmin", "ctid", "tableoid", "xmax", "xmin"}
)


def _resolve_col_annotation(
    cls_name: str, col_name: str, ann: object, spec: _FieldSpec, *, check_ident: bool
) -> ResolvedType:
    if col_name in _PG_SYSTEM_COL_NAMES:
        raise SchemaLintError(
            f"{cls_name}.{col_name}: '{col_name}' is a PostgreSQL system column name and cannot "
            "be declared as a table column."
        )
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
        resolved = _resolve_col_annotation(cls.__name__, cname, ann, spec, check_ident=check_ident)
        from pgdorm.model._schema._pydantic import resolve_pydantic_col_type  # noqa: PLC0415

        pyd_type = resolve_pydantic_col_type(cls.__name__, cname, ann, is_jsonb=spec.is_jsonb)
        spec = finalize_field_defaults(spec, resolved.pg_type)
        col_cls: type[Col[object]] = _ShadowedAliasCol if cname == "alias" else Col
        col = col_cls(name=cname, resolved=resolved, owner=cls, spec=spec)
        col.pydantic_type = pyd_type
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

    if is_temp and mode == "concrete":
        _finalize_temp_pk_columns(cols, col_order)
    _check_63_byte_col_names(cls, col_order)
    _check_updated_at_ignores(cls, cols)
    return cols, col_order, own_built


_TEMP_IDENTITY_PK_PG_TYPES: frozenset[str] = frozenset({"int2", "int4", "int8"})


def _finalize_temp_pk_columns(cols: dict[str, ColBase], col_order: list[str]) -> None:
    pk_cols = [cols[c] for c in col_order if cols[c].primary_key]
    is_single = len(pk_cols) == 1
    for col in pk_cols:
        if is_single and not col.partition_key and col.pg_type in _TEMP_IDENTITY_PK_PG_TYPES:
            col.identity = True
        else:
            col.identity = False
            col.server_managed = False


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


def validate_ident_byte_len(cls_name: str, kind: str, name: str, *, fix: str) -> None:
    """Reject PostgreSQL identifiers exceeding the 63-byte NAMEDATALEN limit."""
    n_bytes = len(name.encode("utf-8"))
    if n_bytes > MAX_PG_IDENT_BYTES:
        raise SchemaLintError(
            f"{cls_name}: {kind} {name!r} is {n_bytes} bytes, exceeding PostgreSQL's "
            f"{MAX_PG_IDENT_BYTES}-byte identifier limit; {fix}."
        )


def _check_63_byte_col_names(cls: type[object], col_order: list[str]) -> None:
    for cname in col_order:
        validate_ident_byte_len(
            cls.__name__,
            "column name",
            cname,
            fix=f"shorten column '{cname}' to at most {MAX_PG_IDENT_BYTES} UTF-8 bytes",
        )


def validate_resolved_constraints_and_uniques(
    cls: type[object], cols: dict[str, ColBase], col_order: list[str]
) -> None:
    """Check 63-byte limits on constraint/index names and reject duplicate unique rules."""
    meta = table_info(cls)
    check_constraint_and_index_ident_lens(
        cls.__name__,
        (
            *(fk.name for fk in meta.resolved_fks if fk.name is not None),
            *(
                item.name
                for item in (
                    *meta.resolved_uniques,
                    *meta.resolved_temporal,
                    *meta.resolved_excludes,
                    *meta.resolved_checks,
                )
            ),
        ),
        (ix.name for ix in meta.resolved_indexes),
    )
    _check_duplicate_unique_rules(cls, cols, col_order, meta.resolved_uniques)


def check_constraint_and_index_ident_lens(
    cls_name: str, constraint_names: Iterable[str], index_names: Iterable[str]
) -> None:
    """Validate 63-byte PostgreSQL identifier limits for resolved constraint and index names."""
    for name in constraint_names:
        validate_ident_byte_len(
            cls_name,
            "constraint name",
            name,
            fix="shorten the explicit constraint `name=` to at most 63 UTF-8 bytes",
        )
    for name in index_names:
        validate_ident_byte_len(
            cls_name,
            "index name",
            name,
            fix="shorten the explicit index `name=` to at most 63 UTF-8 bytes",
        )


def _check_duplicate_unique_rules(
    cls: type[object],
    cols: dict[str, ColBase],
    col_order: list[str],
    resolved_uniques: tuple[ResolvedUnique, ...],
) -> None:
    inline_uniques = {cname for cname in col_order if cols[cname].unique}
    seen_unique_cols: set[tuple[str, ...]] = set()
    for uq in resolved_uniques:
        uq_cols = uq.columns
        if len(uq_cols) == 1 and uq_cols[0] in inline_uniques:
            cname = uq_cols[0]
            raise SchemaLintError(
                f"{cls.__name__}.{cname}: duplicate unique rule — column '{cname}' already "
                "declares `unique=` inline and is also in `pgd.Unique(...)`; remove either "
                "`unique=` on the column or `pgd.Unique(...)` from `__constraints__()`."
            )
        if uq_cols in seen_unique_cols:
            cols_desc = ", ".join(uq_cols)
            raise SchemaLintError(
                f"{cls.__name__}: duplicate `pgd.Unique({cols_desc})` constraint in "
                "`__constraints__()`; keep only one unique constraint for these columns."
            )
        seen_unique_cols.add(uq_cols)


def _validate_pk_and_public_id(
    cls: type[object], col: ColBase, spec: _FieldSpec, *, is_read_only: bool, is_temp: bool
) -> None:
    if spec.primary_key and col.nullable:
        raise SchemaLintError(f"{cls.__name__}.{col.name}: primary key column cannot be nullable.")
    if spec.primary_key:
        if is_temp:
            col.identity = not spec.is_partition_key and col.pg_type in _TEMP_IDENTITY_PK_PG_TYPES
        else:
            col.identity = not spec.is_partition_key and not is_read_only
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


def _generated_item_key(item: object) -> object | None:
    return item._dedup_key() if isinstance(item, Generated) else None


def resolve_generated_columns(
    cls: type[object], cols: dict[str, ColBase], specs: dict[str, _FieldSpec]
) -> tuple[Generated, ...]:
    gen_declared = {name for name, sp in specs.items() if sp.generated_mode is not None}
    resolved_list, seen = _resolve_inline_generated(cls, cols, specs)
    raw_gens = collect_inherited_items(cls, "__generated__", _generated_item_key)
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


def _preserved_item_key(item: object) -> object | None:
    return item.strip() if isinstance(item, str) and item.strip() else None


def resolve_preserved_constraints(cls: type[object]) -> tuple[str, ...]:
    raw = collect_inherited_items(cls, "__preserved_constraints__", _preserved_item_key)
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


def extract_own_annotations(
    namespace: Mapping[str, object],
    fmt: annotationlib.Format = annotationlib.Format.VALUE,
) -> dict[str, object]:
    anns = namespace.get("__annotations__")
    if isinstance(anns, Mapping):
        return dict(anns)
    annotate = annotationlib.get_annotate_from_class_namespace(namespace)
    if annotate is not None:
        return dict(annotationlib.call_annotate_function(annotate, fmt))
    return {}


def _own_anns_safe(base: type) -> dict[str, object]:
    try:
        return extract_own_annotations(base.__dict__, annotationlib.Format.VALUE)
    except NameError:
        return extract_own_annotations(base.__dict__, annotationlib.Format.FORWARDREF)


def _base_declares_columns(base: type) -> bool:
    if any(isinstance(v, _FieldSpec) for v in base.__dict__.values()):
        return True
    return any(contains_col_origin(ann) for ann in _own_anns_safe(base).values())


def _is_user_protocol(base: type) -> bool:
    return base is not Protocol and base.__dict__.get("_is_protocol") is True


def _base_lacks_slots(base: type) -> bool:
    raw_slots = base.__dict__.get("__slots__")
    if raw_slots is None:
        return True
    slots = (raw_slots,) if isinstance(raw_slots, str) else raw_slots
    return "__dict__" in slots


def _validate_protocol_base(cls_name: str, anc: type) -> None:
    if any(isinstance(v, _FieldSpec) for v in anc.__dict__.values()):
        raise SchemaLintError(
            f"{cls_name}: Protocol base {anc.__name__} declares field specifiers. "
            f"Write `class {anc.__name__}(pgd.Table, abstract=True):` or keep the Protocol "
            "annotation-only."
        )
    if _base_lacks_slots(anc):
        raise SchemaLintError(
            f"{cls_name}: Protocol base {anc.__name__} must define `__slots__ = ()` "
            "so Table rows do not get a `__dict__`."
        )


def _validate_non_table_ancestor(cls_name: str, anc: type) -> None:
    if _is_user_protocol(anc):
        _validate_protocol_base(cls_name, anc)
        return
    if _base_declares_columns(anc):
        raise SchemaLintError(
            f"{cls_name}: base class {anc.__name__} declares columns but is not a "
            f"Table. Write `class {anc.__name__}(pgd.Table, abstract=True):`."
        )
    if _base_lacks_slots(anc):
        raise SchemaLintError(
            f"{cls_name}: non-Table mixin {anc.__name__} must define `__slots__ = ()` "
            "(or subclass `pgd.Table` with `abstract=True`) so rows do not get "
            "a `__dict__`."
        )


def validate_base_classes(cls_name: str, bases: tuple[type, ...]) -> None:
    """Reject non-Table mixins and Protocol bases that leak `__dict__` or misdeclare columns."""
    seen: set[type] = set()
    for base in bases:
        for anc in base.__mro__:
            if (
                anc is object
                or anc in (Generic, Protocol)
                or anc in seen
                or try_table_info(anc) is not None
            ):
                continue
            seen.add(anc)
            _validate_non_table_ancestor(cls_name, anc)


def validate_protocol_columns(cls: type[object], cols: Mapping[str, ColBase]) -> None:
    """Ensure every concrete Table implementing a Protocol declares all Protocol columns."""
    for anc in cls.__mro__:
        if not _is_user_protocol(anc):
            continue
        missing = [
            k
            for k, ann in _own_anns_safe(anc).items()
            if is_column_annotation(k, ann) and contains_col_origin(ann) and k not in cols
        ]
        if missing:
            raise SchemaLintError(
                f"{cls.__name__}: missing column(s) {missing} declared on Protocol base "
                f"{anc.__name__}."
            )
