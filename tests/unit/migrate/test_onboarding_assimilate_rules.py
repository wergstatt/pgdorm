import pgdorm.migrate as pgm


def _col(
    name: str, pg_type: str = "text", *, pk: bool = False, nullable: bool = False
) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(name=name, pg_type=pg_type, nullable=nullable, primary_key=pk)


def test_interval_precision_and_fields_scaffold_to_timedelta() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "schedule": pgm.TableSnapshot(
                schema="public",
                name="schedule",
                columns=(
                    _col("schedule_id", "bigint", pk=True),
                    _col("ttl", "interval(0)"),
                    _col("window", "interval(6)"),
                    _col("step", "interval second(3)"),
                    _col("spans", "interval(0)[]"),
                ),
            )
        },
    )
    res = pgm.scaffold_models(snap, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    assert "import datetime as _dt" in res.code
    assert "ttl: pg.Col[_dt.timedelta]" in res.code
    assert "window_val: pg.Col[_dt.timedelta]" in res.code
    assert "step: pg.Col[_dt.timedelta]" in res.code
    assert "spans: pg.Col[list[_dt.timedelta]]" in res.code
    assert not res.warnings


def test_index_sort_order_diff_and_scaffold() -> None:
    idx_asc = pgm.IndexSnapshot(name="idx_ev_ts", columns=("tenant_id", "created_at"))
    idx_desc = pgm.IndexSnapshot(
        name="idx_ev_ts",
        columns=("tenant_id", "created_at", "event_id"),
        column_orders=("ASC NULLS FIRST", "DESC NULLS LAST", "DESC"),
    )
    tbl_a = pgm.TableSnapshot(
        schema="public",
        name="event",
        columns=(
            _col("event_id", "bigint", pk=True),
            _col("tenant_id", "bigint"),
            _col("created_at", "timestamp with time zone"),
        ),
        indexes=(idx_asc,),
    )
    tbl_b = pgm.TableSnapshot(
        schema="public",
        name="event",
        columns=tbl_a.columns,
        indexes=(idx_desc,),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="public", tables={"event": tbl_a}),
        pgm.SchemaSnapshot(schema="public", tables={"event": tbl_b}),
    )
    assert len(ops) == 2

    res = pgm.scaffold_models(
        pgm.SchemaSnapshot(schema="public", tables={"event": tbl_b}),
    )
    assert "cls.tenant_id.asc(nulls_first=True)" in res.code
    assert "cls.created_at.desc(nulls_last=True)" in res.code
    assert "cls.event_id.desc()" in res.code


def test_mixed_case_and_builtin_table_names_assimilate_cleanly() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "User": pgm.TableSnapshot(
                schema="public",
                name="User",
                columns=(_col("id", "bigint", pk=True), _col("email", "text")),
            ),
            "import_error": pgm.TableSnapshot(
                schema="public",
                name="import_error",
                columns=(_col("import_error_id", "bigint", pk=True), _col("detail", "text")),
            ),
        },
    )
    report = pgm.analyze_onboarding(snap, pgm.CatalogExtras())
    blockers = {f.code: f for f in report.findings if f.severity is pgm.AuditSeverity.BLOCKER}
    assert "TABLE_NAME_NON_SNAKE" in blockers
    assert "TABLE_NAME_BUILTIN_COLLISION" in blockers

    ignored = pgm.scaffold_models(
        snap,
        adoption=pgm.AdoptionMap(ignore_tables=frozenset({"User", "import_error"})),
    )
    assert ignored.table_names == ()

    assimilated = pgm.scaffold_models(snap, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    assert "class UserRecord(pg.Table, schema='public'):" in assimilated.code
    assert "class ImportErrorRecord(pg.Table, schema='public'):" in assimilated.code
    assert assimilated.adoption_map.target_for("User") == "user_record"
    assert assimilated.adoption_map.target_for("import_error") == "import_error_record"


def test_native_pg_enum_assimilates_to_type_table() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "order": pgm.TableSnapshot(
                schema="public",
                name="order",
                columns=(
                    _col("order_id", "bigint", pk=True),
                    _col("status", "order_status"),
                ),
            ),
            "order_archive": pgm.TableSnapshot(
                schema="public",
                name="order_archive",
                columns=(
                    _col("order_archive_id", "bigint", pk=True),
                    _col("backup_status", "order_status", nullable=True),
                ),
            ),
        },
    )
    enums = {"order_status": ("pending", "in-progress", "shipped")}

    assimilated = pgm.scaffold_models(
        snap, enum_types=enums, mode=pgm.enums.ScaffoldMode.ASSIMILATE
    )
    assert (
        "class OrderStatusType("
        "pg.TypeTable, schema='public', codes={'IN_PROGRESS': 'in-progress'}):" in assimilated.code
    )
    assert "order_status_type_id: pg.Col[OrderStatusType]" in assimilated.code
    assert (
        "order_status_type_id: pg.Col[OrderStatusType | None] = "
        "pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.RESTRICT, default=None)"
        in assimilated.code
    )

    # Test AdoptionMap dict coercion & suffix collision when enum target table already exists
    colliding = pgm.SchemaSnapshot(
        schema="public",
        tables={
            **snap.tables,
            "order_status_type": pgm.TableSnapshot(
                schema="public",
                name="order_status_type",
                columns=(_col("order_status_type_id", "integer", pk=True), _col("code", "text")),
            ),
        },
    )
    adoption = pgm.AdoptionMap(
        tables={
            "order_status_type": pgm.TableMapping(target="order_status_type", as_type_table=True)
        },
        enum_types={"order_status": ("pending",)},
    )
    res_col = pgm.scaffold_models(
        colliding, adoption=adoption, mode=pgm.enums.ScaffoldMode.ASSIMILATE
    )
    assert "OrderStatusV2Type" in res_col.code


def test_adoption_helper_edge_cases() -> None:
    # 1) Legacy PK collision with both item_id and legacy_item_id -> legacy_item_id_2.
    # 2) FK column named "_id" -> empty raw_role -> _dedup_fk_role("", ...).
    # 3) FK to 63-byte PK -> _clamp_fk_ident fallback to clamp_pg_ident.
    long_tbl = "long_table_" + "x" * 49
    live = pgm.SchemaSnapshot(
        schema="public",
        tables={
            long_tbl: pgm.TableSnapshot(
                name=long_tbl,
                columns=(
                    pgm.ColumnSnapshot(name=f"{long_tbl}_id", pg_type="bigint", primary_key=True),
                ),
            ),
            "items": pgm.TableSnapshot(
                name="items",
                columns=(
                    pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="item_id", pg_type="text"),
                    pgm.ColumnSnapshot(name="legacy_item_id", pg_type="text"),
                    pgm.ColumnSnapshot(name="_id", pg_type="bigint"),
                    pgm.ColumnSnapshot(name="long_ref", pg_type="bigint"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_empty_role",
                        columns=("_id",),
                        ref_schema="public",
                        ref_table=long_tbl,
                        ref_columns=(f"{long_tbl}_id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_long_ref",
                        columns=("long_ref",),
                        ref_schema="public",
                        ref_table=long_tbl,
                        ref_columns=(f"{long_tbl}_id",),
                    ),
                ),
            ),
        },
    )
    adoption = pgm.suggest_adoption_map(live)
    assert adoption.tables["items"].columns["item_id"] == "legacy_item_id_2"
