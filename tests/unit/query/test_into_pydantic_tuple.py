from dataclasses import dataclass

import pytest
from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    ValidationError,
    field_validator,
)
from pydantic.alias_generators import to_camel

import pgdorm as pgd
from pgdorm.query._internal import (
    compile_pydantic_dict_validator,
    compile_pydantic_list_validator,
    is_pydantic_row_model,
)
from tests.test_support.dorm import Booking, Charge, Guest

pytestmark = pytest.mark.unit


def test_pydantic_row_model_validators_and_caching() -> None:
    @dataclass(frozen=True, slots=True)
    class _Dc:
        a: int

    class _Root(RootModel[int]):
        pass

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

    assert is_pydantic_row_model(_Dc) is False
    assert is_pydantic_row_model(_Root) is False
    assert is_pydantic_row_model(int) is False
    assert is_pydantic_row_model(123) is False
    assert is_pydantic_row_model(_Inner) is True

    assert compile_pydantic_dict_validator(_Dc) is None
    assert compile_pydantic_list_validator(_Dc) is None
    assert compile_pydantic_list_validator(_Root) is None

    v_dict = compile_pydantic_dict_validator(_Inner)
    v_list = compile_pydantic_list_validator(_Inner)
    assert v_dict is not None
    assert v_list is not None
    assert compile_pydantic_dict_validator(_Inner) is v_dict
    assert compile_pydantic_list_validator(_Inner) is v_list
    assert v_dict.validate_python({"x": 7, "y": "ok"}) == _Inner(x=7, y="ok")
    assert v_list.validate_python([{"x": 1, "y": "a"}, {"x": 2, "y": "b"}]) == [
        _Inner(x=1, y="a"),
        _Inner(x=2, y="b"),
    ]
    with pytest.raises(ValidationError, match="x must be positive"):
        v_list.validate_python([{"x": -1, "y": "bad"}])


def test_into_validation_alias_choices_and_camel_by_name_compilation() -> None:
    class _ValAliasGuest(BaseModel):
        gid: int = Field(validation_alias="guest_id")
        label: str = Field(
            validation_alias=AliasChoices("display_name", AliasPath("nested", "name"), "first_name")
        )

    class _CamelGuest(BaseModel):
        model_config = ConfigDict(alias_generator=to_camel)
        guest_id: int
        first_name: str

    class _CamelCharge(BaseModel):
        model_config = ConfigDict(alias_generator=to_camel)
        charge_id: int
        description: str

    class _CamelBookingWithCharges(BaseModel):
        model_config = ConfigDict(alias_generator=to_camel)
        booking_id: int
        guest: _CamelGuest
        charges: list[_CamelCharge]

    # Single-table flat Select.into() resolves validation_alias, AliasChoices, and alias_generator
    sql_va = pgd.compile(pgd.select(Guest).into(_ValAliasGuest)).sql
    assert "guest_id" in sql_va
    assert "first_name" in sql_va

    sql_camel = pgd.compile(pgd.select(Guest).into(_CamelGuest)).sql
    assert "guest_id" in sql_camel
    assert "first_name" in sql_camel

    # Explicit columns().into() matches first matching AliasChoices candidate ("display_name")
    sql_exp = pgd.compile(
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.first_name.alias("display_name"))
        .into(_ValAliasGuest)
    ).sql
    assert "display_name" in sql_exp

    # Nested join + include with camelCase alias_generator models resolves DB snake_case cols
    nested_q = (
        pgd.select(Booking)
        .join(Guest)
        .include(pgd.include(Charge, alias="charges"))
        .into(_CamelBookingWithCharges)
    )
    nested_sql = pgd.compile(nested_q).sql
    assert "booking_id" in nested_sql
    assert "guest_id" in nested_sql
    assert "charge_id" in nested_sql

    # Returning(Table).into() narrows using validation_alias / AliasChoices
    ret_sql = pgd.compile(
        pgd.insert(Guest)
        .values(Guest(email="a@b.c", first_name="A", last_name="B"))
        .returning(Guest)
        .into(_ValAliasGuest)
    ).sql
    assert "RETURNING" in ret_sql
    assert "guest_id" in ret_sql
    assert "first_name" in ret_sql

    # JsonMode.SERVER maps validation_alias & AliasChoices back to Python output keys
    srv_sql = pgd.compile(pgd.select(Guest).into(_ValAliasGuest)).wrap_server_json(single=False).sql
    assert "'gid'" in srv_sql
    assert "'label'" in srv_sql

    # CTE.into() and FuncSelect.into() match AliasChoices candidates & preserve column_defs types
    c_guest = pgd.cte("c_guest", pgd.select(Guest).columns(Guest.guest_id, Guest.first_name))
    cte_sql = pgd.compile(pgd.select(c_guest).into(_ValAliasGuest)).sql
    assert "SELECT guest_id, first_name\nFROM c_guest" in cte_sql

    class _FuncOrdDto(BaseModel):
        item_id: int = Field(validation_alias=AliasChoices("missing_id", "val"))
        pos: int = Field(validation_alias=AliasChoices("rank_pos", "ord"))

    f_sel = pgd.select_from_func(
        pgd.func("generate_series", pgd.lit(1), pgd.lit(3)),
        alias="gs",
        columns=[("val", int)],
        with_ordinality=True,
    ).into(_FuncOrdDto)
    assert dict(pgd.cte("cf", f_sel)._projected_cols) == {"val": "int8", "ord": "int8"}
    f_sql = pgd.compile(f_sel).sql
    assert (
        "SELECT gs.val, gs.ord\nFROM generate_series($1, $2) WITH ORDINALITY AS gs(val, ord)"
        in (f_sql)
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="non-negative integer"):
        pgd.select(Guest).offset(-1)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"select\(\) expects"):
        pgd.select(object())  # ty: ignore[invalid-argument-type]
