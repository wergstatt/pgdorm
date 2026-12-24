"""Unit tests for `Registry.describe()` and `FrozenRegistry.describe()`."""

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import ALL_TABLES, Guest, Payment, Region
from tests.test_support.external_fk_fixtures import AuthUser, ExternalOrder

pytestmark = pytest.mark.unit


def test_registry_describe_markdown_dict_and_secret_filtering() -> None:
    role = pgd.Role("app_reader").grant(pgd.Grant.schema("desk"))
    reg = pgd.Registry(
        *ALL_TABLES,
        AuthUser,
        ExternalOrder,
        roles=(role,),
        extensions=("pg_trgm",),
    )

    desc = reg.describe()
    assert isinstance(desc, pgt.SchemaDescription)
    assert "desk" in desc.schemas
    assert desc.roles == ("app_reader",)
    assert desc.extensions == ("pg_trgm",)

    payload = desc.to_dict()
    assert payload["roles"] == ["app_reader"]
    assert payload["extensions"] == ["pg_trgm"]
    assert isinstance(payload["tables"], list)

    md = desc.to_markdown()
    assert "Schemas:" in md
    assert "Roles: `app_reader`" in md
    assert "Extensions: `pg_trgm`" in md
    assert "## desk.guest (`Guest`)" in md
    assert Guest.__pg_comment__ is not None
    assert Guest.__pg_comment__ in md
    assert "**email**" in md
    assert "generated/virtual, read-only" in md
    assert "fk -> `core.loyalty_tier_type`" in md
    assert "values: `CALF=1`" in md
    assert "## core.loyalty_tier_type (`LoyaltyTierType`) [type-table]" in md
    assert "## auth.auth_user (`AuthUser`) [read-only]" in md
    assert "`core.region.parent_region_id` -> `core.region.region_id` (ON DELETE SET NULL)" in md
    assert "(logical)" in md
    assert "(ON DELETE RESTRICT)" in md

    # secret=True column (`iban` on Payment) is marked by default and omitted with exclude_secret.
    by_name = {t.qualified_name: t for t in desc.tables}
    pay_desc = by_name[f"{Payment.__pg_schema__}.{Payment.__pg_table__}"]
    iban_cols = [c for c in pay_desc.columns if c.name == "iban"]
    assert len(iban_cols) == 1
    assert iban_cols[0].secret is True
    assert "secret" in iban_cols[0].to_markdown_line()

    redacted = reg.describe(exclude_secret=True)
    redacted_pay = {t.qualified_name: t for t in redacted.tables}[
        f"{Payment.__pg_schema__}.{Payment.__pg_table__}"
    ]
    assert all(c.name != "iban" for c in redacted_pay.columns)
    assert all(not c.secret for t in redacted.tables for c in t.columns)

    # FrozenRegistry.describe() matches Registry.describe() identically.
    frozen = pgd.Registry(Region).freeze()
    f_desc = frozen.describe()
    assert f_desc == pgd.Registry(Region).describe()
    f_md = f_desc.to_markdown()
    assert "Roles:" not in f_md
    assert "Extensions:" not in f_md
    assert "## core.region (`Region`)" in f_md
