"""Compile any hydration target into one cached Python row constructor per `(target, columns)`."""

import dataclasses
import keyword
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import timedelta
from functools import lru_cache
from typing import Never, Protocol, runtime_checkable

from pydantic import ValidationError
from pydantic_core import ArgsKwargs

from pgdorm._compat import NamedTupleProto
from pgdorm.enums import PgInfinity
from pgdorm.model import ColBase, Interval, Table, TableInfo, TypeTable
from pgdorm.query._internal import (
    FieldPostSpec,
    FlatIntoTarget,
    NestedIncludeSlot,
    NestedIntoPlan,
    NestedIntoTarget,
    NestedScalarSlot,
    TuplePostTarget,
    compile_pydantic_dict_validator,
    compile_pydantic_list_validator,
    is_pydantic_row_model,
    split_union_members,
)
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import (
    HasProcessResult,
    check_column_oid_drift,
    find_slot_setter,
    lookup_table_col,
    require_slot_setter,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc

type _Row = Sequence[object]
type _Make = Callable[[_Row], object]
type _Fields = Sequence[tuple[str, str]]
type _PlanEntry = NestedScalarSlot | NestedIntoPlan | NestedIncludeSlot
type RowTarget = FlatIntoTarget | TuplePostTarget | NestedIntoTarget | type[object]
_TYPE_TABLE_INT_OIDS = (0, 20, 21, 23)


@runtime_checkable
class _PydValidatorProto(Protocol):
    def validate_python(self, value: object, /) -> object: ...


@runtime_checkable
class _PydFieldProto(Protocol):
    alias: object
    validation_alias: object


@runtime_checkable
class _PydDataclassProto(Protocol):
    __pydantic_core_schema__: object
    __pydantic_validator__: _PydValidatorProto
    __pydantic_fields__: Mapping[str, _PydFieldProto]


def _is_safe_ident(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


def _coerce_interval_post(val: object, interval_kind: str | None, label: str) -> object:
    if interval_kind == "timedelta" and isinstance(val, Interval):
        if val.months != 0:
            raise ValueError(
                f"Column {label!r} has non-zero months ({val.months}) and cannot convert to "
                "datetime.timedelta; annotate field as pgd.types.Interval instead"
            )
        return timedelta(days=val.days, microseconds=val.microseconds)
    if interval_kind == "pg_interval" and isinstance(val, timedelta):
        return Interval(
            months=0, days=val.days, microseconds=val.seconds * 1_000_000 + val.microseconds
        )
    return val


def _coerce_enum_post(val: object, enum_cls: type[object]) -> object:
    if isinstance(val, list):
        return [None if item is None else _coerce_enum_post(item, enum_cls) for item in val]
    return val if isinstance(val, enum_cls) else enum_cls(val)


def apply_field_post(val: object, spec: FieldPostSpec) -> object:
    """Apply a 6-tuple `FieldPostSpec` (enum, decorator, null/inf guards, interval) to a value."""
    enum_cls, type_dec, reject_none, reject_inf, interval_kind, label = spec
    if val is None:
        if reject_none:
            raise ValueError(f"Column {label!r} returned NULL for non-optional field")
        return None
    if isinstance(val, PgInfinity):
        if reject_inf:
            raise ValueError(
                f"Column {label!r} returned PostgreSQL {val.value!r} for non-PgInfinity field"
            )
        return val
    if interval_kind is not None:
        val = _coerce_interval_post(val, interval_kind, label)
    if type_dec is not None and isinstance(type_dec, HasProcessResult):
        val = type_dec.process_result_value(val)
    return val if enum_cls is None else _coerce_enum_post(val, enum_cls)


def _interval_kind(col: ColBase[object]) -> str | None:
    if col.pg_type != "interval":
        return None
    members = split_union_members(col.py_type)
    return "pg_interval" if Interval in members and timedelta not in members else "timedelta"


@lru_cache(maxsize=4096)
def column_post(col: ColBase[object]) -> Callable[[object], object] | None:
    """Single rule converting a non-NULL wire value into its declared Python column type."""
    proc = col.type_decorator.process_result_value if col.type_decorator is not None else None
    enum_cls, kind = col.enum_type, _interval_kind(col)
    if proc is None and enum_cls is None and kind is None:
        return None

    def _post(val: object) -> object:
        if kind is not None:
            val = _coerce_interval_post(val, kind, col.name)
        if proc is not None:
            val = proc(val)
        return val if enum_cls is None else _coerce_enum_post(val, enum_cls)

    return _post


def _null(label: str) -> object:
    raise ValueError(f"Column {label!r} returned NULL for non-optional field")


def _null_nested(cls: type[object]) -> object:
    kind = "TypeTable" if issubclass(cls, TypeTable) else "table"
    raise ValueError(f"Non-optional nested {kind} field {cls.__name__} received all-NULL columns")


def _bad_include_col(val: object, label: str) -> Never:
    raise TypeError(
        f"Expected list or None for include() column {label!r}, got {type(val).__name__}"
    )


def _try_pyd_dc_pos(
    cls: type[object], field_names: Sequence[str]
) -> tuple[Callable[[tuple[object, ...]], object], tuple[str, ...]] | None:
    if not (dataclasses.is_dataclass(cls) and isinstance(cls, _PydDataclassProto)):
        return None
    init_fields = tuple(f for f in dataclasses.fields(cls) if f.init)
    init_names = tuple(f.name for f in init_fields)
    pfields = cls.__pydantic_fields__
    if (
        len(init_names) != len(field_names)
        or set(init_names) != set(field_names)
        or any(f.kw_only for f in init_fields)
        or any(
            (pf := pfields.get(n)) is not None and (pf.alias or pf.validation_alias)
            for n in init_names
        )
    ):
        return None
    validate = cls.__pydantic_validator__.validate_python

    def _build(args: tuple[object, ...]) -> object:
        try:
            return validate(ArgsKwargs(args))
        except ValidationError:
            return cls(**dict(zip(init_names, args, strict=True)))

    return _build, init_names


def _fills_slots(cls: type[object], names: Sequence[str]) -> bool:
    if not (
        dataclasses.is_dataclass(cls)
        and hasattr(cls, "__slots__")
        and not hasattr(cls, "__post_init__")
        and not hasattr(cls, "__pydantic_core_schema__")
    ):
        return False
    init_names = [f.name for f in dataclasses.fields(cls) if f.init]
    return (
        len(init_names) == len(names)
        and set(init_names) == set(names)
        and all(find_slot_setter(cls, n) is not None for n in names)
    )


def _ordered_plan_entries(plan: NestedIntoPlan) -> list[tuple[str, _PlanEntry]]:
    by_name: dict[str, _PlanEntry] = (
        {sc.field_name: sc for sc in plan.scalars}
        | dict(plan.children)
        | {inc.field_name: inc for inc in plan.includes}
    )
    return (
        [(fn, by_name[fn]) for fn in plan.field_order if fn in by_name]
        if plan.field_order
        else list(by_name.items())
    )


class _Gen:
    """Emit the body of `def make(row)`; every target builder returns a Python expression."""

    __slots__ = ("columns", "depth", "env", "lines")

    def __init__(self, width: int, columns: tuple[ColumnDesc, ...]) -> None:
        self.columns, self.depth = columns, 0
        self.env: dict[str, object] = {
            "new": object.__new__,
            "_null": _null,
            "_bad_inc": _bad_include_col,
        }
        self.lines = [f"{', '.join(f'v{i}' for i in range(width))}, = row"] if width else []

    def bind(self, obj: object, prefix: str = "k") -> str:
        name = f"{prefix}{len(self.env)}"
        self.env[name] = obj
        return name

    def emit(self, line: str) -> None:
        self.lines.append("    " * self.depth + line)

    def temp(self, expr: str) -> str:
        name = self.bind(None, "t")
        self.emit(f"{name} = {expr}")
        return name

    @contextmanager
    def block(self, head: str) -> Generator[None]:
        self.emit(head)
        self.depth += 1
        yield
        self.depth -= 1

    def convert(self, src: str, post: Callable[[object], object] | None) -> str:
        return src if post is None else f"(None if {src} is None else {self.bind(post)}({src}))"

    def field_post(self, src: str, spec: FieldPostSpec | None) -> str:
        if spec is None:
            return src
        enum_cls, type_dec, reject_none, reject_inf, iv_kind, label = spec
        if enum_cls is None and type_dec is None and reject_none and not reject_inf and not iv_kind:
            return f"({src} if {src} is not None else _null({label!r}))"
        return f"{self.bind(apply_field_post)}({src}, {self.bind(spec)})"

    def check_table_oids(
        self,
        cls: type[object],
        col_pairs: Sequence[tuple[str, int]],
        *,
        presence: tuple[int, ...] = (),
    ) -> None:
        if not self.columns or (info := TableInfo.try_of(cls)) is None:
            return
        if info.is_type_table:
            idxs = presence or tuple(i for name, i in col_pairs if name in info.pk_order)
            for idx in idxs:
                if (
                    idx < len(self.columns)
                    and self.columns[idx].type_oid not in _TYPE_TABLE_INT_OIDS
                ):
                    raise ValueError(
                        f"Schema drift hydrating TypeTable {cls.__name__}: "
                        f"expected integer OID, got OID {self.columns[idx].type_oid}"
                    )
            return
        for name, idx in col_pairs:
            if idx < len(self.columns):
                check_column_oid_drift(
                    cls, name, lookup_table_col(info, name), self.columns[idx].type_oid
                )

    def plain_table(self, cls: type[object], fields: _Fields) -> str:
        info, obj = TableInfo.of(cls), self.temp(f"new({self.bind(cls)})")
        supplied, xmin = 0, "None"
        for name, src in fields:
            if name == "xmin":
                xmin = src
            elif (col := info.columns.get(name)) is not None:
                supplied |= info.col_bits.get(name, 0)
                value = self.convert(src, column_post(col))
                slot = col._slot_name or f"_col_{name}"
                self.emit(
                    f"{obj}.{slot} = {value}"
                    if _is_safe_ident(slot)
                    else f"{self.bind(require_slot_setter(cls, slot))}({obj}, {value})"
                )
        if issubclass(cls, Table):
            self.emit(f"{obj}._pg_supplied_mask = {supplied}")
            self.emit(f"{obj}._pg_omitted_mask = {sum(info.col_bits.values()) ^ supplied}")
            self.emit(f"{obj}._pg_xmin = {xmin}")
        return obj

    def table(self, cls: type[object], fields: _Fields) -> str:
        info, by_name = TableInfo.of(cls), dict(fields)
        if info.is_type_table:
            pk = info.pk_order[0] if info.pk_order else ""
            return f"{self.bind(cls)}({by_name.get(pk, fields[0][1])})"
        disc = next((c for c, o in info.columns.items() if o.is_discriminator), None)
        if not info.variants or disc not in by_name:
            return self.plain_table(cls, fields)
        out, tag, enum_cls = self.temp("None"), by_name[disc], info.columns[disc].enum_type
        if enum_cls is not None:
            tag = self.temp(self.convert(tag, enum_cls))
        head = "if"
        for key, variant in info.variants.items():
            with self.block(f"{head} {tag} == {self.bind(key)}:"):
                self.emit(f"{out} = {self.plain_table(variant, fields)}")
            head = "elif"
        with self.block("else:"):
            self.emit(f"{out} = {self.plain_table(cls, fields)}")
        return out

    def _non_table_model(self, cls: type[object], fields: _Fields, *, as_dict: bool) -> str:
        if isinstance(cls, NamedTupleProto):
            by_name = dict(fields)
            return f"{self.bind(cls)}({', '.join(by_name[f] for f in cls._fields)})"
        if (validator := compile_pydantic_dict_validator(cls)) is not None:
            payload = f"{{{', '.join(f'{n!r}: {src}' for n, src in fields)}}}"
            if as_dict:
                return payload
            return f"{self.bind(validator.validate_python)}({payload}, by_alias=True, by_name=True)"
        names = [n for n, _ in fields]
        if (pyd_dc := _try_pyd_dc_pos(cls, names)) is not None:
            fn, order = pyd_dc
            by_name = dict(fields)
            return f"{self.bind(fn)}(({''.join(f'{by_name[f]}, ' for f in order)}))"
        if _fills_slots(cls, names):
            obj = self.temp(f"new({self.bind(cls)})")
            for name, src in fields:
                self.emit(f"{self.bind(require_slot_setter(cls, name))}({obj}, {src})")
            return obj
        cls_ref = self.bind(cls)
        return (
            f"{cls_ref}({', '.join(f'{n}={src}' for n, src in fields)})"
            if all(_is_safe_ident(n) for n in names)
            else f"{cls_ref}(**{{{', '.join(f'{n!r}: {src}' for n, src in fields)}}})"
        )

    def model(self, cls: type[object], fields: _Fields, *, as_dict: bool = False) -> str:
        if cls is tuple:
            return f"({''.join(f'{src}, ' for _, src in fields)})"
        if TableInfo.try_of(cls) is not None:
            return self.table(cls, fields)
        return self._non_table_model(cls, fields, as_dict=as_dict)

    def _inc_col_expr(self, var: str, label: str, *, wrapped: bool) -> str:
        seq = (
            f"(() if {var} is None else {var} if isinstance({var}, list) "
            f"else _bad_inc({var}, {label!r}))"
        )
        return f"(x[0] for x in {seq})" if wrapped else seq

    def _packed_collection_expr(
        self, inc: NestedIncludeSlot, src_var: str, *, as_dict: bool
    ) -> str:
        batch = None if as_dict else compile_pydantic_list_validator(inc.elem_cls)
        make = self.bind(_compile_packed_child(inc, as_dict=as_dict or batch is not None))
        src = self._inc_col_expr(src_var, inc.field_name, wrapped=False)
        items = f"[{make}(r) for r in {src}]"
        if batch is not None:
            items = f"{self.bind(batch.validate_python)}({items}, by_alias=True, by_name=True)"
        return f"tuple({items})" if inc.as_tuple else items

    def include(self, inc: NestedIncludeSlot, *, as_dict: bool) -> str:
        """Compile a child `include()` collection using the same row compiler."""
        names, cls, idx = inc.col_names, inc.elem_cls, inc.col_indices
        wrap = "tuple" if inc.as_tuple else "list"
        if not idx:
            return f"{wrap}()"
        if inc.packed_record:
            return self._packed_collection_expr(inc, f"v{idx[0]}", as_dict=as_dict)
        posts = tuple(inc.post_specs) + (None,) * max(0, len(names) - len(inc.post_specs))
        wrapped = set(inc.row_wrapped_cols)
        labels = [
            f"{inc.field_name}.{names[pos]}" if pos < len(names) else inc.field_name
            for pos in range(len(idx))
        ]
        if len(idx) == 1 and not (names and cls is not object):
            src = self._inc_col_expr(f"v{idx[0]}", labels[0], wrapped=0 in wrapped)
            item = self.field_post("x", posts[0] if posts else None)
            return f"{wrap}([{item} for x in {src}])"
        cols_expr = ", ".join(
            self._inc_col_expr(f"v{i}", labels[pos], wrapped=pos in wrapped)
            for pos, i in enumerate(idx)
        )
        rows = f"zip({cols_expr}, strict=True)"
        if len(names) != len(idx):
            return f"{wrap}({rows})"
        batch = None if as_dict else compile_pydantic_list_validator(cls)
        make = self.bind(_compile_child(cls, names, posts, as_dict=as_dict or batch is not None))
        items = f"[{make}(r) for r in {rows}]"
        if batch is not None:
            items = f"{self.bind(batch.validate_python)}({items}, by_alias=True, by_name=True)"
        return f"tuple({items})" if inc.as_tuple else items

    def _entry_expr(self, entry: _PlanEntry, *, as_dict: bool, child_dict: bool) -> str:
        if isinstance(entry, NestedScalarSlot):
            return self.field_post(f"v{entry.col_index}", entry.post)
        if isinstance(entry, NestedIncludeSlot):
            return self.include(entry, as_dict=as_dict)
        return self.node(entry, as_dict=child_dict)

    def node(self, plan: NestedIntoPlan, *, as_dict: bool = False) -> str:
        """Compile a typed `NestedIntoPlan` tree node."""
        cls = plan.model_cls
        if plan.is_table:
            self.check_table_oids(
                cls,
                [(sc.field_name, sc.col_index) for sc in plan.scalars],
                presence=plan.presence_indices,
            )
        out, checked = (
            self.temp("None"),
            bool(plan.presence_indices) and (plan.optional or plan.is_table),
        )
        if checked:
            with self.block(f"if {' and '.join(f'v{i} is None' for i in plan.presence_indices)}:"):
                self.emit(
                    "pass" if plan.optional else f"{self.bind(_null_nested)}({self.bind(cls)})"
                )
            self.emit("else:")
            self.depth += 1
        child_dict = as_dict and not plan.is_table and is_pydantic_row_model(cls)
        built = [
            (name, self._entry_expr(entry, as_dict=as_dict, child_dict=child_dict))
            for name, entry in _ordered_plan_entries(plan)
        ]
        guard_all_none = plan.optional and not plan.is_table and bool(built)
        if guard_all_none:
            built = [(name, self.temp(src)) for name, src in built]
            self.emit(f"if {' or '.join(f'{src} is not None' for _, src in built)}:")
            self.depth += 1
        self.emit(f"{out} = {self.model(cls, built, as_dict=as_dict)}")
        self.depth -= int(checked) + int(guard_all_none)
        return out

    def finish(self, expr: str, label: str) -> _Make:
        out: list[_Make] = []
        body = "\n    ".join([*self.lines, f"return {expr}"])
        src = f"def make(row):\n    {body}\n{self.bind(out)}.append(make)\n"
        exec(compile(src, f"<pgdorm row {label}>", "exec"), self.env)
        return out[0]


def _compile_packed_child(slot: NestedIncludeSlot, *, as_dict: bool) -> _Make:
    n_scalars = len(slot.col_names)
    gen = _Gen(n_scalars + len(slot.children), ())
    posts = tuple(slot.post_specs) + (None,) * max(0, n_scalars - len(slot.post_specs))
    by_field: dict[str, str] = {
        cname: gen.field_post(f"v{i}", post)
        for i, (cname, post) in enumerate(zip(slot.col_names, posts, strict=True))
    }
    for j, child in enumerate(slot.children):
        by_field[child.field_name] = gen._packed_collection_expr(
            child, f"v{n_scalars + j}", as_dict=as_dict
        )
    order = slot.field_order or (*slot.col_names, *(c.field_name for c in slot.children))
    fields = [(fn, by_field[fn]) for fn in order if fn in by_field]
    return gen.finish(gen.model(slot.elem_cls, fields, as_dict=as_dict), slot.elem_cls.__name__)


def _compile_child(
    cls: type[object],
    names: tuple[str, ...],
    posts: tuple[FieldPostSpec | None, ...],
    *,
    as_dict: bool,
) -> _Make:
    gen = _Gen(len(names), ())
    fields = [
        (n, gen.field_post(f"v{i}", p)) for i, (n, p) in enumerate(zip(names, posts, strict=True))
    ]
    return gen.finish(gen.model(cls, fields, as_dict=as_dict), cls.__name__)


def _compile(
    target: RowTarget, columns: tuple[ColumnDesc, ...], width: int, *, as_dict: bool
) -> _Make:
    gen, named = _Gen(width, columns), [(c.name, f"v{i}") for i, c in enumerate(columns)]
    if isinstance(target, TuplePostTarget):
        if len(target.posts) != width:
            raise ValueError(f"Row arity {width} does not match {len(target.posts)} post specs")
        return gen.finish(
            gen.model(
                tuple, [(str(i), gen.field_post(f"v{i}", p)) for i, p in enumerate(target.posts)]
            ),
            "tuple",
        )
    if isinstance(target, FlatIntoTarget):
        post_map = dict(target.posts)
        f_fields = [(n, gen.field_post(src, post_map.get(n))) for n, src in named]
        return gen.finish(
            gen.model(target.model_cls, f_fields, as_dict=as_dict), target.model_cls.__name__
        )
    if isinstance(target, NestedIntoTarget):
        return gen.finish(gen.node(target.plan, as_dict=as_dict), target.plan.model_cls.__name__)
    gen.check_table_oids(target, [(c.name, i) for i, c in enumerate(columns)])
    return gen.finish(gen.model(target, named, as_dict=as_dict), target.__name__)


def _root_class(target: RowTarget) -> object:
    if isinstance(target, FlatIntoTarget):
        return target.model_cls
    if isinstance(target, NestedIntoTarget):
        return target.plan.model_cls if not target.plan.optional else target
    return target


def _slot_variants(slot: NestedIncludeSlot) -> int:
    own = len(i.variants) if (i := TableInfo.try_of(slot.elem_cls)) is not None else 0
    return own + sum(_slot_variants(c) for c in slot.children)


def _plan_variants(plan: NestedIntoPlan) -> int:
    own = len(info.variants) if (info := TableInfo.try_of(plan.model_cls)) is not None else 0
    inc_v = sum(_slot_variants(inc) for inc in plan.includes)
    return own + inc_v + sum(_plan_variants(c) for _, c in plan.children)


def _count_variants(target: RowTarget) -> int:
    if isinstance(target, NestedIntoTarget):
        return _plan_variants(target.plan)
    if isinstance(target, type) and (info := TableInfo.try_of(target)) is not None:
        return len(info.variants)
    return 0


@lru_cache(maxsize=1024)
def _cached(
    target: RowTarget, columns: tuple[ColumnDesc, ...], width: int, as_dict: bool, _v: int
) -> _Make:
    return _compile(target, columns, width, as_dict=as_dict)


def row_maker(
    target: RowTarget,
    columns: tuple[ColumnDesc, ...],
    *,
    width: int | None = None,
    as_dict: bool = False,
) -> _Make:
    """Return a compiled row constructor for `(target, columns)`."""
    eff_width, known = (len(columns) if width is None else width), _count_variants(target)
    try:
        return _cached(target, columns, eff_width, as_dict, known)
    except TypeError:
        return _compile(target, columns, eff_width, as_dict=as_dict)


def hydrate(
    target: RowTarget, rows: Sequence[_Row], columns: tuple[ColumnDesc, ...]
) -> list[object]:
    """Hydrate decoded tuple rows into `target` objects (with batch Pydantic when applicable)."""
    if not rows:
        return []
    batch = compile_pydantic_list_validator(_root_class(target))
    make = row_maker(target, columns, width=len(rows[0]), as_dict=batch is not None)
    out = [make(r) for r in rows]
    if batch is None:
        return out
    validated = batch.validate_python(out, by_alias=True, by_name=True)
    assert isinstance(validated, list)
    return validated
