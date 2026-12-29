"""Layer 1 of `pgdorm.model`: column descriptors, field specifiers, and typed JSONB resolution."""

from pgdorm._compat import TypeForm
from pgdorm.model._expr import ParamRef
from pgdorm.model._expr import param as _base_param
from pgdorm.model._fields._col import (
    BoundCol,
    Col,
    ColBase,
    FkOptions,
    FkRef,
    GeneratedSpec,
    SetNull,
)
from pgdorm.model._fields._jsonb import (
    _PydanticJsonbAdapter,
    build_type_adapter,
    jsonb,
    resolve_jsonb_type,
)
from pgdorm.model._fields._specifiers import (
    col,
    created_at,
    ctid,
    discriminator,
    fk,
    generated,
    logical_fk,
    partition_key,
    pk,
    public_id,
    self_fk,
    updated_at,
    xmax,
    xmin,
)


def param[T](
    name: str,
    py_type: TypeForm[T],
    *,
    pg_type: str | None = None,
) -> ParamRef[T]:
    """Typed named parameter slot for `pg.prepare(...)` (supports scalars, arrays, JSONB models)."""
    return _base_param(
        name,
        py_type,
        pg_type=pg_type,
        _jsonb_resolver=lambda tp: resolve_jsonb_type(tp, col_origin=Col),
    )


__all__ = [
    "BoundCol",
    "Col",
    "ColBase",
    "FkOptions",
    "FkRef",
    "GeneratedSpec",
    "SetNull",
    "_PydanticJsonbAdapter",
    "build_type_adapter",
    "col",
    "created_at",
    "ctid",
    "discriminator",
    "fk",
    "generated",
    "jsonb",
    "logical_fk",
    "param",
    "partition_key",
    "pk",
    "public_id",
    "resolve_jsonb_type",
    "self_fk",
    "updated_at",
    "xmax",
    "xmin",
]
