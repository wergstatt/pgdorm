import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate


def test_onboarding_rule_catalog_integrity() -> None:
    codes = [r.code for r in pgm.ONBOARDING_RULES]
    assert len(codes) == len(set(codes))
    assert len(pgm_assimilate.RULE_BY_CODE) == len(pgm.ONBOARDING_RULES)
    for sev in pgm.AuditSeverity:
        assert sev.label == sev.name.lower()


def test_analyze_onboarding_clean_assimilated_schema() -> None:
    clean_tbl = pgm.TableSnapshot(
        name="guest",
        columns=(
            pgm.ColumnSnapshot(
                name="guest_id",
                pg_type="bigint",
                primary_key=True,
                identity=True,
                not_null_constraint="guest_guest_id_not_null",
            ),
            pgm.ColumnSnapshot(name="email", pg_type="text", nullable=False),
            pgm.ColumnSnapshot(name="tags", pg_type="text[]", nullable=False),
            pgm.ColumnSnapshot(name="code", pg_type="character varying(16)", nullable=False),
            pgm.ColumnSnapshot(name="status", pg_type="text", nullable=False),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="guest_email_key", columns=("email",)),),
    )
    part_tbl = pgm.TableSnapshot(
        name="scan_log",
        columns=(
            pgm.ColumnSnapshot(name="scan_log_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="day_key", pg_type="date", primary_key=True),
            pgm.ColumnSnapshot(name="guest_id", pg_type="bigint", nullable=False),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="scan_log_guest_fk",
                columns=("guest_id",),
                ref_schema="app",
                ref_table="guest",
                ref_columns=("guest_id",),
            ),
        ),
        indexes=(pgm.IndexSnapshot(name="idx_scan_log_guest_id", columns=("guest_id",)),),
        partition_by=pgm.PartitionSnapshot(strategy="RANGE", columns=("day_key",)),
    )
    temporal_tbl = pgm.TableSnapshot(
        name="booking",
        columns=(
            pgm.ColumnSnapshot(name="booking_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="span", pg_type="daterange", primary_key=True),
            pgm.ColumnSnapshot(name="guest_id", pg_type="bigint", nullable=False),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="booking_guest_fk",
                columns=("guest_id",),
                ref_schema="app",
                ref_table="guest",
                ref_columns=("guest_id",),
            ),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="booking_guest_key", columns=("guest_id",)),),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="booking_pkey",
                columns=("booking_id",),
                range_column="span",
                is_primary_key=True,
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "guest": clean_tbl,
            "scan_log": part_tbl,
            "booking": temporal_tbl,
            "ignored_tbl": pgm.TableSnapshot(
                name="ignored_tbl",
                columns=(pgm.ColumnSnapshot(name="x", pg_type="text"),),
            ),
        },
    )
    report = pgm.analyze_onboarding(snap, ignore_tables=frozenset({"ignored_tbl"}))
    assert report.migratable is True
    assert report.blockers == ()
    assert report.migration_required == ()
    assert "MIGRATABLE" in report.format_text()
    payload = report.to_dict()
    assert payload["migratable"] is True
    assert payload["ignored_tables"] == ["ignored_tbl"]

    # Truly zero-findings schema exercises empty findings/candidates formatting cleanly.
    zero_tbl = pgm.TableSnapshot(
        name="glass",
        columns=(
            pgm.ColumnSnapshot(name="glass_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="label", pg_type="text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="glass_label_key", columns=("label",)),),
        checks=(pgm.CheckSnapshot(name="chk_ok", expr_sql="length(label) > 0", validated=True),),
    )
    zero_rep = pgm.analyze_onboarding(pgm.SchemaSnapshot(schema="app", tables={"glass": zero_tbl}))
    assert zero_rep.findings == ()
    assert "MIGRATABLE" in zero_rep.format_text()


def test_analyze_onboarding_covers_all_finding_categories_and_blockers() -> None:
    users_tbl = pgm.TableSnapshot(
        name="users",
        columns=(
            pgm.ColumnSnapshot(
                name="id",
                pg_type="bigint",
                primary_key=True,
                default_sql="nextval('users_id_seq'::regclass)",
            ),
            pgm.ColumnSnapshot(name="created_at", pg_type="timestamp without time zone"),
            pgm.ColumnSnapshot(name="role", pg_type="user_role"),
            pgm.ColumnSnapshot(name="meta", pg_type="citext"),
            pgm.ColumnSnapshot(name="addr", pg_type="full_address"),
            pgm.ColumnSnapshot(name="matrix", pg_type="integer[]"),
            pgm.ColumnSnapshot(
                name="status_id",
                pg_type="integer",
                not_null_constraint="users_status_nn",
                not_null_validated=False,
            ),
            pgm.ColumnSnapshot(name="from", pg_type="text", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="users_status_fk",
                columns=("status_id",),
                ref_schema="app",
                ref_table="order_statuses",
                ref_columns=("id",),
                validated=False,
            ),
            pgm.FkSnapshot(
                name="users_self_pk_covered_fk",
                columns=("id",),
                ref_schema="app",
                ref_table="users",
                ref_columns=("id",),
            ),
        ),
        checks=(pgm.CheckSnapshot(name="chk_bad", expr_sql="id > 0", validated=False),),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_users_meta", columns=("meta",)),),
        indexes=(pgm.IndexSnapshot(name="idx_invalid", columns=("meta",), valid=False),),
        unmanaged_indexes=(
            pgm.UnmanagedIndexSnapshot(
                name="idx_users_gin",
                access_method="gin",
                indexdef="CREATE INDEX idx_users_gin ON users USING gin (matrix)",
                reason="non_btree:gin",
            ),
        ),
    )
    lookup_tbl = pgm.TableSnapshot(
        name="order_statuses",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="slug", pg_type="character varying(32)"),
        ),
        indexes=(pgm.IndexSnapshot(name="idx_status_slug_uniq", columns=("slug",), unique=True),),
    )
    lone_type_tbl = pgm.TableSnapshot(
        name="content_type",
        columns=(
            pgm.ColumnSnapshot(name="content_type_id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
            pgm.ColumnSnapshot(name="extra1", pg_type="text"),
            pgm.ColumnSnapshot(name="extra2", pg_type="text"),
            pgm.ColumnSnapshot(name="extra3", pg_type="text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="ct_code_key", columns=("code",)),),
    )
    mixed_tbl = pgm.TableSnapshot(
        name="OrderItems",
        columns=(
            pgm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="b_id", pg_type="bigint", primary_key=True),
        ),
    )
    reserved_tbl = pgm.TableSnapshot(
        name="class",
        columns=(pgm.ColumnSnapshot(name="label", pg_type="text"),),
    )
    no_code_lookup = pgm.TableSnapshot(
        name="tags",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="val", pg_type="text"),
        ),
    )
    alembic_tbl = pgm.TableSnapshot(
        name="alembic_version",
        columns=(pgm.ColumnSnapshot(name="version_num", pg_type="text", primary_key=True),),
    )
    short_tbl = pgm.TableSnapshot(
        name="bus",
        columns=(pgm.ColumnSnapshot(name="bus_id", pg_type="bigint", primary_key=True),),
    )
    status_tbl = pgm.TableSnapshot(
        name="status",
        columns=(pgm.ColumnSnapshot(name="status_id", pg_type="bigint", primary_key=True),),
    )
    access_tbl = pgm.TableSnapshot(
        name="access",
        columns=(pgm.ColumnSnapshot(name="access_id", pg_type="bigint", primary_key=True),),
    )
    snap = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "users": users_tbl,
            "order_statuses": lookup_tbl,
            "content_type": lone_type_tbl,
            "OrderItems": mixed_tbl,
            "class": reserved_tbl,
            "tags": no_code_lookup,
            "alembic_version": alembic_tbl,
            "bus": short_tbl,
            "status": status_tbl,
            "access": access_tbl,
        },
    )
    extras = pgm.CatalogExtras(
        views=(
            pgm_assimilate.ViewInfo(
                name="v_active_users",
                materialized=False,
                depends_on_tables=("users",),
                definition="SELECT id FROM users",
            ),
            pgm_assimilate.ViewInfo(name="mv_empty", materialized=True, definition="SELECT 1"),
        ),
        routines=(
            pgm_assimilate.RoutineInfo(
                name="recompute",
                kind=pgm.enums.RoutineKind.FUNCTION,
                source="SELECT * FROM users;",
                definition="CREATE FUNCTION recompute() ...",
            ),
        ),
        triggers=(
            pgm_assimilate.TriggerInfo(
                name="trg_u",
                table="users",
                function_name="recompute",
                definition="CREATE TRIGGER trg_u ...",
            ),
            pgm_assimilate.TriggerInfo(
                name="trg_ign", table="alembic_version", function_name="recompute"
            ),
        ),
        pg_enums={"user_role": ("admin", "guest")},
        pg_composites=frozenset({"full_address"}),
        inherited_tables=(("users", "base_users"), ("alembic_version", "base")),
        foreign_tables=("fdw_remote", "alembic_version"),
        exclusion_constraints=(
            pgm_assimilate.ExclusionConstraintInfo(
                table="users", name="excl_u", definition="EXCLUDE USING gist (id WITH =)"
            ),
            pgm_assimilate.ExclusionConstraintInfo(
                table="alembic_version", name="excl_ign", definition="EXCLUDE"
            ),
        ),
        rls_policies=(("users", "pol_tenant"), ("alembic_version", "pol_ign")),
        extensions=("btree_gist",),
        fk_metas=(
            pgm_assimilate.FkMetaInfo(table="users", name="users_status_fk", on_update="CASCADE"),
            pgm_assimilate.FkMetaInfo(table="users", name="users_def_fk", deferrable=True),
            pgm_assimilate.FkMetaInfo(table="alembic_version", name="ign_fk", on_update="CASCADE"),
        ),
        serial_owned_columns=frozenset({("users", "id")}),
        multidim_array_columns=frozenset({("users", "matrix")}),
    )

    rep = pgm.analyze_onboarding(snap, extras)
    assert rep.migratable is False
    codes = {f.code for f in rep.findings}
    assert {
        "TABLE_NAME_PLURAL",
        "TABLE_NAME_NON_SNAKE",
        "TABLE_NAME_RESERVED",
        "NON_TYPE_TABLE_ENDS_WITH_TYPE",
        "PK_NAME_MISMATCH",
        "PK_COMPOSITE",
        "PK_MISSING",
        "SERIAL_COLUMN",
        "TYPE_TABLE_CANDIDATE",
        "PG_NATIVE_ENUM",
        "CUSTOM_OR_EXTENSION_TYPE",
        "TIMESTAMP_WITHOUT_TZ",
        "UNINDEXED_FK",
        "UNVALIDATED_CONSTRAINT",
        "INVALID_INDEX",
        "FK_ON_UPDATE_ACTION",
        "DEFERRABLE_CONSTRAINT",
        "FUNCTION_OR_PROC_PRESENT",
        "TRIGGER_PRESENT",
        "VIEW_PRESENT",
        "UNMANAGED_INDEX_PRESENT",
        "RLS_POLICY_PRESENT",
        "EXTENSION_PRESENT",
        "LEGACY_MIGRATION_TABLE",
        "PG_TABLE_INHERITANCE",
        "FOREIGN_TABLE_PRESENT",
        "EXCLUSION_CONSTRAINT",
        "COMPOSITE_COLUMN_TYPE",
        "MULTIDIM_ARRAY_TYPE",
    } <= codes
    assert len(rep.unmanaged) > 0
    assert len(rep.infos) > 0
    assert {c.table for c in rep.type_table_candidates} == {"order_statuses", "content_type"}

    txt = rep.format_text()
    assert "BLOCKED" in txt
    assert "TypeTable Candidates" in txt
    assert "Recommended Assimilation Workflow" in txt

    with_defs = rep.to_dict(include_definitions=True)
    no_defs = rep.to_dict(include_definitions=False)
    unm_with = with_defs["unmanaged_objects"]
    unm_no = no_defs["unmanaged_objects"]
    assert isinstance(unm_with, dict)
    assert isinstance(unm_no, dict)
    views_with = unm_with["views"]
    views_no = unm_no["views"]
    assert isinstance(views_with, list)
    assert isinstance(views_no, list)
    assert isinstance(views_with[0], dict)
    assert isinstance(views_no[0], dict)
    assert views_with[0]["definition"] == "SELECT id FROM users"
    assert views_no[0]["definition"] is None

    # Reserved `_pgdorm` schema triggers RESERVED_SCHEMA_PGDORM blocker.
    pgdorm_rep = pgm.analyze_onboarding(pgm.SchemaSnapshot(schema="_pgdorm", tables={}))
    assert not pgdorm_rep.migratable
    assert any(f.code == "RESERVED_SCHEMA_PGDORM" for f in pgdorm_rep.blockers)


def test_onboarding_report_to_dict_exposes_audited_tables_and_tighter_type_table_filter() -> None:
    def _col(name: str, pg_type: str = "text", *, primary_key: bool = False) -> pgm.ColumnSnapshot:
        return pgm.ColumnSnapshot(name=name, pg_type=pg_type, primary_key=primary_key)

    wide_tbl = pgm.TableSnapshot(
        name="wide_lookup",
        columns=(
            _col("id", "integer", primary_key=True),
            _col("code", "character varying(32)"),
            _col("c3"),
            _col("c4"),
            _col("c5"),
            _col("c6"),
            _col("c7"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_wide_code", columns=("code",)),),
    )
    long_code_tbl = pgm.TableSnapshot(
        name="long_lookup",
        columns=(
            _col("id", "integer", primary_key=True),
            _col("ext_id", "uuid"),
            _col("code", "character varying(255)"),
        ),
        unique_constraints=(
            pgm.UniqueSnapshot(name="uq_long_ext", columns=("ext_id",)),
            pgm.UniqueSnapshot(name="uq_long_code", columns=("code",)),
        ),
    )
    ok_code_tbl = pgm.TableSnapshot(
        name="short_lookup",
        columns=(
            _col("id", "integer", primary_key=True),
            _col("code", "character varying(64)"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_short_code", columns=("code",)),),
    )
    entity_noun_tbl = pgm.TableSnapshot(
        name="documents_workflow",
        columns=(
            _col("id", "integer", primary_key=True),
            _col("code", "text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_wf_code", columns=("code",)),),
    )
    child_tbl = pgm.TableSnapshot(
        name="item",
        columns=(
            _col("item_id", "bigint", primary_key=True),
            _col("wide_id", "integer"),
            _col("long_id", "integer"),
            _col("short_id", "integer"),
            _col("wf_id", "integer"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_wide",
                columns=("wide_id",),
                ref_table="wide_lookup",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="fk_long",
                columns=("long_id",),
                ref_table="long_lookup",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="fk_short",
                columns=("short_id",),
                ref_table="short_lookup",
                ref_columns=("id",),
            ),
            pgm.FkSnapshot(
                name="fk_wf",
                columns=("wf_id",),
                ref_table="documents_workflow",
                ref_columns=("id",),
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "wide_lookup": wide_tbl,
            "long_lookup": long_code_tbl,
            "short_lookup": ok_code_tbl,
            "documents_workflow": entity_noun_tbl,
            "item": child_tbl,
            "alembic_version": pgm.TableSnapshot(
                name="alembic_version",
                columns=(_col("version_num", "character varying(32)", primary_key=True),),
            ),
        },
    )
    rep = pgm.analyze_onboarding(snap)
    assert [c.table for c in rep.type_table_candidates] == ["short_lookup"]

    as_dict = rep.to_dict()
    assert as_dict["table_count"] == 6
    assert as_dict["tables"] == [
        "documents_workflow",
        "item",
        "long_lookup",
        "short_lookup",
        "wide_lookup",
    ]
    assert as_dict["ignored_tables"] == ["alembic_version"]
