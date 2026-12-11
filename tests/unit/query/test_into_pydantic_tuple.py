import subprocess
import sys
from dataclasses import dataclass
from typing import Self

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    RootModel,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from pgdorm.query import compile_pydantic_tuple_validator

pytestmark = pytest.mark.unit


def test_import_pgdorm_keeps_pydantic_lazy() -> None:
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pgdorm; "
            "assert 'pydantic' not in sys.modules; "
            "assert 'pydantic_core' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_compile_pydantic_tuple_validator_fast_paths_and_caching() -> None:
    @dataclass(frozen=True, slots=True)
    class _Dc:
        a: int

    assert compile_pydantic_tuple_validator(_Dc, ("a",)) is None
    assert compile_pydantic_tuple_validator(int, ("a",)) is None

    class _Inner(BaseModel):
        model_config = ConfigDict(frozen=True)
        x: int
        y: str

        @field_validator("x")
        @classmethod
        def _positive(cls, v: int) -> int:
            if v <= 0:
                raise ValueError("x must be positive")
            return v

    class _Outer(BaseModel):
        model_config = ConfigDict(frozen=True)
        a: int
        inner: _Inner | None
        tags: list[str]
        note: int | str = "none"

        @model_validator(mode="after")
        def _check_after(self) -> Self:
            if self.a == 999:
                raise ValueError("forbidden sentinel")
            return self

    v_inner = compile_pydantic_tuple_validator(_Inner, ("x", "y"))
    assert v_inner is not None
    assert compile_pydantic_tuple_validator(_Inner, ("x", "y")) is v_inner
    inner_obj = v_inner.validate_python((7, "ok"))
    assert isinstance(inner_obj, _Inner)
    assert inner_obj == _Inner(x=7, y="ok")
    assert inner_obj.model_fields_set == {"x", "y"}

    with pytest.raises(ValidationError, match="x must be positive"):
        v_inner.validate_python((-1, "bad"))

    v_outer = compile_pydantic_tuple_validator(_Outer, ("a", "inner", "tags", "note"))
    assert v_outer is not None
    outer_obj = v_outer.validate_python((1, inner_obj, ["a", "b"], "hi"))
    assert outer_obj == _Outer(a=1, inner=inner_obj, tags=["a", "b"], note="hi")
    assert v_outer.validate_python((2, None, [], 5)) == _Outer(a=2, inner=None, tags=[], note=5)
    with pytest.raises(ValidationError, match="forbidden sentinel"):
        v_outer.validate_python((999, None, [], "x"))


def test_compile_pydantic_tuple_validator_post_init_and_definitions() -> None:
    seen_post_init: list[int] = []

    class _WithPostInit(BaseModel):
        a: int

        def model_post_init(self, context: object, /) -> None:
            _ = context
            seen_post_init.append(self.a)

    v_post = compile_pydantic_tuple_validator(_WithPostInit, ("a",))
    assert v_post is not None
    inst = v_post.validate_python((42,))
    assert seen_post_init == [42]
    assert inst == _WithPostInit(a=42)

    class _TreeNode(BaseModel):
        node_id: int
        children: list[_TreeNode]

    _TreeNode.model_rebuild()
    v_tree = compile_pydantic_tuple_validator(_TreeNode, ("node_id", "children"))
    assert v_tree is not None
    leaf = v_tree.validate_python((2, []))
    assert isinstance(leaf, _TreeNode)
    root = v_tree.validate_python((1, [leaf]))
    assert root == _TreeNode(node_id=1, children=[_TreeNode(node_id=2, children=[])])

    class _PairHolder(BaseModel):
        left: _TreeNode
        right: _TreeNode

    v_pair = compile_pydantic_tuple_validator(_PairHolder, ("left", "right"))
    assert v_pair is not None
    assert v_pair.validate_python((leaf, leaf)) == _PairHolder(left=leaf, right=leaf)


def test_compile_pydantic_tuple_validator_extended_models_and_non_models() -> None:
    class _DuckNonModel:
        model_fields = frozendict({"a": int})

        @classmethod
        def model_validate(cls, data: object) -> object:
            return data

    class _WithBefore(BaseModel):
        a: int

        @model_validator(mode="before")
        @classmethod
        def _before(cls, v: object) -> object:
            return {"a": int(v["a"]) * 10} if isinstance(v, dict) else v

    class _WithWrap(BaseModel):
        a: int

        @model_validator(mode="wrap")
        @classmethod
        def _wrap(cls, v: object, handler: object) -> object:
            assert callable(handler)
            return handler(v)

    class _WithAlias(BaseModel):
        a: int = Field(alias="alpha")

    class _WithExtraAllow(BaseModel):
        model_config = ConfigDict(extra="allow")
        a: int

    class _WithPrivate(BaseModel):
        a: int
        _secret: str = PrivateAttr(default="x")

    class _WithCustomInit(BaseModel):
        a: int

        def __init__(self, **data: object) -> None:
            super().__init__(**data)

    class _Root(RootModel[int]):
        pass

    class _WithFieldInfo(BaseModel):
        a: int
        b: int

        @field_validator("b")
        @classmethod
        def _uses_info(cls, v: int, info: ValidationInfo) -> int:
            return v + int(info.data.get("a", 0))

    class _NestedHasInfo(BaseModel):
        a: int
        child: _WithFieldInfo

    class _Plain(BaseModel):
        a: int
        b: str = "default"

    # Non-BaseModel duck types and RootModel subclasses are not field-keyed row models.
    assert compile_pydantic_tuple_validator(_DuckNonModel, ("a",)) is None
    assert compile_pydantic_tuple_validator(_Root, ("root",)) is None

    # Public TypeAdapter handles every BaseModel feature cleanly without private schema walking.
    v_before = compile_pydantic_tuple_validator(_WithBefore, ("a",))
    assert v_before is not None
    assert v_before.validate_python((3,)) == _WithBefore(a=3)

    v_wrap = compile_pydantic_tuple_validator(_WithWrap, ("a",))
    assert v_wrap is not None
    assert v_wrap.validate_python((4,)) == _WithWrap(a=4)

    v_alias = compile_pydantic_tuple_validator(_WithAlias, ("alpha",))
    assert v_alias is not None
    assert v_alias.validate_python((5,)) == _WithAlias(alpha=5)

    v_extra = compile_pydantic_tuple_validator(_WithExtraAllow, ("a", "extra_col"))
    assert v_extra is not None
    extra_obj = v_extra.validate_python((1, "bonus"))
    assert isinstance(extra_obj, _WithExtraAllow)
    assert extra_obj.model_extra == {"extra_col": "bonus"}

    v_priv = compile_pydantic_tuple_validator(_WithPrivate, ("a",))
    assert v_priv is not None
    priv_obj = v_priv.validate_python((6,))
    assert isinstance(priv_obj, _WithPrivate)
    assert priv_obj._secret == "x"

    v_init = compile_pydantic_tuple_validator(_WithCustomInit, ("a",))
    assert v_init is not None
    assert v_init.validate_python((7,)) == _WithCustomInit(a=7)

    v_info = compile_pydantic_tuple_validator(_WithFieldInfo, ("a", "b"))
    assert v_info is not None
    assert v_info.validate_python((2, 3)) == _WithFieldInfo(a=2, b=3)

    v_subset = compile_pydantic_tuple_validator(_Plain, ("a",))
    assert v_subset is not None
    assert v_subset.validate_python((9,)) == _Plain(a=9, b="default")

    v_nested = compile_pydantic_tuple_validator(_NestedHasInfo, ("a", "child"))
    assert v_nested is not None
    child = _WithFieldInfo(a=2, b=3)
    assert v_nested.validate_python((1, child)) == _NestedHasInfo(a=1, child=child)
