"""Layer 1 of `pgdorm.model`: column descriptors, field specifiers, and typed JSONB resolution."""

from pgdorm._compat import TypeForm
from pgdorm.model._expr import ParamRef
from pgdorm.model._expr import param as _base_param
from pgdorm.model._fields._col import BoundCol as BoundCol
from pgdorm.model._fields._col import Col as Col
from pgdorm.model._fields._col import ColBase as ColBase
from pgdorm.model._fields._col import FkOptions as FkOptions
from pgdorm.model._fields._col import FkRef as FkRef
from pgdorm.model._fields._col import GeneratedSpec as GeneratedSpec
from pgdorm.model._fields._col import SetNull as SetNull
from pgdorm.model._fields._col import _ShadowedAliasCol as _ShadowedAliasCol
from pgdorm.model._fields._jsonb import _PydanticJsonbAdapter as _PydanticJsonbAdapter
from pgdorm.model._fields._jsonb import _SupportsBitOr as _SupportsBitOr
from pgdorm.model._fields._jsonb import build_type_adapter as build_type_adapter
from pgdorm.model._fields._jsonb import jsonb as jsonb
from pgdorm.model._fields._jsonb import resolve_jsonb_type as resolve_jsonb_type
from pgdorm.model._fields._specifiers import col as col
from pgdorm.model._fields._specifiers import created_at as created_at
from pgdorm.model._fields._specifiers import ctid as ctid
from pgdorm.model._fields._specifiers import discriminator as discriminator
from pgdorm.model._fields._specifiers import fk as fk
from pgdorm.model._fields._specifiers import generated as generated
from pgdorm.model._fields._specifiers import logical_fk as logical_fk
from pgdorm.model._fields._specifiers import partition_key as partition_key
from pgdorm.model._fields._specifiers import pk as pk
from pgdorm.model._fields._specifiers import public_id as public_id
from pgdorm.model._fields._specifiers import self_fk as self_fk
from pgdorm.model._fields._specifiers import updated_at as updated_at
from pgdorm.model._fields._specifiers import xmax as xmax
from pgdorm.model._fields._specifiers import xmin as xmin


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
