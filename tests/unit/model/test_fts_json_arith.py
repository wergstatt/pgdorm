import importlib
import sys
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, RootModel, TypeAdapter, ValidationError

import pgdorm as pg
from pgdorm.enums import IndexMethod
from pgdorm.model import (
    CustomType,
    Int4,
    RegConfig,
    int4,
    jsonb,
    resolve_pg_type,
    text_array,
)
from tests.test_support.dorm import DoorEvent, Dormitory, GuestReview
from tests.test_support.model_fixtures import (
    AliasedJsonbDoc,
    AuditTag,
    ClickPayload,
    MemberProfile,
    ProfilePrefs,
    ViewPayload,
)


def test_mixed_numeric_and_temporal_arithmetic_sql_and_param_types() -> None:
    # Decimal / float / int arithmetic & reverse operators
    q1 = pg.compile(
        pg.select(DoorEvent).columns(
            DoorEvent.tariff_eur + 1,
            1 + DoorEvent.tariff_eur,
            DoorEvent.tariff_eur - 2,
            10 - DoorEvent.tariff_eur,
            DoorEvent.door_event_id * DoorEvent.tariff_eur,
            DoorEvent.tariff_eur * 3,
            3 * DoorEvent.tariff_eur,
            DoorEvent.tariff_eur / 2,
        )
    )
    assert "tariff_eur + $1" in q1.sql
    assert "$2 + tariff_eur" in q1.sql
    assert "door_event_id * tariff_eur" in q1.sql

    q2 = pg.compile(
        pg.select(DoorEvent).columns(
            DoorEvent.weight_kg + 1,
            2 + DoorEvent.weight_kg,
            DoorEvent.door_event_id + 1.5,
            1.5 + DoorEvent.door_event_id,
            DoorEvent.door_event_id * Decimal("2.5"),
            Decimal("2.5") / DoorEvent.door_event_id,
            DoorEvent.weight_kg + 1.5,
            DoorEvent.tariff_eur + 3_000_000_000,
        )
    )
    assert "BIGINT" in q2.param_types
    assert "DOUBLE PRECISION" in q2.param_types
    assert "NUMERIC" in q2.param_types

    # Temporal arithmetic: datetime +/- interval, datetime - datetime, date +/- int, interval * num
    delta = pg.lit(timedelta(minutes=30))
    duration = DoorEvent.scanned_at - DoorEvent.scanned_at
    q3 = pg.compile(
        pg.select(DoorEvent).columns(
            DoorEvent.scanned_at + DoorEvent.door_event_id * delta,
            DoorEvent.scanned_at - delta,
            duration,
            duration * 2,
            2 * duration,
            duration * 1.5,
            duration / 2,
        )
    )
    assert "scanned_at + door_event_id * $1" in q3.sql
    assert ") * $3" in q3.sql

    q3_date = pg.compile(
        pg.select(Dormitory).columns(
            Dormitory.opened_on + 7,
            Dormitory.opened_on - 3,
            Dormitory.opened_on - Dormitory.opened_on,
        )
    )
    assert "opened_on + $1" in q3_date.sql

    # Untyped expr arithmetic and non-numeric fallback (bool rejected as integer parameter)
    with pytest.raises(TypeError, match="boolean"):
        _ = DoorEvent.door_event_id + True
    q_rev = pg.compile(
        pg.select(DoorEvent).columns(
            pg.func("coalesce", DoorEvent.door_event_id, 0) + 1,
            DoorEvent.badge_code + "!",
        )
    )
    assert "coalesce(" in q_rev.sql

    # Mixed numeric comparisons
    q_cmp = pg.compile(
        pg.select(DoorEvent).where(
            (DoorEvent.tariff_eur > 0)
            & (DoorEvent.door_event_id < Decimal("9.5"))
            & (DoorEvent.door_event_id <= 9.5)
            & (DoorEvent.weight_kg >= 1)
            & (DoorEvent.door_event_id == Decimal(10))
            & (DoorEvent.door_event_id != 0)
            & (pg.func("abs", DoorEvent.door_event_id) > 0)
        )
    )
    assert "tariff_eur > $1" in q_cmp.sql
    assert "door_event_id < $2" in q_cmp.sql
    assert "door_event_id <= $3" in q_cmp.sql


def test_json_object_helper() -> None:
    empty_q = pg.compile(pg.select_expr(pg.json_object()))
    assert empty_q.sql == "SELECT json_build_object()"

    small_q = pg.compile(
        pg.select(GuestReview).columns(
            pg.json_object(id=GuestReview.guest_review_id, title=GuestReview.title)
        )
    )
    assert "json_build_object($1, guest_review_id, $2, title)" in small_q.sql

    # >50 fields automatically chunk into (jsonb_build_object(...) || ...)::json
    many_fields = {f"f{i}": i for i in range(55)}
    chunked_q = pg.compile(pg.select_expr(pg.json_object(**many_fields)))
    assert "cast(jsonb_build_object(" in chunked_q.sql
    assert " || jsonb_build_object(" in chunked_q.sql
    assert " AS JSON)" in chunked_q.sql


def test_full_text_search_and_whole_row_helpers() -> None:
    search_vec = pg.to_tsvector(GuestReview.title)
    q_fts = pg.compile(
        pg.select(GuestReview)
        .columns(
            GuestReview.guest_review_id,
            pg.ts_rank(search_vec, pg.websearch_to_tsquery("rust pg", config="english")),
            pg.ts_rank_cd(pg.to_tsvector(GuestReview.title), pg.to_tsquery("rust")),
            pg.plainto_tsquery("hello world", config="simple"),
            pg.phraseto_tsquery("hello world"),
            pg.to_tsvector(GuestReview.title, config="english"),
        )
        .where(
            search_vec.ts_match(pg.websearch_to_tsquery("elephant"))
            & search_vec.ts_match("dorm & room")
        )
    )
    assert "ts_rank(" in q_fts.sql
    assert "ts_rank_cd(" in q_fts.sql
    assert "websearch_to_tsquery(cast($1 AS REGCONFIG), $2)" in q_fts.sql
    assert "plainto_tsquery(cast($4 AS REGCONFIG), $5)" in q_fts.sql
    assert "phraseto_tsquery($6)" in q_fts.sql
    assert "@@ websearch_to_tsquery($8)" in q_fts.sql
    assert "@@ $9" in q_fts.sql
    assert "TSQUERY" in q_fts.param_types

    # Whole-row references on Table and aliased Table + expression argument
    rev = GuestReview.alias("r")
    q_row = pg.compile(
        pg.select(rev).columns(
            pg.table_row(rev),
            pg.row_to_json(rev),
            pg.to_jsonb(rev),
            pg.row_to_json(pg.table_row(GuestReview)),
            pg.to_jsonb(rev.title),
        )
    )
    assert "r" in q_row.sql
    assert "row_to_json(r)" in q_row.sql
    assert "to_jsonb(r)" in q_row.sql
    assert "row_to_json(guest_review)" in q_row.sql
    assert "to_jsonb(r.title)" in q_row.sql


def test_tsvector_type_annotations_compile_in_ddl() -> None:
    assert resolve_pg_type(pg.Col[pg.TsVector], col_origin=pg.Col).pg_type == "tsvector"
    assert resolve_pg_type(pg.Col[pg.TsQuery | None], col_origin=pg.Col).pg_type == "tsquery"
    with pytest.raises(TypeError, match=r"Cannot compare|Comparing Expr"):
        _ = pg.lit(1) == None  # noqa: E711 — tests TypeError guardrail on == None


def test_ltree_expression_operators_compile_cleanly() -> None:
    path = pg.cast(GuestReview.title, "ltree")
    other = pg.cast(pg.lit("Top.Science"), "ltree")
    q = pg.compile(
        pg.select(GuestReview)
        .columns(
            path.ltree_ancestor_of("Top.Science.Astronomy"),
            path.ltree_descendant_of(other),
            path.ltree_match("*.Science.*"),
            path.ltree_concat("Sub.Branch"),
            path.ltree_concat(other),
        )
        .where(path.ltree_ancestor_of("Top"))
    )
    assert "@> $1" in q.sql
    assert "<@ cast(" in q.sql
    assert "~ $3" in q.sql
    assert "|| $4" in q.sql
    assert "|| cast(" in q.sql


def test_typed_jsonb_columns_validation_hydration_and_pydantic_fastapi() -> None:
    assert MemberProfile.prefs.pg_type == "jsonb"
    assert MemberProfile.prefs.nullable is False
    assert MemberProfile.opt_prefs.nullable is True
    assert MemberProfile.audit.pg_type == "jsonb"
    assert MemberProfile.payload.pg_type == "jsonb"
    assert MemberProfile.plain_union.nullable is True

    ddl_mod = importlib.import_module("pgdorm._pgdorm")
    ddls = [
        d.sql for d in ddl_mod.RustCompiledDdl.create_table_from_ir(MemberProfile._to_ir_spec())
    ]
    assert any("prefs JSONB NOT NULL" in s for s in ddls)
    assert any("USING gin (prefs)" in s for s in ddls)
    assert any("USING gin (prefs jsonb_path_ops)" in s for s in ddls)

    row = MemberProfile(
        member_profile_id=1,
        prefs=ProfilePrefs(theme="dark", tags=["vip"]),
        payload=ClickPayload(target="signup"),
        plain_union=ViewPayload(seconds=12),
    )
    assert row.prefs == ProfilePrefs(theme="dark", tags=["vip"])
    assert row.opt_prefs is None
    assert row.audit == AuditTag(source="cli", score=1)
    assert isinstance(row.payload, ClickPayload)
    assert isinstance(row.plain_union, ViewPayload)

    coerced = MemberProfile(
        prefs={"theme": "solarized", "alerts": False},  # ty: ignore[invalid-argument-type]
        payload={"kind": "view", "seconds": 42},  # ty: ignore[invalid-argument-type]
    )
    assert coerced.prefs == ProfilePrefs(theme="solarized", alerts=False)
    assert coerced.payload == ViewPayload(seconds=42)

    with pytest.raises(ValidationError):
        MemberProfile(prefs=None, payload=ClickPayload(target="x"))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValidationError):
        MemberProfile(
            prefs=ProfilePrefs(),
            payload={"kind": "unknown"},  # ty: ignore[invalid-argument-type]
        )

    dec: Any = MemberProfile.prefs.type_decorator
    assert dec is not None
    bound = MemberProfile.prefs._bind_value(row.prefs)
    assert bound == {"theme": "dark", "alerts": True, "tags": ["vip"]}
    assert dec.process_result_value(bound) == row.prefs
    assert dec.process_result_value('{"theme":"dark","alerts":true,"tags":["vip"]}') == row.prefs

    ta = TypeAdapter(MemberProfile)
    dumped = ta.dump_json(row)
    assert b'"dark"' in dumped
    reloaded = ta.validate_json(dumped)
    assert reloaded.prefs == row.prefs
    assert reloaded.audit == row.audit
    assert reloaded.payload == row.payload
    assert "properties" in ta.json_schema()
    assert AliasedJsonbDoc.payload.pg_type == "jsonb"
    assert isinstance(AliasedJsonbDoc(payload=ClickPayload(target="go")).payload, ClickPayload)


def test_typed_jsonb_rejects_untyped_bags_and_missing_pydantic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BadRoot(RootModel[dict[str, str]]):
        pass

    bad_types: tuple[Any, ...] = (
        dict,
        dict[str, Any],
        pg.JsonObject,
        pg.JsonValue,
        list[int],
        list[ProfilePrefs],
        object,
        Any,
        str,
        int,
        type(None),
        BaseModel,
        BadRoot,
        ProfilePrefs | dict[str, str],
        ProfilePrefs | str,
        Annotated[dict[str, str], "meta"],
    )
    for bad_ty in bad_types:
        with pytest.raises(pg.SchemaLintError, match="Untyped JSONB bags"):
            type(
                "BadJsonbBag",
                (pg.Table,),
                {
                    "__annotations__": {"bad_jsonb_bag_id": pg.Col[int], "bag": pg.Col[bad_ty]},
                    "bad_jsonb_bag_id": pg.pk(),
                    "bag": jsonb(),
                },
                schema="ext",
            )

    monkeypatch.setitem(sys.modules, "pydantic", None)
    with pytest.raises(ImportError, match=r"pip install 'pgdorm\[pydantic\]'"):

        class NoPydanticTable(pg.Table, schema="ext"):
            no_pydantic_table_id: pg.Col[int] = pg.pk()
            prefs: pg.Col[ProfilePrefs] = jsonb()


def test_jsonb_query_operators_and_typed_literals() -> None:
    p_key = pg.param("k", str)
    p_obj = pg.param("obj")
    p_keys = pg.param("keys")

    q = pg.compile(
        pg.select(MemberProfile)
        .columns(
            MemberProfile.prefs.json_get("theme"),
            MemberProfile.prefs.json_get(0),
            MemberProfile.prefs.json_get(p_key),
            MemberProfile.prefs.json_get(GuestReview.title),
            MemberProfile.prefs.json_text("theme"),
            MemberProfile.prefs.json_text(1),
            MemberProfile.prefs.json_contains(ProfilePrefs(theme="dark")),
            MemberProfile.prefs.json_contains(AuditTag(source="web")),
            MemberProfile.prefs.json_contains({"theme": "dark"}),
            MemberProfile.prefs.json_contains(p_obj),
            MemberProfile.prefs.json_contains(MemberProfile.opt_prefs),
            MemberProfile.prefs.json_has_key("theme"),
            MemberProfile.prefs.json_has_key(p_key),
            MemberProfile.prefs.json_has_key(GuestReview.title),
            MemberProfile.prefs.json_has_any_key(["theme", "alerts"]),
            MemberProfile.prefs.json_has_any_key(p_keys),
            MemberProfile.prefs.json_has_any_key(text_array(["a", "b"])),
            MemberProfile.prefs.json_has_all_keys(("theme", "tags")),
        )
        .where(MemberProfile.prefs.json_text("theme") == "dark")
    )
    assert "->" in q.sql
    assert "->>" in q.sql
    assert "@>" in q.sql
    assert "?" in q.sql
    assert "?|" in q.sql
    assert "?&" in q.sql

    bad: Any = True
    with pytest.raises(TypeError, match="JSONB key must be str or int"):
        MemberProfile.prefs.json_get(bad)
    with pytest.raises(TypeError, match=r"json_has_key.*expects a str key"):
        MemberProfile.prefs.json_has_key(bad)
    with pytest.raises(TypeError, match="expects a sequence of str keys"):
        MemberProfile.prefs.json_has_any_key("theme")
    with pytest.raises(TypeError, match="keys must all be str"):
        MemberProfile.prefs.json_has_all_keys(["ok", bad])

    assert resolve_pg_type(pg.Col[RegConfig], col_origin=pg.Col).pg_type == "regconfig"
    q_lits = pg.compile(
        pg.select_expr(
            int4(7),
            text_array(("x", "y")),
            pg.lit(12, pg_type=Int4),
            pg.lit("english", pg_type=RegConfig),
            pg.lit("[1,2]", pg_type=CustomType("vector(2)")),
            pg.cast("english", RegConfig),
            pg.cast("[1,2]", CustomType("vector(2)")),
            pg.cast("[1,2]", CustomType("vector(2)"), returns=str),
            MemberProfile.prefs.json_text("theme").cast(CustomType("citext")),
        )
    )
    assert q_lits.param_types[:5] == ("INTEGER", "TEXT[]", "INTEGER", "REGCONFIG", "vector(2)")
    assert "AS REGCONFIG" in q_lits.sql
    assert "AS vector(2)" in q_lits.sql
    assert "AS citext" in q_lits.sql

    with pytest.raises(TypeError, match=r"pg\.int4.*expects an int"):
        int4(True)
    with pytest.raises(TypeError, match=r"pg\.text_array.*expects a sequence of str"):
        text_array("abc")
    with pytest.raises(TypeError, match=r"pg\.text_array.*elements must all be str"):
        text_array(["ok", bad])

    with pytest.raises(ValueError, match="Multiple indexes match"):
        pg.index_name(MemberProfile, MemberProfile.prefs)
    with pytest.raises(ValueError, match="Multiple indexes match"):
        pg.index_name(MemberProfile, MemberProfile.prefs, using=IndexMethod.GIN)
