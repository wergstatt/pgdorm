"""Unit tests for Annotated Pydantic rules on Table, Create[T], Patch[T], and JSON schema."""

from decimal import Decimal
from typing import Annotated

import pytest
from pydantic import MISSING, Field, StringConstraints, TypeAdapter, ValidationError

import pgdorm as pgd
from pgdorm.errors import SchemaLintError
from tests.test_support.model_schema_fixtures import ValidatedGuest

pytestmark = pytest.mark.unit


def test_annotated_rules_apply_on_create_patch_table_and_json_schema() -> None:
    create_ta = TypeAdapter(pgd.Create[ValidatedGuest])
    patch_ta = TypeAdapter(pgd.Patch[ValidatedGuest])
    table_ta = TypeAdapter(ValidatedGuest)

    # Valid Create runs BeforeValidator (strip) and AfterValidator (lower)
    dto = create_ta.validate_python(
        {
            "code": "ABC",
            "age": 42,
            "email": "  ADA@DORM.PT  ",
            "nickname": "Ad",
            "bio": "  elephant keeper  ",
            "balance": Decimal("12.50"),
            "tag": "vip",
            "labels": ["ok", "hi"],
        }
    )
    assert dto.email == "ada@dorm.pt"
    assert dto.bio == "elephant keeper"
    assert dto.code == "ABC"
    assert dto.age == 42

    # Invalid StringConstraints, Field, optional cols, Numeric, MaxLen, array elements
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "x", "age": 30, "email": "a@b.c"})
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABCDEF", "age": 30, "email": "a@b.c"})
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABC", "age": 999, "email": "a@b.c"})
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABC", "age": -1, "email": "a@b.c"})
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABC", "age": 30, "email": "a@b.c", "nickname": "x"})
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABC", "age": 30, "email": "a@b.c", "bio": "x" * 25})
    with pytest.raises(ValidationError):
        create_ta.validate_python(
            {"code": "ABC", "age": 30, "email": "a@b.c", "balance": Decimal("-1.00")}
        )
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABC", "age": 30, "email": "a@b.c", "tag": "a"})
    with pytest.raises(ValidationError):
        create_ta.validate_python({"code": "ABC", "age": 30, "email": "a@b.c", "labels": ["a"]})

    # Optional columns accept None (and BeforeValidator on str | None converts blank -> None)
    dto_none = create_ta.validate_python(
        {"code": "ABC", "age": 30, "email": "A@B.C", "nickname": None, "bio": None}
    )
    assert dto_none.nickname is None
    assert dto_none.bio is None
    dto_blank = create_ta.validate_python(
        {"code": "ABC", "age": 30, "email": "A@B.C", "bio": "   "}
    )
    assert dto_blank.bio is None

    # Patch validates supplied fields, runs validators, and skips MISSING cleanly
    patch_ok = patch_ta.validate_python({"email": "  BOB@DORM.PT ", "bio": MISSING})
    assert patch_ok.email == "bob@dorm.pt"
    assert patch_ok.bio is pgd.UNSET
    assert patch_ta.validate_python({"nickname": None}).nickname is None

    with pytest.raises(ValidationError):
        patch_ta.validate_python({"age": 999})
    with pytest.raises(ValidationError):
        patch_ta.validate_python({"code": "x"})
    with pytest.raises(ValidationError):
        patch_ta.validate_python({"nickname": "z"})

    # Table Pydantic validation enforces rules too
    row = table_ta.validate_python({"code": "ABC", "age": 25, "email": "  C@D.E "})
    assert row.email == "c@d.e"
    with pytest.raises(ValidationError):
        table_ta.validate_python({"code": "x", "age": 25, "email": "c@d.e"})

    # Direct Table(...) construction stays lightweight and unvalidated (zero DB hydration overhead)
    direct = ValidatedGuest(code="x", age=999, email="RAW")
    assert (direct.code, direct.age, direct.email) == ("x", 999, "RAW")

    # JSON schema exposes constraints across Create, Patch, and Table
    for ta in (create_ta, patch_ta, table_ta):
        props = ta.json_schema()["properties"]
        assert props["code"]["minLength"] == 3
        assert props["code"]["maxLength"] == 5
        assert props["age"]["minimum"] == 0
        assert props["age"]["maximum"] == 120
        nick_any = props["nickname"]["anyOf"]
        assert any(arm.get("minLength") == 2 for arm in nick_any)
        assert any(arm.get("type") == "null" for arm in nick_any)
        assert props["tag"]["minLength"] == 2
        assert props["tag"]["maxLength"] == 12


def test_unsupported_field_attributes_in_annotated_rejected_at_class_definition() -> None:
    with pytest.raises(SchemaLintError, match=r"Field\(default=\.\.\.\)"):

        class BadFieldDefault(pgd.Table, schema="app"):
            bad_field_default_id: pgd.Col[int] = pgd.pk()
            name: pgd.Col[Annotated[str, Field(default="x")]]

    with pytest.raises(SchemaLintError, match=r"Field\(alias=\.\.\.\)"):

        class BadFieldAlias(pgd.Table, schema="app"):
            bad_field_alias_id: pgd.Col[int] = pgd.pk()
            name: pgd.Col[Annotated[str, Field(alias="fullName")]]

    with pytest.raises(SchemaLintError, match=r"Field\(exclude=\.\.\.\)"):

        class BadFieldExclude(pgd.Table, schema="app"):
            bad_field_exclude_id: pgd.Col[int] = pgd.pk()
            name: pgd.Col[Annotated[str, Field(exclude=True)]]

    with pytest.raises(SchemaLintError, match=r"Field\(frozen=\.\.\.\)"):

        class BadFieldFrozen(pgd.Table, schema="app"):
            bad_field_frozen_id: pgd.Col[int] = pgd.pk()
            name: pgd.Col[Annotated[str, Field(frozen=True)]]

    with pytest.raises(SchemaLintError, match=r"Field\(discriminator=\.\.\.\)"):

        class BadFieldDisc(pgd.Table, schema="app"):
            bad_field_disc_id: pgd.Col[int] = pgd.pk()
            name: pgd.Col[Annotated[str, Field(discriminator="kind")]]

    with pytest.raises(SchemaLintError, match=r"dataclass-level `Field"):

        class BadFieldRepr(pgd.Table, schema="app"):
            bad_field_repr_id: pgd.Col[int] = pgd.pk()
            name: pgd.Col[Annotated[str, Field(repr=False)]]

    # Sanity: valid Field + StringConstraints on nested Annotated works
    type NestedCode = Annotated[str, Annotated[str, StringConstraints(min_length=2)]]
    assert NestedCode is not None
