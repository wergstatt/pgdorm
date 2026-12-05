from typing import Any, ClassVar, get_type_hints

from pgdorm.model import (
    Col,
    ColBase,
    Index,
    SchemaLintError,
    Table,
    camel_to_snake,
    col,
    extract_class_annotations,
    resolve_constraints,
    resolve_pg_type,
)
from pgdorm.query import Select
from pgdorm.view._lint import lint_view_projection


def _find_view_schema(mro: tuple[type, ...]) -> str | None:
    for base in mro[1:]:
        if base is View or base is Table:
            continue
        if (
            issubclass(base, View)
            and getattr(base, "__pg_abstract__", False)
            and (sch := getattr(base, "__pg_schema__", None)) is not None
        ):
            return sch
    return None


def _build_view_columns(cls: type[View]) -> tuple[dict[str, ColBase], tuple[str, ...]]:
    all_hints = get_type_hints(cls, include_extras=True)
    own_anns = extract_class_annotations(dict(cls.__dict__))
    columns: dict[str, ColBase] = {}
    order: list[str] = []
    for attr_name in own_anns:
        if attr_name.startswith("_"):
            continue
        hint = all_hints.get(attr_name)
        resolved = resolve_pg_type(hint, col_origin=Col)  # ty: ignore[invalid-type-form]
        spec = col()
        descriptor: ColBase = Col(
            name=attr_name,
            pg_type=resolved.pg_type,
            nullable=resolved.nullable,
            owner=cls,
            spec=spec,
            py_type=resolved.py_type,
            enum_type=resolved.enum_type,
            max_length=resolved.max_length,
            numeric_precision=resolved.numeric_precision,
            numeric_scale=resolved.numeric_scale,
            type_decorator=resolved.type_decorator,
            json_adapter=resolved.json_adapter,
        )
        setattr(cls, attr_name, descriptor)
        columns[attr_name] = descriptor
        order.append(attr_name)
    if not order:
        raise SchemaLintError(f"View {cls.__name__!r} must declare at least one Col[...] column.")
    return columns, tuple(order)


def _validate_view_schema(cls_name: str, schema: str | None, mro: tuple[type, ...]) -> str:
    resolved = schema if schema is not None else _find_view_schema(mro)
    if not resolved or not resolved.strip():
        raise SchemaLintError(
            f'View {cls_name!r}: explicit `schema="..."` is required '
            "(or inherit from an abstract View base)."
        )
    if resolved == "_pgdorm":
        raise SchemaLintError(f"View {cls_name!r}: schema '_pgdorm' is reserved for pgdorm.")
    return resolved


class View(Table, abstract=True):
    """Typed PostgreSQL `VIEW` backed by a `pg.Select` definition in `__query__`."""

    __slots__ = ()
    __pg_is_view__: ClassVar[bool] = True
    __pg_is_materialized_view__: ClassVar[bool] = False
    __pg_updatable__: ClassVar[bool] = False
    __pg_with_data__: ClassVar[bool] = True

    @classmethod
    def __query__(cls) -> Select[object]:
        raise NotImplementedError(f"View {cls.__name__!r} must implement __query__(cls).")

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        abstract: bool = False,
        updatable: bool = False,
        comment: str | None = None,
        with_data: bool = True,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        if "name" in kwargs:
            raise SchemaLintError(
                f"{cls.__name__}: explicit `name=` overrides are forbidden; "
                "view names are derived strictly from the class name in snake_case."
            )
        object.__init_subclass__(**kwargs)
        cls._reset_class_state(
            abstract=abstract,
            read_only=not updatable,
            optimistic_lock=False,
            preserved_constraints=(),
        )
        cls.__pg_is_view__ = True
        cls.__pg_is_materialized_view__ = False
        cls.__pg_updatable__ = updatable
        cls.__pg_with_data__ = with_data
        cls.__pg_comment__ = comment
        cls.__pg_unlogged__ = False
        cls.__pg_temp_mode__ = None
        if abstract:
            cls.__pg_schema__ = schema if schema is not None else _find_view_schema(cls.__mro__)
            return
        resolved_schema = _validate_view_schema(cls.__name__, schema, cls.__mro__)
        cls.__pg_schema__ = resolved_schema
        cls.__pg_table__ = camel_to_snake(cls.__name__)
        columns, order = _build_view_columns(cls)
        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = order
        cls.__pg_own_columns__ = order
        cls.__pg_resolved_fks__ = ()
        cls.__pg_resolved_uniques__ = ()
        cls.__pg_resolved_indexes__ = ()
        cls.__pg_resolved_temporal__ = ()
        query = cls.__query__()
        if not isinstance(query, Select):
            raise SchemaLintError(
                f"View {cls.__name__!r}: __query__() must return a pg.Select, "
                f"got {type(query).__name__}."
            )
        lint_view_projection(cls.__name__, tuple(columns[n] for n in order), query)


class MaterializedView(View, abstract=True):
    """Typed PostgreSQL `MATERIALIZED VIEW` with optional indexes and `REFRESH` support."""

    __slots__ = ()
    __pg_is_materialized_view__: ClassVar[bool] = True

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        abstract: bool = False,
        with_data: bool = True,
        comment: str | None = None,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        if kwargs.pop("updatable", False):
            raise SchemaLintError(
                f"MaterializedView {cls.__name__!r}: materialized views are always read-only."
            )
        super().__init_subclass__(
            schema=schema,
            abstract=abstract,
            updatable=False,
            comment=comment,
            with_data=with_data,
            **kwargs,
        )
        cls.__pg_is_materialized_view__ = True
        if abstract:
            return
        raw_constraints = cls.__constraints__()
        for item in raw_constraints:
            if not isinstance(item, Index):
                raise SchemaLintError(
                    f"MaterializedView {cls.__name__!r}: only pg.Index constraints are allowed "
                    f"in __constraints__(), got {type(item).__name__}."
                )
        resolve_constraints(
            cls,  # ty: ignore[invalid-argument-type]
            cls.__pg_columns__,
            list(cls.__pg_column_order__),
        )
