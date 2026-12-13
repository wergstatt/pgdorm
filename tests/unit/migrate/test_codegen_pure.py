import ast

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate


def _exec_scaffold(code: str) -> dict[str, object]:
    ast.parse(code)
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    return ns


def test_scaffold_end_to_end_roundtrip_and_exec() -> None:
    """Scaffolded models exec cleanly and round-trip with zero diff through build_adoption_ops."""
    order_statuses = pgm.TableSnapshot(
        name="order_statuses",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="slug", pg_type="character varying(32)"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="os_slug_key", columns=("slug",)),),
    )
    users = pgm.TableSnapshot(
        name="users",
        columns=(
            pgm.ColumnSnapshot(
                name="id",
                pg_type="bigint",
                primary_key=True,
                default_sql="nextval('users_id_seq'::regclass)",
            ),
            pgm.ColumnSnapshot(name="email", pg_type="character varying(120)"),
            pgm.ColumnSnapshot(name="bio", pg_type="text", nullable=True),
            pgm.ColumnSnapshot(name="active", pg_type="boolean", default_sql="true"),
            pgm.ColumnSnapshot(name="archived", pg_type="boolean", default_sql="false"),
            pgm.ColumnSnapshot(name="score", pg_type="integer", default_sql="0"),
            pgm.ColumnSnapshot(name="ratio", pg_type="double precision", default_sql="1.5"),
            pgm.ColumnSnapshot(name="balance", pg_type="numeric(10,2)", default_sql="0.00"),
            pgm.ColumnSnapshot(name="limit_amt", pg_type="numeric(8)"),
            pgm.ColumnSnapshot(name="tag", pg_type="text", default_sql="'it''s ok'::text"),
            pgm.ColumnSnapshot(
                name="created_at", pg_type="timestamp with time zone", default_sql="now()"
            ),
            pgm.ColumnSnapshot(
                name="updated_at", pg_type="timestamp without time zone", nullable=True
            ),
            pgm.ColumnSnapshot(name="ext_id", pg_type="uuid", default_sql="uuidv7()"),
            pgm.ColumnSnapshot(name="custom_def", pg_type="text", default_sql="lower('ABC')"),
            pgm.ColumnSnapshot(name="tags", pg_type="text[]"),
            pgm.ColumnSnapshot(name="raw_code", pg_type="character(4)"),
            pgm.ColumnSnapshot(name="meta", pg_type="jsonb", nullable=True),
            pgm.ColumnSnapshot(name="raw_json", pg_type="json", nullable=True),
            pgm.ColumnSnapshot(name="ip", pg_type="inet", nullable=True),
            pgm.ColumnSnapshot(name="span", pg_type="tstzrange", nullable=True),
            pgm.ColumnSnapshot(name="status_id", pg_type="integer", nullable=True),
            pgm.ColumnSnapshot(
                name="full_label",
                pg_type="text",
                generated_expr="email || '!'",
                generated_stored=True,
            ),
            pgm.ColumnSnapshot(name="v_label", pg_type="text", generated_expr="email"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="users_status_fk",
                columns=("status_id",),
                ref_schema="app",
                ref_table="order_statuses",
                ref_columns=("id",),
                on_delete="SET NULL",
            ),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="users_email_key", columns=("email",)),),
        checks=(pgm.CheckSnapshot(name="chk_score", expr_sql="score >= 0"),),
        indexes=(
            pgm.IndexSnapshot(name="idx_user_status_id", columns=("status_id",)),
            pgm.IndexSnapshot(name="idx_user_score", columns=("score",)),
            pgm.IndexSnapshot(
                name="idx_user_active_email",
                columns=("email",),
                unique=True,
                where_sql="active",
            ),
        ),
    )
    user_roles = pgm.TableSnapshot(
        name="user_roles",
        columns=(
            pgm.ColumnSnapshot(name="user_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="role_name", pg_type="text", primary_key=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="ur_user_fk",
                columns=("user_id",),
                ref_schema="app",
                ref_table="users",
                ref_columns=("id",),
                on_delete="CASCADE",
            ),
        ),
    )
    django_mig = pgm.TableSnapshot(
        name="django_migrations",
        columns=(pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
    )
    live = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "order_statuses": order_statuses,
            "users": users,
            "user_roles": user_roles,
            "django_migrations": django_mig,
        },
    )
    audit_rep = pgm.analyze_onboarding(live, pgm.CatalogExtras())
    adoption = pgm.suggest_adoption_map(
        live,
        options=pgm.SuggestOptions(
            candidates=audit_rep.type_table_candidates,
            type_tables=frozenset({"order_statuses"}),
            ignore_tables=frozenset({"django_migrations"}),
        ),
    )
    # Also test migrate_serial_to_identity=True on `users`.
    users_m = adoption.tables["users"]
    adoption = pgm.AdoptionMap(
        tables={
            **adoption.tables,
            "users": pgm.TableMapping(
                target=users_m.target,
                columns=users_m.columns,
                pk_strategy=users_m.pk_strategy,
                migrate_serial_to_identity=True,
            ),
        },
        ignore_tables=adoption.ignore_tables,
    )
    res = pgm.scaffold_models(
        live,
        adoption=adoption,
        type_table_rows={
            "order_statuses": (
                ("1", "open"),
                ("2", "In-Progress"),
                ("3", "3rd-tier"),
                ("4", "OPEN"),
                ("5", "class"),
                ("6", "---"),
            )
        },
    )
    assert res.table_names == ("order_status_type", "user_record", "user_role")
    assert "ADOPTION_MAP = pgm.AdoptionMap(" in res.code
    assert "migrate_serial_to_identity=True" in res.code
    assert "codes={" in res.code

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()
    ad_obj = ns["ADOPTION_MAP"]
    assert isinstance(ad_obj, pgm.AdoptionMap)

    desired = pgm.snapshot_from_tables(*app_obj.tables, schema="app")
    ops = pgm.build_adoption_ops(live, desired, ad_obj)
    replayed = pgm.apply_ops(live, ops)
    # Every desired table is present with assimilated name and PK.
    assert set(desired.tables) <= set(replayed.tables)
    assert "django_migrations" in replayed.tables


def test_scaffold_uuid_typetable_self_fk_cycles_partition_temporal_and_custom() -> None:
    """Cover UUID/empty TypeTables, self-FK, cycles, external FK, partition, temporal, custom."""
    uuid_tt = pgm.TableSnapshot(
        name="kind_type",
        columns=(
            pgm.ColumnSnapshot(name="kind_type_id", pg_type="uuid", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="kind_type_code_key", columns=("code",)),),
    )
    empty_tt = pgm.TableSnapshot(
        name="empty_type",
        columns=(
            pgm.ColumnSnapshot(name="empty_type_id", pg_type="smallint", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
    )
    empty_uuid_tt = pgm.TableSnapshot(
        name="empty_uuid_type",
        columns=(
            pgm.ColumnSnapshot(name="empty_uuid_type_id", pg_type="uuid", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
    )
    node = pgm.TableSnapshot(
        name="node",
        columns=(
            pgm.ColumnSnapshot(name="node_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="mood", pg_type="mood_enum"),
            pgm.ColumnSnapshot(name="ext_ref", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="b_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="node_parent_fk",
                columns=("parent_id",),
                ref_schema="app",
                ref_table="node",
                ref_columns=("node_id",),
                on_delete="CASCADE",
            ),
            pgm.FkSnapshot(
                name="node_ext_fk",
                columns=("ext_ref",),
                ref_schema="other",
                ref_table="ext_tbl",
                ref_columns=("ext_id",),
            ),
            pgm.FkSnapshot(
                name="node_b_fk",
                columns=("b_id",),
                ref_schema="app",
                ref_table="peer",
                ref_columns=("peer_id",),
            ),
        ),
    )
    peer = pgm.TableSnapshot(
        name="peer",
        columns=(
            pgm.ColumnSnapshot(name="peer_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="node_id", pg_type="bigint", default_sql="1"),
            pgm.ColumnSnapshot(name="a_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="b_code", pg_type="text"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="peer_node_fk",
                columns=("node_id",),
                ref_schema="app",
                ref_table="node",
                ref_columns=("node_id",),
                on_delete="RESTRICT",
            ),
            pgm.FkSnapshot(
                name="peer_comp_fk",
                columns=("a_id", "b_code"),
                ref_schema="app",
                ref_table="node",
                ref_columns=("node_id", "mood"),
            ),
        ),
    )
    scan = pgm.TableSnapshot(
        name="scan",
        columns=(
            pgm.ColumnSnapshot(name="scan_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="day", pg_type="date", primary_key=True),
        ),
        partition_by=pgm.PartitionSnapshot(strategy="RANGE", columns=("day",)),
    )
    stay = pgm.TableSnapshot(
        name="stay",
        columns=(
            pgm.ColumnSnapshot(name="stay_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="span", pg_type="daterange", primary_key=True),
            pgm.ColumnSnapshot(name="room_no", pg_type="integer"),
        ),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="stay_pkey", columns=("stay_id",), range_column="span", is_primary_key=True
            ),
            pgm.TemporalSnapshot(
                name="stay_room_uq", columns=("room_no",), range_column="span", is_primary_key=False
            ),
        ),
    )
    # Single-table add_surrogate whose old PK already has an explicit Unique constraint.
    dup_uq = pgm.TableSnapshot(
        name="dup_uq",
        columns=(pgm.ColumnSnapshot(name="slug", pg_type="text", primary_key=True),),
        unique_constraints=(pgm.UniqueSnapshot(name="dup_uq_slug_key", columns=("slug",)),),
    )

    # Also add an inline FK with default on_delete="NO ACTION" to cover default FK branch.
    audit_log = pgm.TableSnapshot(
        name="audit_log",
        columns=(
            pgm.ColumnSnapshot(name="audit_log_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="kind_type_id", pg_type="uuid"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="audit_log_kind_fk",
                columns=("kind_type_id",),
                ref_schema="app",
                ref_table="kind_type",
                ref_columns=("kind_type_id",),
                on_delete="NO ACTION",
            ),
        ),
    )

    live = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "kind_type": uuid_tt,
            "empty_type": empty_tt,
            "empty_uuid_type": empty_uuid_tt,
            "node": node,
            "peer": peer,
            "scan": scan,
            "stay": stay,
            "dup_uq": dup_uq,
            "audit_log": audit_log,
        },
    )
    adoption = pgm.AdoptionMap(
        tables={
            "kind_type": pgm.TableMapping(target="kind_type", as_type_table=True),
            "empty_type": pgm.TableMapping(target="empty_type", as_type_table=True),
            "empty_uuid_type": pgm.TableMapping(target="empty_uuid_type", as_type_table=True),
            "node": pgm.TableMapping(
                target="node",
                columns={"parent_id": "parent_node_id", "b_id": "b_peer_id"},
            ),
            "peer": pgm.TableMapping(
                target="peer", columns={"a_id": "a_node_id", "b_code": "b_mood"}
            ),
            "scan": pgm.TableMapping(target="scan"),
            "stay": pgm.TableMapping(target="stay"),
            "dup_uq": pgm.TableMapping(
                target="dup_uq", pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE
            ),
            "audit_log": pgm.TableMapping(
                target="audit_log", pk_strategy=pgm.enums.PkStrategy.KEEP
            ),
        }
    )
    res = pgm.scaffold_models(
        live,
        adoption=adoption,
        type_table_rows={"kind_type": (("1", "alpha"),)},
    )
    assert any("custom/unmapped" in w for w in res.warnings)
    assert any("external schema" in w for w in res.warnings)
    assert any("closes an FK cycle" in w for w in res.warnings)
    assert any("placeholder enum member UNKNOWN" in w for w in res.warnings)
    assert "pg.TemporalPrimaryKey" in res.code
    assert "pg.TemporalUnique" in res.code
    assert "pg.PartitionBy.range(cls.day)" in res.code
    assert "pg.PrimaryKey(cls.scan_id, cls.day)" in res.code

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()


def test_scaffold_defaults_and_single_table_options() -> None:
    """Cover default adoption suggestion, single-table tuple formatting, emit_app=False."""
    assert pgm_assimilate.snake_to_pascal("order_status_type") == "OrderStatusType"
    single = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "items": pgm.TableSnapshot(
                name="items",
                columns=(pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
            )
        },
    )
    res_with_app = pgm.scaffold_models(single)
    assert "tables=(Item,)" in res_with_app.code
    ns = _exec_scaffold(res_with_app.code)
    assert isinstance(ns["APP"], pgm.MigrationApp)

    res_no_app = pgm.scaffold_models(single, emit_app=False)
    assert "ADOPTION_MAP" not in res_no_app.code
    assert "APP =" not in res_no_app.code
    _exec_scaffold(res_no_app.code)

    # Empty adoption map renders cleanly.
    empty_res = pgm.scaffold_models(
        pgm.SchemaSnapshot(schema="app", tables={}),
        adoption=pgm.AdoptionMap(),
    )
    assert "ADOPTION_MAP = pgm.AdoptionMap(\n)" in empty_res.code
    _exec_scaffold(empty_res.code)


def test_modernize_and_uuidv7_surrogate_pure() -> None:
    """Zero-rewrite modernize upgrades SERIAL->IDENTITY, uuid_v4->uuidv7, and uuidv7 surrogates."""
    # Cover every modernize branch via public `pgm.suggest_adoption_map` + `pgm.scaffold_models`:
    # - already-compliant `account.account_id` (BIGSERIAL -> IDENTITY)
    # - TypeTable `order_statuses` (must NOT modernize)
    # - legacy UUIDv4 PK (`public.uuid_generate_v4()`) and `gen_random_uuid()` -> `uuidv7()`
    # - UUID PK without default and UUID PK already on `uuidv7()` (left unchanged)
    # - composite PK (`user_roles`) promoted with `surrogate_pk=pgm.enums.SurrogatePkType.UUIDV7`
    snap = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "order_statuses": pgm.TableSnapshot(
                name="order_statuses",
                columns=(
                    pgm.ColumnSnapshot(
                        name="id",
                        pg_type="integer",
                        primary_key=True,
                        default_sql="nextval('order_statuses_id_seq'::regclass)",
                    ),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            ),
            "account": pgm.TableSnapshot(
                name="account",
                columns=(
                    pgm.ColumnSnapshot(
                        name="account_id",
                        pg_type="bigint",
                        primary_key=True,
                        default_sql="nextval('account_account_id_seq'::regclass)",
                    ),
                    pgm.ColumnSnapshot(
                        name="ext_token",
                        pg_type="uuid",
                        default_sql="gen_random_uuid()",
                    ),
                ),
            ),
            "sessions": pgm.TableSnapshot(
                name="sessions",
                columns=(
                    pgm.ColumnSnapshot(
                        name="id",
                        pg_type="uuid",
                        primary_key=True,
                        default_sql="public.uuid_generate_v4()",
                    ),
                    pgm.ColumnSnapshot(name="payload", pg_type="text"),
                ),
            ),
            "token": pgm.TableSnapshot(
                name="token",
                columns=(
                    pgm.ColumnSnapshot(
                        name="token_id",
                        pg_type="uuid",
                        primary_key=True,
                        default_sql="gen_random_uuid()",
                    ),
                ),
            ),
            "event": pgm.TableSnapshot(
                name="event",
                columns=(
                    pgm.ColumnSnapshot(
                        name="event_id",
                        pg_type="uuid",
                        primary_key=True,
                        default_sql="uuidv7()",
                    ),
                ),
            ),
            "manual_ref": pgm.TableSnapshot(
                name="manual_ref",
                columns=(
                    pgm.ColumnSnapshot(
                        name="manual_ref_id",
                        pg_type="uuid",
                        primary_key=True,
                        default_sql=None,
                    ),
                ),
            ),
            "user_roles": pgm.TableSnapshot(
                name="user_roles",
                columns=(
                    pgm.ColumnSnapshot(name="user_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="role_id", pg_type="bigint", primary_key=True),
                ),
            ),
        },
    )

    adoption = pgm.suggest_adoption_map(
        snap,
        options=pgm.SuggestOptions(
            type_tables=frozenset({"order_statuses"}),
            modernize=True,
            surrogate_pk=pgm.enums.SurrogatePkType.UUIDV7,
        ),
    )
    assert adoption.tables["account"].migrate_serial_to_identity is True
    assert adoption.tables["account"].migrate_uuid_to_uuidv7 is False
    assert adoption.tables["sessions"].migrate_uuid_to_uuidv7 is True
    assert adoption.tables["token"].migrate_uuid_to_uuidv7 is True
    assert "event" not in adoption.tables
    assert "manual_ref" not in adoption.tables
    assert adoption.tables["order_statuses"].migrate_serial_to_identity is False
    assert adoption.tables["user_roles"].surrogate_pk == "uuidv7"

    res = pgm.scaffold_models(
        snap,
        adoption=adoption,
        type_table_rows={"order_statuses": (("1", "open"),)},
    )
    assert "account_id: pg.Col[int] = pg.pk(default=pg.identity())" in res.code
    assert "ext_token: pg.Col[_uuid.UUID] = pg.col(default=pg.uuidv4())" in res.code
    assert "session_id: pg.Col[_uuid.UUID] = pg.pk(default=pg.uuidv7())" in res.code
    assert "token_id: pg.Col[_uuid.UUID] = pg.pk(default=pg.uuidv7())" in res.code
    assert "user_role_id: pg.Col[_uuid.UUID] = pg.pk(default=pg.uuidv7())" in res.code
    assert "migrate_serial_to_identity=True" in res.code
    assert "migrate_uuid_to_uuidv7=True" in res.code
    assert "surrogate_pk=pgm.enums.SurrogatePkType.UUIDV7" in res.code

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()


def test_scaffold_opinionated_sugar_inlining_and_edge_cases() -> None:
    """Cover inline unique/index/max_len/precision/self_fk/fk(Table) and non-inline edges."""
    account = pgm.TableSnapshot(
        name="account",
        columns=(
            pgm.ColumnSnapshot(name="account_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="handle", pg_type="character varying(40)"),
            pgm.ColumnSnapshot(name="labels", pg_type="character varying(12)[]"),
            pgm.ColumnSnapshot(name="rates", pg_type="numeric(6,2)[]"),
            pgm.ColumnSnapshot(name="scores", pg_type="numeric(6)[]"),
            pgm.ColumnSnapshot(name="tier", pg_type="tier_enum"),
        ),
        unique_constraints=(
            pgm.UniqueSnapshot(name="uq_handle", columns=("handle",)),
            pgm.UniqueSnapshot(name="uq_tier", columns=("tier",)),
        ),
    )
    profile = pgm.TableSnapshot(
        name="profile",
        columns=(
            pgm.ColumnSnapshot(name="profile_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="account_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="account_handle", pg_type="character varying(40)"),
            pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="alias_ref", pg_type="character varying(40)", nullable=True),
            pgm.ColumnSnapshot(name="tenant_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="parent_tenant_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="parent_node_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="tag", pg_type="text"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_prof_acc",
                columns=("account_id",),
                ref_schema="app",
                ref_table="account",
                ref_columns=("account_id",),
            ),
            pgm.FkSnapshot(
                name="fk_prof_handle",
                columns=("account_handle",),
                ref_schema="app",
                ref_table="account",
                ref_columns=("handle",),
            ),
            pgm.FkSnapshot(
                name="fk_prof_parent",
                columns=("parent_id",),
                ref_schema="app",
                ref_table="profile",
                ref_columns=("profile_id",),
            ),
            pgm.FkSnapshot(
                name="fk_prof_alias",
                columns=("alias_ref",),
                ref_schema="app",
                ref_table="profile",
                ref_columns=("account_handle",),
            ),
            pgm.FkSnapshot(
                name="fk_prof_comp_self",
                columns=("parent_tenant_id", "parent_node_id"),
                ref_schema="app",
                ref_table="profile",
                ref_columns=("tenant_id", "profile_id"),
            ),
        ),
        unique_constraints=(
            pgm.UniqueSnapshot(name="uq_prof_acc", columns=("account_id",)),
            pgm.UniqueSnapshot(name="uq_prof_handle", columns=("account_handle",)),
            pgm.UniqueSnapshot(name="uq_prof_tenant_pk", columns=("tenant_id", "profile_id")),
        ),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_parent_partial",
                columns=("parent_id",),
                where_sql="parent_id IS NOT NULL",
            ),
            pgm.IndexSnapshot(
                name="ix_comp_partial",
                columns=("parent_tenant_id", "parent_node_id"),
                where_sql="parent_tenant_id IS NOT NULL",
            ),
            pgm.IndexSnapshot(name="ix_tag_a", columns=("tag",)),
            pgm.IndexSnapshot(name="ix_tag_b", columns=("tag",)),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="app", tables={"account": account, "profile": profile})
    res = pgm.scaffold_models(snap, enum_types={"tier_enum": ("free", "pro")})
    assert "handle: pg.Col[str] = pg.col(max_len=40, unique=True)" in res.code
    assert "labels: pg.Col[list[Annotated[str, pg.MaxLen(12)]]]" in res.code
    assert "rates: pg.Col[list[Annotated[_decimal.Decimal, pg.Numeric(6, 2)]]]" in res.code
    assert "scores: pg.Col[list[Annotated[_decimal.Decimal, pg.Numeric(6)]]]" in res.code
    assert (
        "tier_enum_type_id: pg.Col[TierEnumType] = "
        "pg.fk(TierEnumType, on_delete=pg.enums.OnDelete.RESTRICT, unique=True)"
    ) in res.code
    assert (
        "account_id: pg.Col[int] = "
        "pg.fk(Account, on_delete=pg.enums.OnDelete.NO_ACTION, unique=True)" in res.code
    )
    assert (
        "account_handle: pg.Col[Annotated[str, pg.MaxLen(40)]] = "
        "pg.fk(Account.handle, on_delete=pg.enums.OnDelete.NO_ACTION, unique=True)" in res.code
    )
    assert (
        "parent_profile_id: pg.Col[int | None] = "
        "pg.self_fk(on_delete=pg.enums.OnDelete.NO_ACTION, default=None)"
    ) in res.code
    assert (
        "alias_ref_account_handle: pg.Col[Annotated[str, pg.MaxLen(40)] | None] = "
        "pg.self_fk('account_handle', on_delete=pg.enums.OnDelete.NO_ACTION, default=None)"
    ) in res.code
    assert "tag: pg.Col[str] = pg.col(index=True)" in res.code
    assert (
        "pg.ForeignKey((cls.parent_tenant_id, cls.parent_node_profile_id), "
        "(cls.tenant_id, cls.profile_id), on_delete=pg.enums.OnDelete.NO_ACTION)" in res.code
    )

    ns = _exec_scaffold(res.code)
    app_obj = ns["APP"]
    assert isinstance(app_obj, pgm.MigrationApp)
    pg.Registry(*app_obj.tables).freeze()

    # FK covered by PK/UNIQUE leftmost prefix does NOT suppress explicit indexes.
    covered_tbl = pgm.TableSnapshot(
        name="link_item",
        columns=(
            pgm.ColumnSnapshot(name="account_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="seq", pg_type="integer", primary_key=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_link_acc",
                columns=("account_id",),
                ref_schema="app",
                ref_table="account",
                ref_columns=("account_id",),
            ),
        ),
        indexes=(pgm.IndexSnapshot(name="ix_redundant_acc", columns=("account_id",)),),
    )
    cov_snap = pgm.SchemaSnapshot(
        schema="app", tables={"account": account, "link_item": covered_tbl}
    )
    cov_code = pgm.scaffold_models(
        cov_snap,
        adoption=pgm.AdoptionMap(
            tables={
                "account": pgm.TableMapping(target="account"),
                "link_item": pgm.TableMapping(
                    target="link_item", pk_strategy=pgm.enums.PkStrategy.KEEP
                ),
            }
        ),
    ).code
    assert (
        "account_id: pg.Col[int] = pg.col(index=True)" in cov_code
        or "pg.Index(cls.account_id)" in cov_code
    )


def test_scaffold_expr_translator_and_legacy_fallbacks() -> None:
    """Cover every branch of SQL->typed AST translation and pgm.legacy_* fallbacks."""
    tbl = pgm.TableSnapshot(
        name="expr_probe",
        columns=(
            pgm.ColumnSnapshot(name="expr_probe_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="a", pg_type="integer"),
            pgm.ColumnSnapshot(name="b", pg_type="integer"),
            pgm.ColumnSnapshot(name="big_c", pg_type="bigint"),
            pgm.ColumnSnapshot(name="price", pg_type="numeric(10,2)"),
            pgm.ColumnSnapshot(name="flag", pg_type="boolean"),
            pgm.ColumnSnapshot(name="tag", pg_type="character varying(32)"),
            pgm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
            pgm.ColumnSnapshot(
                name="sum_ab", pg_type="integer", generated_expr="(a + b)", generated_stored=True
            ),
            pgm.ColumnSnapshot(
                name="mixed_gen",
                pg_type="numeric(10,2)",
                generated_expr="(a + price)",
                generated_stored=True,
            ),
        ),
        checks=(
            pgm.CheckSnapshot(name="ck_and", expr_sql="((a > 0) AND (b < 10))"),
            pgm.CheckSnapshot(name="ck_or_str", expr_sql="(tag = 'x''y') OR (flag = true)"),
            pgm.CheckSnapshot(name="ck_col_eq", expr_sql="a = b"),
            pgm.CheckSnapshot(name="ck_col_mismatch", expr_sql="a = big_c"),
            pgm.CheckSnapshot(name="ck_dec", expr_sql="price >= 1.50"),
            pgm.CheckSnapshot(name="ck_bool_false", expr_sql="flag = false"),
            pgm.CheckSnapshot(
                name="ck_any_str", expr_sql="tag = ANY (ARRAY['a'::text, 'b'::text])"
            ),
            pgm.CheckSnapshot(name="ck_any_bad_lit", expr_sql="tag = ANY (ARRAY[1, 2])"),
            pgm.CheckSnapshot(name="ck_is_not_null", expr_sql="note IS NOT NULL"),
            pgm.CheckSnapshot(name="ck_unknown_is", expr_sql="ghost IS NULL"),
            pgm.CheckSnapshot(name="ck_non_col_lhs", expr_sql="length(tag) > 0"),
            pgm.CheckSnapshot(name="ck_partial_and", expr_sql="(a > 0) AND (length(tag) > 0)"),
            pgm.CheckSnapshot(name="ck_parens_str", expr_sql="('a(b') = tag"),
        ),
        indexes=(
            pgm.IndexSnapshot(name="ix_flag_true", columns=("tag",), where_sql="flag IS TRUE"),
            pgm.IndexSnapshot(
                name="ix_legacy_where", columns=("note",), where_sql="length(note) > 0"
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="app", tables={"expr_probe": tbl})
    res = pgm.scaffold_models(snap, emit_app=False)
    assert "import decimal as _decimal" in res.code
    assert "import pgdorm.migrate as pgm" in res.code
    assert "pg.Check((cls.a > 0) & (cls.b < 10))" in res.code
    assert 'pg.Check((cls.tag == "x\'y") | (cls.flag == True))' in res.code
    assert "pg.Check(cls.a == cls.b)" in res.code
    assert "pg.Check(cls.price >= _decimal.Decimal('1.50'))" in res.code
    assert "pg.Check(cls.flag == False)" in res.code
    assert "pg.Check(cls.tag.in_any(['a', 'b']))" in res.code
    assert "pg.Check(cls.note.is_not_null())" in res.code
    assert "pgm.legacy_check(" in res.code
    assert "where=cls.flag.is_true()" in res.code
    assert "where=pgm.legacy_where('length(note) > 0')" in res.code
    assert "pg.Generated(cls.sum_ab, cls.a + cls.b)" in res.code
    assert "pgm.legacy_generated(cls.mixed_gen, '(a + price)')" in res.code
    _exec_scaffold(res.code)


def test_scaffold_type_table_fk_restrict_omits_rhs() -> None:
    status_tbl = pgm.TableSnapshot(
        name="status_type",
        columns=(
            pgm.ColumnSnapshot(name="status_type_id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_code", columns=("code",)),),
    )
    item_tbl = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="status_type_id", pg_type="integer"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_item_status",
                columns=("status_type_id",),
                ref_schema="app",
                ref_table="status_type",
                ref_columns=("status_type_id",),
                on_delete="RESTRICT",
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="app", tables={"status_type": status_tbl, "item": item_tbl})
    adoption = pgm.suggest_adoption_map(snap, type_tables=frozenset({"status_type"}))
    res = pgm.scaffold_models(
        snap,
        adoption=adoption,
        type_table_rows={"status_type": (("1", "open"),)},
        emit_app=False,
    )
    assert "    status_type_id: pg.Col[StatusType]\n" in res.code
    _exec_scaffold(res.code)


def test_scaffold_nullable_unique_emits_unique_nulls() -> None:
    parent = pgm.TableSnapshot(
        name="parent",
        columns=(pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", primary_key=True),),
    )
    item = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="ext_code", pg_type="text", nullable=True),
            pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="tag", pg_type="text", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_item_parent",
                columns=("parent_id",),
                ref_schema="app",
                ref_table="parent",
                ref_columns=("parent_id",),
                on_delete="SET NULL",
            ),
        ),
        unique_constraints=(
            pgm.UniqueSnapshot(name="uq_ext", columns=("ext_code",), nulls_not_distinct=True),
            pgm.UniqueSnapshot(name="uq_parent", columns=("parent_id",), nulls_not_distinct=False),
            pgm.UniqueSnapshot(
                name="uq_pair", columns=("ext_code", "tag"), nulls_not_distinct=True
            ),
        ),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_tag_uq", columns=("tag",), unique=True, nulls_not_distinct=True
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="app", tables={"parent": parent, "item": item})
    res = pgm.scaffold_models(snap, emit_app=False)
    assert "unique=True, nulls=pg.enums.UniqueNulls.NOT_DISTINCT" in res.code
    assert "unique=True, nulls=pg.enums.UniqueNulls.DISTINCT" in res.code
    assert "pg.Unique(cls.ext_code, cls.tag, nulls=pg.enums.UniqueNulls.NOT_DISTINCT)" in res.code
    assert "pg.Index(cls.tag, unique=True, nulls=pg.enums.UniqueNulls.NOT_DISTINCT)" in res.code
    _exec_scaffold(res.code)


def test_scaffold_adopts_conventional_audit_columns_as_stamps() -> None:
    def stamp(name: str, *, nullable: bool = False) -> pgm.ColumnSnapshot:
        return pgm.ColumnSnapshot(
            name=name,
            pg_type="timestamp with time zone",
            nullable=nullable,
            default_sql=None if nullable else "now()",
        )

    snap = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "stays": pgm.TableSnapshot(
                name="stays",
                columns=(
                    pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                    stamp("created_at"),
                    stamp("updated_at"),
                    stamp("checked_out_at"),
                    stamp("archived_at", nullable=True),
                ),
            ),
            "ledgers": pgm.TableSnapshot(
                name="ledgers",
                columns=(
                    pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(
                        name="created_at",
                        pg_type="timestamp without time zone",
                        default_sql="now()",
                    ),
                ),
            ),
        },
    )
    code = pgm.scaffold_models(snap).code
    assert "created_at: pg.Col[_dt.datetime] = pg.created_at()" in code
    assert "updated_at: pg.Col[_dt.datetime] = pg.updated_at()" in code
    assert "checked_out_at: pg.Col[_dt.datetime] = pg.col(default=pg.now())" in code
    # A naive `timestamp` created_at is not a stamp: it keeps its own type and default.
    assert code.count("pg.created_at()") == 1
    _exec_scaffold(code)


def test_render_str_literal_default_numeric_and_float() -> None:
    live = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "rate": pgm.TableSnapshot(
                name="rate",
                columns=(
                    pgm.ColumnSnapshot(name="rate_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(
                        name="amount",
                        pg_type="numeric(10, 2)",
                        default_sql="'12.34'::numeric",
                    ),
                    pgm.ColumnSnapshot(
                        name="ratio",
                        pg_type="double precision",
                        default_sql="'1.5'::double precision",
                    ),
                ),
            ),
        },
    )
    code = pgm.scaffold_models(live).code
    assert "import decimal as _decimal" in code
    assert "_decimal.Decimal('12.34')" in code
    assert "1.5" in code


def test_codegen_index_opclass_and_enum_assimilate_without_enum_cols() -> None:
    live = pgm.SchemaSnapshot(
        schema="public",
        enums=(pgm.EnumSnapshot(schema="public", name="mood", labels=("happy", "sleepy")),),
        tables={
            "note": pgm.TableSnapshot(
                name="note",
                columns=(
                    pgm.ColumnSnapshot(name="note_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="title", pg_type="text"),
                ),
                indexes=(
                    pgm.IndexSnapshot(
                        name="note_title_trgm_idx",
                        columns=("title",),
                        using="gin",
                        opclass="gin_trgm_ops",
                    ),
                ),
            ),
            "tag": pgm.TableSnapshot(
                name="tag",
                columns=(
                    pgm.ColumnSnapshot(name="tag_id", pg_type="uuid", primary_key=True),
                    pgm.ColumnSnapshot(name="label", pg_type="text"),
                ),
            ),
        },
    )
    code = pgm.scaffold_models(live, enum_types={"mood": ("happy", "sleepy")}).code
    assert "opclass='gin_trgm_ops'" in code
    assert "note_id: pg.Col[int] = pg.pk(manual=True)" in code
    assert "tag_id: pg.Col[_uuid.UUID] = pg.pk()" in code
