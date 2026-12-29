"""Lightweight schema-less, PK-less `pgd.Shape` column-shape classes for CTEs, LATERAL, and SRFs."""

import annotationlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Annotated, ClassVar, Never, TypeIs, get_args, get_origin

from pgdorm._compat import TypeForm, disjoint_base, frozendict
from pgdorm.model._expr import (
    MAX_PG_IDENT_BYTES,
    UNSET,
    ResolvedType,
    SchemaLintError,
    _FieldSpec,
    resolve_pg_type,
    to_snake_case,
    validate_snake_ident,
)
from pgdorm.model._fields import Col, ColBase, resolve_jsonb_type
from pgdorm.model._rules import Policy, TableConstraint, try_table_info

_FORBIDDEN_SHAPE_HOOKS: frozenset[str] = frozenset(
    {
        "__checks__",
        "__constraints__",
        "__default_filter__",
        "__generated__",
        "__indexes__",
        "__policies__",
        "__preserved_constraints__",
        "__table_args__",
        "__tablename__",
    }
)
_PG_SYSTEM_COL_NAMES: frozenset[str] = frozenset(
    {"cmax", "cmin", "ctid", "tableoid", "xmax", "xmin"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ShapeInfo:
    """Immutable column-shape metadata attached at `__pg_shape__` on `Shape` and `ShapeAlias`."""

    name: str
    abstract: bool = False
    alias: str | None = None
    shape_cls: type[Shape] | None = None
    columns: Mapping[str, ColBase] = field(default_factory=frozendict)
    column_order: tuple[str, ...] = ()

    @staticmethod
    def try_of(obj: AnyShape | type | str | None) -> ShapeInfo | None:
        """Return the `ShapeInfo` attached to a `Shape` class or `ShapeAlias`, or None."""
        if isinstance(obj, (ShapeMeta, ShapeAlias)):
            return obj.__pg_shape__
        return None

    @staticmethod
    def of(obj: AnyShape | type) -> ShapeInfo:
        """Return the `ShapeInfo` for a `Shape` class or `ShapeAlias`, raising TypeError."""
        info = ShapeInfo.try_of(obj)
        if info is None:
            raise TypeError(f"Expected a pgdorm Shape or ShapeAlias, got {obj!r}")
        return info


class _ShadowedShapeAliasCol[T](Col[T]):
    """Column descriptor named `alias` that points callers to `ShapeAlias(ShapeCls, ...)`."""

    __slots__ = ()

    def __call__(self, *args: object, **kwargs: object) -> Never:
        _ = (args, kwargs)
        raise TypeError(
            f"{self.owner.__name__}.alias is a column descriptor and shadows Shape.alias(); "
            f"use `pgdorm.typing.ShapeAlias({self.owner.__name__}, ...)` instead."
        )


def _validate_ident_bytes(owner_name: str, kind: str, ident: str) -> None:
    n_bytes = len(ident.encode("utf-8"))
    if n_bytes > MAX_PG_IDENT_BYTES:
        raise SchemaLintError(
            f"{owner_name}: {kind} {ident!r} is {n_bytes} bytes, exceeding PostgreSQL's "
            f"{MAX_PG_IDENT_BYTES}-byte identifier limit."
        )


def _extract_annotations(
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


def _is_classvar(ann: object) -> bool:
    return ann is ClassVar or get_origin(ann) is ClassVar


def _contains_col_origin(ann: object) -> bool:
    if get_origin(ann) is Col:
        return True
    if get_origin(ann) is Annotated:
        args = get_args(ann)
        return bool(args) and _contains_col_origin(args[0])
    return False


def _base_has_col_declarations(base: type) -> bool:
    if any(isinstance(v, _FieldSpec) for v in base.__dict__.values()):
        return True
    anns = _extract_annotations(base.__dict__, annotationlib.Format.FORWARDREF)
    return any(_contains_col_origin(ann) for ann in anns.values())


def _parse_shape_kwargs(cls_name: str, class_kwargs: Mapping[str, object]) -> bool:
    if "schema" in class_kwargs:
        raise SchemaLintError(
            f"{cls_name}: pgd.Shape is schema-less and does not accept `schema=`; "
            "use pgd.Table for database tables."
        )
    if "name" in class_kwargs:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` overrides are forbidden; rename the Python class "
            f"or use `{cls_name}.alias(...)`."
        )
    extra = sorted(k for k in class_kwargs if k != "abstract")
    if extra:
        raise TypeError(f"{cls_name}: unexpected Shape keyword argument(s): {extra}")
    abstract_raw = class_kwargs.get("abstract", False)
    if not isinstance(abstract_raw, bool):
        raise TypeError(f"{cls_name}: `abstract=` must be a bool, got {abstract_raw!r}")
    return abstract_raw


def _validate_shape_namespace(cls_name: str, namespace: Mapping[str, object]) -> None:
    if isinstance(namespace.get("Meta"), type):
        raise SchemaLintError(f"{cls_name}: inner `class Meta` is not supported on pgd.Shape.")
    for attr_name, val in namespace.items():
        if attr_name in _FORBIDDEN_SHAPE_HOOKS:
            raise SchemaLintError(
                f"{cls_name}: `{attr_name}` is a table hook and is not valid on pgd.Shape."
            )
        if isinstance(val, (TableConstraint, Policy)):
            raise SchemaLintError(
                f"{cls_name}.{attr_name}: {type(val).__name__} is not valid on pgd.Shape."
            )


def _validate_shape_bases(cls_name: str, bases: tuple[type, ...]) -> None:
    seen_anc: set[type] = set()
    for base in bases:
        for anc in base.__mro__:
            if anc is object or anc in seen_anc:
                continue
            seen_anc.add(anc)
            if try_table_info(anc) is not None:
                raise SchemaLintError(
                    f"{cls_name}: pgd.Shape cannot inherit from Table or TypeTable {anc.__name__}."
                )
            if not isinstance(anc, ShapeMeta) and _base_has_col_declarations(anc):
                raise SchemaLintError(
                    f"{cls_name}: base class {anc.__name__} declares columns but is not a Shape. "
                    f"Write `class {anc.__name__}(pgd.Shape, abstract=True):`."
                )


def _merge_inherited_col(
    cls_name: str, cname: str, new_col: ColBase, cols: dict[str, ColBase], order: list[str]
) -> None:
    prev = cols.get(cname)
    if prev is not None and (prev.pg_type != new_col.pg_type or prev.nullable != new_col.nullable):
        raise SchemaLintError(
            f"{cls_name}.{cname}: conflicting inherited Shape column definitions "
            f"({prev.pg_type}, nullable={prev.nullable}) vs "
            f"({new_col.pg_type}, nullable={new_col.nullable})."
        )
    cols[cname] = new_col
    if cname not in order:
        order.append(cname)


def _collect_inherited_shape_cols(
    cls_name: str, bases: tuple[type, ...]
) -> tuple[dict[str, ColBase], list[str]]:
    _validate_shape_bases(cls_name, bases)
    cols: dict[str, ColBase] = {}
    order: list[str] = []
    for base in reversed(bases):
        b_info = ShapeInfo.try_of(base)
        if b_info is not None and base.__name__ != "Shape":
            for cname in b_info.column_order:
                _merge_inherited_col(cls_name, cname, b_info.columns[cname], cols, order)
    return cols, order


def _validate_shape_field_spec(cls_name: str, cname: str, spec: _FieldSpec) -> None:
    if spec.primary_key:
        raise SchemaLintError(
            f"{cls_name}.{cname}: pgd.Shape has no primary key; remove `pgd.pk()`."
        )
    if spec.fk_target is not None or spec.is_self_fk or spec.is_logical_fk:
        raise SchemaLintError(f"{cls_name}.{cname}: pgd.Shape cannot declare foreign keys.")
    if spec.unique or spec.index:
        raise SchemaLintError(
            f"{cls_name}.{cname}: pgd.Shape cannot declare unique constraints or indexes."
        )
    if (
        spec.is_partition_key
        or spec.generated_mode is not None
        or spec.discriminator_target is not None
    ):
        raise SchemaLintError(
            f"{cls_name}.{cname}: pgd.Shape cannot declare partition keys, generated columns, "
            "or discriminators."
        )
    if spec.is_public_id or spec.is_created_at or spec.is_updated_at or spec.server_managed:
        raise SchemaLintError(
            f"{cls_name}.{cname}: pgd.Shape cannot declare server-managed table field specifiers; "
            "annotate with `pgd.Col[...]` directly."
        )
    if (
        spec.default is not UNSET
        or spec.default_factory is not None
        or spec.default_sql is not None
    ):
        raise SchemaLintError(
            f"{cls_name}.{cname}: pgd.Shape columns cannot declare default values."
        )


def _should_include_shape_col(cls_name: str, cname: str, ann: object) -> bool:
    if _is_classvar(ann):
        return False
    if cname.startswith("__"):
        if _contains_col_origin(ann):
            raise SchemaLintError(
                f"{cls_name}.{cname}: column names starting with '__' are not allowed."
            )
        return False
    stripped = cls_name.lstrip("_")
    mangle_prefix = f"_{stripped}__" if stripped else ""
    if mangle_prefix and cname.startswith(mangle_prefix) and _contains_col_origin(ann):
        orig = f"__{cname.removeprefix(mangle_prefix)}"
        raise SchemaLintError(
            f"{cls_name}.{orig}: column names starting with '__' are not allowed."
        )
    if cname.startswith("_") and not _contains_col_origin(ann):
        return False
    if not _contains_col_origin(ann):
        raise SchemaLintError(
            f"{cls_name}.{cname}: pgd.Shape columns must be annotated with `pgd.Col[T]`."
        )
    return True


def _resolve_shape_col_type(
    cls_name: str, cname: str, ann: object, spec: _FieldSpec, *, check_ident: bool
) -> ResolvedType:
    if cname in _PG_SYSTEM_COL_NAMES:
        raise SchemaLintError(
            f"{cls_name}.{cname}: '{cname}' is a PostgreSQL system column name and cannot "
            "be declared on pgd.Shape."
        )
    if check_ident:
        validate_snake_ident(cname, kind="column name")
    _validate_ident_bytes(cls_name, "column name", cname)
    if spec.is_jsonb:
        return resolve_jsonb_type(ann, col_origin=Col)
    return resolve_pg_type(ann, col_origin=Col)


def _build_shape_columns(
    cls_obj: type[object],
    shape_name: str,
    own_anns: Mapping[str, object],
    own_specs: Mapping[str, _FieldSpec],
    inh_cols: Mapping[str, ColBase],
    inh_order: list[str],
    *,
    abstract: bool,
) -> tuple[dict[str, ColBase], tuple[str, ...]]:
    cls_name = cls_obj.__name__
    check_ident = not abstract
    cols: dict[str, ColBase] = {}
    col_order: list[str] = []
    for cname in inh_order:
        if check_ident:
            validate_snake_ident(cname, kind="column name")
        _validate_ident_bytes(cls_name, "column name", cname)
        cloned = inh_cols[cname].for_alias(shape_name)
        cloned.owner = cls_obj
        cols[cname] = cloned
        col_order.append(cname)
    for k in own_specs:
        if k not in own_anns:
            raise SchemaLintError(
                f"{cls_name}.{k}: column specifier requires a `pgd.Col[T]` type annotation."
            )
    for cname, ann in own_anns.items():
        if not _should_include_shape_col(cls_name, cname, ann):
            continue
        spec = own_specs.get(cname, _FieldSpec())
        _validate_shape_field_spec(cls_name, cname, spec)
        resolved = _resolve_shape_col_type(cls_name, cname, ann, spec, check_ident=check_ident)
        col_cls: type[Col[object]] = _ShadowedShapeAliasCol if cname == "alias" else Col
        col = col_cls(
            name=cname,
            resolved=resolved,
            owner=cls_obj,
            spec=spec,
            table_alias=shape_name,
        )
        cols[cname] = col
        if cname not in col_order:
            col_order.append(cname)
    return cols, tuple(col_order)


type _ShapeNsValue = (
    TypeForm[object]
    | Mapping[str, TypeForm[object]]
    | tuple[str, ...]
    | _FieldSpec
    | str
    | int
    | bool
    | None
)


class ShapeMeta(type):
    """Metaclass powering `pgd.Shape` column-shape classes."""

    __pg_shape__: ShapeInfo
    __pg_shape_name__: str

    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: Mapping[str, _ShapeNsValue],
        **class_kwargs: bool,
    ) -> ShapeMeta:
        if cls_name == "Shape" and not any(isinstance(b, ShapeMeta) for b in bases):
            base_cls = super().__new__(mcs, cls_name, bases, dict(namespace))
            type.__setattr__(base_cls, "__pg_shape__", ShapeInfo(name="", abstract=True))
            type.__setattr__(base_cls, "__pg_shape_name__", "")
            return base_cls

        abstract = _parse_shape_kwargs(cls_name, class_kwargs)
        _validate_shape_namespace(cls_name, namespace)
        inh_cols, inh_order = _collect_inherited_shape_cols(cls_name, bases)

        clean_ns = dict(namespace)
        own_specs: dict[str, _FieldSpec] = {}
        for k, v in list(clean_ns.items()):
            if isinstance(v, _FieldSpec):
                own_specs[k] = v
                clean_ns.pop(k)
        own_anns = _extract_annotations(namespace)
        for k, ann in own_anns.items():
            if (
                k in clean_ns
                and not _is_classvar(ann)
                and not (k.startswith("_") and not _contains_col_origin(ann))
            ):
                raise SchemaLintError(
                    f"{cls_name}.{k}: pgd.Shape columns cannot declare default values."
                )
        clean_ns.update(__slots__=())

        shape_name = "" if abstract else to_snake_case(cls_name)
        if not abstract:
            _validate_ident_bytes(cls_name, "shape name", shape_name)
            validate_snake_ident(shape_name, kind="shape name")

        cls_obj = super().__new__(mcs, cls_name, bases, clean_ns)
        cols, col_order = _build_shape_columns(
            cls_obj, shape_name, own_anns, own_specs, inh_cols, inh_order, abstract=abstract
        )
        if not abstract and not cols:
            raise SchemaLintError(
                f"{cls_name}: concrete pgd.Shape must declare at least one `pgd.Col[...]` column."
            )
        for cname, col in cols.items():
            type.__setattr__(cls_obj, cname, col)
        assert issubclass(cls_obj, Shape)
        info = ShapeInfo(
            name=shape_name,
            abstract=abstract,
            shape_cls=cls_obj,
            columns=frozendict(cols),
            column_order=col_order,
        )
        type.__setattr__(cls_obj, "__pg_shape__", info)
        type.__setattr__(cls_obj, "__pg_shape_name__", shape_name)
        return cls_obj


class ShapeAlias:
    """Aliased reference to a `pgd.Shape` (`PerGroup.alias('other')`) when used multiple times."""

    __slots__ = (
        "__pg_alias__",
        "__pg_columns__",
        "__pg_shape__",
        "__pg_shape_cls__",
        "__pg_shape_name__",
    )

    def __init__(self, shape_cls: type[Shape], alias_name: str) -> None:
        if (
            not isinstance(shape_cls, ShapeMeta)
            or shape_cls is Shape
            or shape_cls.__pg_shape__.abstract
        ):
            raise TypeError(f"ShapeAlias expects a concrete pgd.Shape subclass, got {shape_cls!r}")
        if not isinstance(alias_name, str) or not alias_name.strip():
            raise ValueError("Shape alias must be a non-empty string.")
        clean = alias_name.strip()
        _validate_ident_bytes(shape_cls.__name__, "shape alias", clean)
        base_meta = shape_cls.__pg_shape__
        self.__pg_shape_cls__ = shape_cls
        self.__pg_alias__ = clean
        self.__pg_shape_name__ = clean
        self.__pg_columns__: dict[str, ColBase] = {
            cname: c.for_alias(clean) for cname, c in base_meta.columns.items()
        }
        self.__pg_shape__: ShapeInfo = replace(
            base_meta,
            name=clean,
            alias=clean,
            shape_cls=shape_cls,
            columns=frozendict(self.__pg_columns__),
        )

    @property
    def alias_name(self) -> str:
        return self.__pg_alias__

    @property
    def __name__(self) -> str:
        return f"{self.__pg_shape_cls__.__name__}({self.__pg_alias__})"

    def __getattr__(self, name: str) -> ColBase:
        if name in self.__pg_columns__:
            return self.__pg_columns__[name]
        raise AttributeError(f"ShapeAlias({self.__pg_alias__!r}) has no column {name!r}")


@disjoint_base
class Shape(metaclass=ShapeMeta):
    """Schema-less, PK-less query column shape for CTEs, LATERAL subqueries, and table functions."""

    __slots__ = ()

    __pg_shape__: ClassVar[ShapeInfo]
    __pg_shape_name__: ClassVar[str]

    def __init__(self, _never: Never, /) -> None:
        raise TypeError(
            f"{type(self).__name__} is a pgd.Shape (query column specification) "
            "and cannot be instantiated."
        )

    @classmethod
    def alias(cls, name: str) -> ShapeAlias:
        if cls is Shape or cls.__pg_shape__.abstract:
            raise TypeError(f"Cannot alias abstract Shape {cls.__name__}.")
        return ShapeAlias(cls, name)


type AnyShape = type[Shape] | ShapeAlias


def is_concrete_shape(obj: AnyShape | type | str | None) -> TypeIs[AnyShape]:
    """Return True if `obj` is a concrete `Shape` subclass or `ShapeAlias`."""
    if isinstance(obj, ShapeAlias):
        return True
    if isinstance(obj, ShapeMeta):
        return obj is not Shape and not obj.__pg_shape__.abstract
    return False
