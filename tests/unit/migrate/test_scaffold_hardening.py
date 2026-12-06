import pytest

import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate
from pgdorm.migrate._catalog import normalize_sql_expr

pytestmark = pytest.mark.unit


def test_sequence_maxvalue_clamped_for_int2_and_int4() -> None:
    seq = pgm_assimilate.SequenceState(
        schema="public",
        name="t_id_seq",
        start_value=1,
        last_value=5,
        max_value=9223372036854775807,
    )
    assert seq.to_identity_options(5, pg_type="smallint").max_value == 32767
    assert seq.to_identity_options(5, pg_type="int2").max_value == 32767
    assert seq.to_identity_options(5, pg_type="integer").max_value == 2147483647
    assert seq.to_identity_options(5, pg_type="int4").max_value == 2147483647
    assert seq.to_identity_options(5, pg_type="bigint").max_value == 9223372036854775807

    spec = pgm_assimilate.SerialConversionSpec(
        source_table="items",
        target_table="item",
        source_column="id",
        target_column="item_id",
        sequence=seq,
        max_pk=5,
        pg_type="integer",
    )
    ops = pgm_assimilate.apply_serial_conversions(
        (pgm.AddColumnIdentity(table="item", column="item_id"),),
        (spec,),
    )
    add_id = ops[0]
    assert isinstance(add_id, pgm.AddColumnIdentity)
    assert add_id.seq_options is not None
    assert add_id.seq_options.max_value == 2147483647


def test_assimilate_enums_rewrites_constraints_and_avoids_type_collision() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "orders": pgm.TableSnapshot(
                name="orders",
                columns=(
                    pgm.ColumnSnapshot(
                        name="id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="status", pg_type="order_type", nullable=False),
                    pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
                ),
                unique_constraints=(
                    pgm.UniqueSnapshot(name="uq_orders_status_code", columns=("status", "code")),
                ),
                indexes=(
                    pgm.IndexSnapshot(
                        name="idx_orders_status",
                        columns=("status",),
                        where_sql="status IS NOT NULL",
                    ),
                ),
                checks=(pgm.CheckSnapshot(name="ck_orders_status", expr_sql="status IS NOT NULL"),),
            )
        },
    )
    res = pgm.scaffold_models(snap, enum_types={"order_type": ("open", "closed")})
    assert "class Order2Type(pg.TypeTable" in res.code
    assert "order_2_type_id: pg.Col[Order2Type]" in res.code
    assert "pg.Unique(cls.order_2_type_id, cls.code)" in res.code
    assert "pg.Index(cls.order_2_type_id, where=cls.order_2_type_id.is_not_null())" in res.code
    assert "pg.Check(cls.order_2_type_id.is_not_null())" in res.code
    assert "cls.status" not in res.code


def test_tsvector_emits_pg_tsvector_with_gin_index_and_clean_audit() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "article": pgm.TableSnapshot(
                name="article",
                columns=(
                    pgm.ColumnSnapshot(
                        name="article_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="search_vec", pg_type="tsvector", nullable=False),
                ),
                indexes=(
                    pgm.IndexSnapshot(
                        name="idx_article_search", columns=("search_vec",), using="gin"
                    ),
                ),
            )
        },
    )
    res = pgm.scaffold_models(snap)
    assert "search_vec: pg.Col[pg.TsVector]" in res.code
    assert "pg.Index(cls.search_vec, using=pg.enums.IndexMethod.GIN)" in res.code
    report = pgm.analyze_onboarding(snap)
    assert not any(f.code == "CUSTOM_OR_EXTENSION_TYPE" for f in report.findings)


def test_typed_empty_array_default_preserves_explicit_cast() -> None:
    assert normalize_sql_expr("ARRAY[]::TEXT[]") == "ARRAY[]::TEXT[]"
    assert normalize_sql_expr("ARRAY[]::integer[]") == "ARRAY[]::integer[]"
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "tag_holder": pgm.TableSnapshot(
                name="tag_holder",
                columns=(
                    pgm.ColumnSnapshot(
                        name="tag_holder_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(
                        name="labels", pg_type="text[]", default_sql="ARRAY[]::TEXT[]"
                    ),
                ),
            )
        },
    )
    res = pgm.scaffold_models(snap)
    assert "pgm.legacy_default('ARRAY[]::TEXT[]')" in res.code


def test_no_server_managed_leak_and_no_duplicate_pgm_import_and_int_default() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "composite_item": pgm.TableSnapshot(
                name="composite_item",
                columns=(
                    pgm.ColumnSnapshot(
                        name="tenant_id",
                        pg_type="bigint",
                        primary_key=True,
                        default_sql="custom_tenant_seq()",
                    ),
                    pgm.ColumnSnapshot(name="seq_no", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(
                        name="retries", pg_type="integer", default_sql="'0'::integer"
                    ),
                    pgm.ColumnSnapshot(name="tag", pg_type="text", default_sql="custom_tag_fn()"),
                ),
            )
        },
    )
    adoption = pgm.AdoptionMap(
        tables={
            "composite_item": pgm.TableMapping(
                target="composite_item", pk_strategy=pgm.enums.PkStrategy.KEEP
            )
        }
    )
    res = pgm.scaffold_models(snap, adoption=adoption, emit_app=True)
    assert "__server_managed__" not in res.code
    assert "server_managed=True" in res.code
    assert "default=0" in res.code
    assert "default='0'" not in res.code
    assert res.code.count("import pgdorm.migrate as pgm") == 1


def test_id_plus_table_id_pk_collision_disambiguated() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "accounts": pgm.TableSnapshot(
                name="accounts",
                columns=(
                    pgm.ColumnSnapshot(
                        name="id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="account_id", pg_type="text", nullable=False),
                ),
            )
        },
    )
    adoption = pgm.suggest_adoption_map(snap)
    cols = adoption.tables["accounts"].columns
    assert cols["id"] == "account_id"
    assert cols["account_id"] == "legacy_account_id"


def test_unbounded_varchar_to_text_is_safe_widening() -> None:
    op = pgm.AlterColumnType(
        table="item",
        column="title",
        old_type="character varying",
        new_type="text",
    )
    assert op.hazards(is_new_table=False) == ()
    op_alias = pgm.AlterColumnType(
        table="item",
        column="title",
        old_type="varchar",
        new_type="text",
    )
    assert op_alias.hazards(is_new_table=False) == ()


@pytest.mark.parametrize(
    ("plural", "expected"),
    [
        ("apis", "api"),
        ("menus", "menu"),
        ("uris", "uri"),
        ("urls", "url"),
        ("user_apis", "user_api"),
        ("nav_menus", "nav_menu"),
    ],
)
def test_singularize_ident_short_and_special_plurals(plural: str, expected: str) -> None:
    assert pgm_assimilate.singularize_ident(plural) == expected


def test_fk_prefix_deduplication_and_63_byte_clamping() -> None:
    long_role = "extremely_long_secondary_organizational_hierarchy_assignment"
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "vector_settings": pgm.TableSnapshot(
                name="vector_settings",
                columns=(
                    pgm.ColumnSnapshot(
                        name="id", pg_type="bigint", primary_key=True, identity=True
                    ),
                ),
            ),
            "workspace": pgm.TableSnapshot(
                name="workspace",
                columns=(
                    pgm.ColumnSnapshot(
                        name="workspace_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="vector_settings_id", pg_type="bigint", nullable=False),
                    pgm.ColumnSnapshot(
                        name="primary_vector_settings_id", pg_type="bigint", nullable=False
                    ),
                    pgm.ColumnSnapshot(name=f"{long_role}_id", pg_type="bigint", nullable=False),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_ws_vs",
                        columns=("vector_settings_id",),
                        ref_table="vector_settings",
                        ref_columns=("id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_ws_primary_vs",
                        columns=("primary_vector_settings_id",),
                        ref_table="vector_settings",
                        ref_columns=("id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_ws_long_vs",
                        columns=(f"{long_role}_id",),
                        ref_table="vector_settings",
                        ref_columns=("id",),
                    ),
                ),
            ),
        },
    )
    adoption = pgm.suggest_adoption_map(snap)
    ws_cols = adoption.tables["workspace"].columns
    assert ws_cols["vector_settings_id"] == "vector_setting_id"
    assert ws_cols["primary_vector_settings_id"] == "primary_vector_setting_id"
    clamped = ws_cols[f"{long_role}_id"]
    assert clamped.endswith("_vector_setting_id")
    assert len(clamped.encode()) <= 63


def test_type_table_candidate_heuristics_tightened() -> None:
    def _lookup_table(name: str, pk_type: str = "integer") -> pgm.TableSnapshot:
        return pgm.TableSnapshot(
            name=name,
            columns=(
                pgm.ColumnSnapshot(name="id", pg_type=pk_type, primary_key=True),
                pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
            ),
            unique_constraints=(pgm.UniqueSnapshot(name=f"uq_{name}_code", columns=("code",)),),
        )

    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "uuid_status_type": _lookup_table("uuid_status_type", pk_type="uuid"),
            "api_credentials": _lookup_table("api_credentials"),
            "oauth_tokens": _lookup_table("oauth_tokens"),
            "app_secrets": _lookup_table("app_secrets"),
            "audit_logs": _lookup_table("audit_logs"),
            "system_events": _lookup_table("system_events"),
            "large_status_type": _lookup_table("large_status_type"),
            "small_status_type": _lookup_table("small_status_type"),
            "consumer": pgm.TableSnapshot(
                name="consumer",
                columns=(
                    pgm.ColumnSnapshot(name="consumer_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="cred_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="tok_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="sec_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="log_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="ev_id", pg_type="integer"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_c1",
                        columns=("cred_id",),
                        ref_table="api_credentials",
                        ref_columns=("id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_c2",
                        columns=("tok_id",),
                        ref_table="oauth_tokens",
                        ref_columns=("id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_c3",
                        columns=("sec_id",),
                        ref_table="app_secrets",
                        ref_columns=("id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_c4",
                        columns=("log_id",),
                        ref_table="audit_logs",
                        ref_columns=("id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_c5",
                        columns=("ev_id",),
                        ref_table="system_events",
                        ref_columns=("id",),
                    ),
                ),
            ),
        },
    )
    extras = pgm.CatalogExtras(
        table_row_estimates={"large_status_type": 51, "small_status_type": 50}
    )
    report = pgm.analyze_onboarding(snap, extras)
    cand_tables = {c.table for c in report.type_table_candidates}
    assert cand_tables == {"small_status_type"}
