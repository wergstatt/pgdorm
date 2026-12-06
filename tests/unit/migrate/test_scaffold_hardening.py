import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate
from pgdorm.migrate._catalog import normalize_sql_expr
from pgdorm.model import camel_to_snake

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
    assert "class OrderV2Type(pg.TypeTable" in res.code
    assert "order_v2_type_id: pg.Col[OrderV2Type]" in res.code
    assert "pg.Unique(cls.order_v2_type_id, cls.code)" in res.code
    assert "pg.Index(cls.order_v2_type_id, where=cls.order_v2_type_id.is_not_null())" in res.code
    assert "pg.Check(cls.order_v2_type_id.is_not_null())" in res.code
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


def _exec_scaffold(code: str) -> dict[str, object]:
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    return ns


def test_pep649_qualified_stdlib_imports_prevent_column_shadowing() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "calendar_event": pgm.TableSnapshot(
                name="calendar_event",
                columns=(
                    pgm.ColumnSnapshot(
                        name="calendar_event_id", pg_type="bigint", primary_key=True
                    ),
                    pgm.ColumnSnapshot(name="date", pg_type="date"),
                    pgm.ColumnSnapshot(name="time", pg_type="time without time zone"),
                    pgm.ColumnSnapshot(name="datetime", pg_type="timestamp with time zone"),
                    pgm.ColumnSnapshot(name="timedelta", pg_type="interval"),
                    pgm.ColumnSnapshot(name="uuid", pg_type="uuid"),
                    pgm.ColumnSnapshot(name="decimal", pg_type="numeric(10, 2)"),
                    pgm.ColumnSnapshot(name="span_d", pg_type="daterange"),
                    pgm.ColumnSnapshot(name="span_ts", pg_type="tstzrange"),
                ),
            ),
        },
    )
    res = pgm.scaffold_models(snap)
    assert "import datetime as _dt" in res.code
    assert "import decimal as _decimal" in res.code
    assert "import uuid as _uuid" in res.code
    assert "date: pg.Col[_dt.date]" in res.code
    assert "time_val: pg.Col[_dt.time]" in res.code
    assert "datetime: pg.Col[_dt.datetime]" in res.code
    assert "timedelta: pg.Col[_dt.timedelta]" in res.code
    assert "uuid: pg.Col[_uuid.UUID]" in res.code
    assert "decimal_val: pg.Col[_decimal.Decimal] = pg.col(precision=10, scale=2)" in res.code
    assert "span_d: pg.Col[pg.Range[_dt.date]]" in res.code
    assert "span_ts: pg.Col[pg.Range[_dt.datetime]]" in res.code

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()


def test_type_mappings_temporal_precision_and_bytea_defaults() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "net_probe": pgm.TableSnapshot(
                name="net_probe",
                columns=(
                    pgm.ColumnSnapshot(name="net_probe_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="ports", pg_type="int4range"),
                    pgm.ColumnSnapshot(name="subnet", pg_type="cidr"),
                    pgm.ColumnSnapshot(name="host_ip", pg_type="inet"),
                    pgm.ColumnSnapshot(name="ts_tz", pg_type="timestamp(6) with time zone"),
                    pgm.ColumnSnapshot(name="ts_naive", pg_type="timestamp(6) without time zone"),
                    pgm.ColumnSnapshot(name="wall_time", pg_type="time(6) without time zone"),
                    pgm.ColumnSnapshot(name="tz_time", pg_type="time(6) with time zone"),
                    pgm.ColumnSnapshot(
                        name="empty_bin", pg_type="bytea", default_sql=r"'\x'::bytea"
                    ),
                    pgm.ColumnSnapshot(
                        name="hex_bin", pg_type="bytea", default_sql=r"'\xdeadbeef'::bytea"
                    ),
                    pgm.ColumnSnapshot(name="esc_bin", pg_type="bytea", default_sql="'abc'::bytea"),
                ),
            ),
        },
    )
    res = pgm.scaffold_models(snap)
    assert "ports: pg.Col[pg.Range[pg.Int4]]" in res.code
    assert "subnet: pg.Col[pg.Cidr]" in res.code
    assert "host_ip: pg.Col[pg.Inet]" in res.code
    assert "ts_tz: pg.Col[_dt.datetime]" in res.code
    assert "ts_naive: pg.Col[pg.Timestamp]" in res.code
    assert "wall_time: pg.Col[_dt.time]" in res.code
    assert "pg.CustomType(pg_type='time(6) with time zone')" in res.code
    assert "empty_bin: pg.Col[bytes] = pg.col(default=b'')" in res.code
    assert "hex_bin: pg.Col[bytes] = pg.col(default=b'\\xde\\xad\\xbe\\xef')" in res.code
    assert "esc_bin: pg.Col[bytes] = pg.col(default=b'abc')" in res.code
    assert len(res.warnings) == 1

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()


def test_surrogate_pk_collision_shared_pk_fk_and_bijective_suffix() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "rooms": pgm.TableSnapshot(
                name="rooms",
                columns=(
                    pgm.ColumnSnapshot(name="room_id", pg_type="text", primary_key=True),
                    pgm.ColumnSnapshot(name="topic", pg_type="text"),
                ),
            ),
            "orgs": pgm.TableSnapshot(
                name="orgs",
                columns=(pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
            ),
            "org_stats": pgm.TableSnapshot(
                name="org_stats",
                columns=(
                    pgm.ColumnSnapshot(name="org_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="member_count", pg_type="integer"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_org_stats_org",
                        columns=("org_id",),
                        ref_schema="public",
                        ref_table="orgs",
                        ref_columns=("id",),
                    ),
                ),
            ),
            "feature_flag": pgm.TableSnapshot(
                name="feature_flag",
                columns=(
                    pgm.ColumnSnapshot(name="feature_flag_id", pg_type="bigint", primary_key=True),
                ),
            ),
            "feature_flags": pgm.TableSnapshot(
                name="feature_flags",
                columns=(pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
            ),
            "feature_flag_type": pgm.TableSnapshot(
                name="feature_flag_type",
                columns=(
                    pgm.ColumnSnapshot(
                        name="feature_flag_type_id", pg_type="integer", primary_key=True
                    ),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            ),
            "feature_flag_types": pgm.TableSnapshot(
                name="feature_flag_types",
                columns=(
                    pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            ),
        },
    )
    adoption = pgm.suggest_adoption_map(
        snap, type_tables=frozenset({"feature_flag_type", "feature_flag_types"})
    )
    assert adoption.tables["rooms"].pk_strategy is pgm.enums.PkStrategy.ADD_SURROGATE
    assert adoption.tables["rooms"].columns["room_id"] == "legacy_room_id"
    assert adoption.tables["org_stats"].pk_strategy is pgm.enums.PkStrategy.RENAME
    assert adoption.tables["org_stats"].columns["org_id"] == "org_stat_id"
    assert adoption.tables["feature_flags"].target == "feature_flag_v2"
    assert adoption.tables["feature_flag_types"].target == "feature_flag_v2_type"
    for target in ("feature_flag_v2", "feature_flag_v2_type"):
        assert camel_to_snake(pgm_assimilate.snake_to_pascal(target)) == target

    res = pgm.scaffold_models(
        snap,
        adoption=adoption,
        type_table_rows={
            "feature_flag_type": (("1", "alpha"),),
            "feature_flag_types": (("1", "beta"),),
        },
    )
    assert "room_id: pg.Col[int] = pg.pk(default=pg.identity())" in res.code
    assert "legacy_room_id: pg.Col[str] = pg.col(unique=True)" in res.code


def test_partitioned_composite_pk_rename_and_demoted_unique() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "ci_builds": pgm.TableSnapshot(
                name="ci_builds",
                columns=(
                    pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="partition_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="name", pg_type="text"),
                ),
                partition_by=pgm.PartitionSnapshot(strategy="LIST", columns=("partition_id",)),
            ),
            "events": pgm.TableSnapshot(
                name="events",
                columns=(
                    pgm.ColumnSnapshot(name="slug", pg_type="text", primary_key=True),
                    pgm.ColumnSnapshot(name="day", pg_type="date", primary_key=True),
                ),
                partition_by=pgm.PartitionSnapshot(strategy="RANGE", columns=("day",)),
            ),
        },
    )
    adoption = pgm.suggest_adoption_map(snap)
    assert adoption.tables["ci_builds"].pk_strategy is pgm.enums.PkStrategy.RENAME
    assert adoption.tables["ci_builds"].columns == {"id": "ci_build_id"}
    assert adoption.tables["events"].pk_strategy is pgm.enums.PkStrategy.ADD_SURROGATE

    res = pgm.scaffold_models(snap, adoption=adoption)
    assert "pg.PrimaryKey(cls.ci_build_id, cls.partition_id)" in res.code
    assert "pg.PrimaryKey(cls.event_id, cls.day)" in res.code
    assert "pg.Unique(cls.slug, cls.day)" in res.code

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()


def test_strip_prefixes_and_suggest_options() -> None:
    assert (
        pgm_assimilate.assimilate_table_name(
            "documents_correspondent", strip_prefixes=("documents_",)
        )
        == "correspondent"
    )
    assert (
        pgm_assimilate.assimilate_table_name("documents_tags", strip_prefixes=("documents",))
        == "tag"
    )
    assert (
        pgm_assimilate.assimilate_table_name("documents", strip_prefixes=("documents_",))
        == "document"
    )

    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "documents_correspondent": pgm.TableSnapshot(
                name="documents_correspondent",
                columns=(pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
            ),
        },
    )
    default_adoption = pgm_assimilate.suggest_adoption_with_options(snap)
    assert default_adoption.target_for("documents_correspondent") == "documents_correspondent"

    stripped = pgm_assimilate.suggest_adoption_with_options(
        snap,
        pgm_assimilate.SuggestOptions(strip_prefixes=("documents_",)),
    )
    assert "documents_correspondent" in stripped.tables
    assert stripped.tables["documents_correspondent"].target == "correspondent"
    assert stripped.tables["documents_correspondent"].columns == {"id": "correspondent_id"}


def test_functional_expression_indexes_preserved_and_rewritten() -> None:
    with pytest.raises(ValueError, match="non-empty SQL expression"):
        pgm.legacy_index_expr("   ")

    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "ip_prefixes": pgm.TableSnapshot(
                name="ip_prefixes",
                columns=(
                    pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="address", pg_type="cidr"),
                    pgm.ColumnSnapshot(name="status", pg_type="prefix_status"),
                    pgm.ColumnSnapshot(name="label", pg_type="text"),
                ),
                indexes=(
                    pgm.IndexSnapshot(
                        name="ix_ip_host",
                        columns=("expr_deadbeef",),
                        exprs=("host(address)",),
                    ),
                    pgm.IndexSnapshot(
                        name="ix_ip_status_label",
                        columns=("status", "expr_cafebabe"),
                        exprs=(None, "lower(label)"),
                    ),
                ),
            ),
        },
    )
    adoption = pgm.AdoptionMap(
        tables={
            "ip_prefixes": pgm.TableMapping(
                target="ip_prefix",
                columns={"id": "ip_prefix_id", "address": "net_address"},
            )
        },
        enum_types={"prefix_status": ("active", "reserved")},
    )
    res = pgm.scaffold_models(snap, adoption=adoption, emit_app=False)
    assert "import pgdorm.migrate as pgm" in res.code
    assert "pg.Index(pgm.legacy_index_expr('host(net_address)'))" in res.code
    assert "pg.Index(cls.prefix_status_type_id, pgm.legacy_index_expr('lower(label)'))" in res.code

    ns = _exec_scaffold(res.code)
    ip_prefix_cls = ns["IpPrefix"]
    prefix_status_cls = ns["PrefixStatusType"]
    assert isinstance(ip_prefix_cls, type)
    assert issubclass(ip_prefix_cls, pg.Table)
    assert isinstance(prefix_status_cls, type)
    assert issubclass(prefix_status_cls, pg.TypeTable)
    pg.Registry(prefix_status_cls, ip_prefix_cls).freeze()
    rebuilt = pgm.snapshot_from_tables(prefix_status_cls, ip_prefix_cls, schema="public")
    expr_lists = [idx.exprs for idx in rebuilt.tables["ip_prefix"].indexes if idx.exprs]
    assert ("host(net_address)",) in expr_lists
    assert (None, "lower(label)") in expr_lists
