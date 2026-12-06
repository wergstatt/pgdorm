from collections.abc import Mapping
from functools import lru_cache
from typing import Any

lazy from pydantic_core import SchemaValidator, core_schema


def _uses_validation_info(node: object) -> bool:
    if isinstance(node, Mapping):
        if node.get("type") == "with-info":
            return True
        if node.get("type") == "model":
            return False
        return any(_uses_validation_info(v) for v in node.values())
    if isinstance(node, list):
        return any(_uses_validation_info(v) for v in node)
    return False


def _unwrap_model_schema(
    raw_schema: Mapping[str, object],
) -> tuple[
    Mapping[str, object] | None,
    list[Mapping[str, object]],
    list[Any] | None,  # typing-boundary: pydantic_core dynamic CoreSchema definitions
]:
    definitions: list[Any] | None = None  # typing-boundary: pydantic_core CoreSchema definitions
    node: Mapping[str, object] = raw_schema
    if node.get("type") == "definitions":
        raw_defs = node.get("definitions")
        inner = node.get("schema")
        if not isinstance(raw_defs, list) or not isinstance(inner, Mapping):  # pragma: no cover
            return None, [], None
        definitions = raw_defs
        node = inner
        if node.get("type") == "definition-ref":
            target_ref = node.get("schema_ref")
            resolved = next(
                (d for d in definitions if isinstance(d, Mapping) and d.get("ref") == target_ref),
                None,
            )
            if resolved is None:  # pragma: no cover
                return None, [], None
            node = resolved
    after_wrappers: list[Mapping[str, object]] = []
    while node.get("type") == "function-after":
        inner = node.get("schema")
        if not isinstance(inner, Mapping):  # pragma: no cover
            return None, [], None
        after_wrappers.append(node)
        node = inner
    if node.get("type") != "model":
        return None, [], None
    return node, after_wrappers, definitions


def _extract_tuple_item_schemas(
    model: type[object],
    model_node: Mapping[str, object],
    field_order: tuple[str, ...],
) -> list[Any] | None:  # typing-boundary: pydantic_core dynamic CoreSchema list
    if (
        model_node.get("custom_init")
        or model_node.get("root_model")
        or getattr(model, "__private_attributes__", None)
    ):
        return None
    config = model_node.get("config")
    if isinstance(config, Mapping) and config.get("extra_fields_behavior") == "allow":
        return None
    inner = model_node.get("schema")
    if not isinstance(inner, Mapping) or inner.get("type") != "model-fields":
        return None
    fields_map = inner.get("fields")
    if (
        not isinstance(fields_map, Mapping)
        or len(field_order) != len(fields_map)
        or frozenset(field_order) != frozenset(fields_map)
    ):
        return None
    item_schemas: list[Any] = []  # typing-boundary: pydantic_core dynamic CoreSchema items
    for fname in field_order:
        fspec = fields_map[fname]
        if (
            not isinstance(fspec, Mapping)
            or "validation_alias" in fspec
            or _uses_validation_info(fschema := fspec.get("schema"))
        ):
            return None
        item_schemas.append(fschema)
    return item_schemas


@lru_cache(maxsize=256)
def compile_pydantic_tuple_validator(
    model: type[object],
    field_order: tuple[str, ...],
) -> Any | None:  # typing-boundary: returns lazy pydantic_core.SchemaValidator or None
    """Compile & cache a positional tuple `SchemaValidator` for `(model, field_order)`.

    Returns `None` when the model relies on `mode="before"`/`wrap`/`plain` model validators,
    validation aliases, `extra="allow"`, missing defaulted fields, private attributes, or
    `ValidationInfo` field validators — callers then fall back to `model_validate(kwargs)`.
    """
    raw_schema = getattr(model, "__pydantic_core_schema__", None)
    if not isinstance(raw_schema, Mapping):
        return None
    model_node, after_wrappers, definitions = _unwrap_model_schema(raw_schema)
    if model_node is None:
        return None
    item_schemas = _extract_tuple_item_schemas(model, model_node, field_order)
    if item_schemas is None:
        return None

    fields_set = frozenset(field_order)
    post_init: Any = (  # typing-boundary: optional BaseModel.model_post_init hook
        getattr(model, "model_post_init", None)
        if getattr(model, "__pydantic_post_init__", None)
        else None
    )
    _new = object.__new__
    _setattr = object.__setattr__

    def _build(vals: tuple[object, ...]) -> object:
        inst = _new(model)
        _setattr(inst, "__dict__", dict(zip(field_order, vals, strict=True)))
        _setattr(inst, "__pydantic_fields_set__", set(fields_set))
        _setattr(inst, "__pydantic_extra__", None)
        _setattr(inst, "__pydantic_private__", None)
        if post_init is not None:
            post_init(inst, None)
        return inst

    # typing-boundary: pydantic_core dynamic CoreSchema dict
    built: Any = core_schema.no_info_after_validator_function(
        _build,
        core_schema.tuple_schema(item_schemas),
    )
    for wrapper in reversed(after_wrappers):
        # typing-boundary: pydantic_core dynamic CoreSchema dict
        wrapped: Any = {**wrapper, "schema": built}
        built = wrapped
    if definitions is not None:
        built = core_schema.definitions_schema(built, definitions)
    config: Any = model_node.get("config")  # typing-boundary: pydantic_core CoreConfig
    return SchemaValidator(built, config=config)
