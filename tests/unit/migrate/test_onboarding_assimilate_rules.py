import pytest

import pgdorm as pg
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
    assert "from datetime import timedelta" in res.code
    assert "ttl: pg.Col[timedelta]" in res.code
    assert "window: pg.Col[timedelta]" in res.code
    assert "step: pg.Col[timedelta]" in res.code
    assert "spans: pg.Col[list[timedelta]]" in res.code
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
        mode=pgm.enums.ScaffoldMode.BIND,
    )
    assert "pg.Index.asc('tenant_id', nulls_first=True)" in res.code
    assert "pg.Index.desc('created_at', nulls_last=True)" in res.code
    assert "pg.Index.desc('event_id')" in res.code


def test_mixed_case_and_builtin_table_names_block_bind_and_assimilate_cleanly() -> None:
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

    with pytest.raises(pg.SchemaLintError, match="mode='bind'"):
        pgm.scaffold_models(snap, mode=pgm.enums.ScaffoldMode.BIND)

    builtin_only = pgm.SchemaSnapshot(
        schema="public", tables={"import_error": snap.tables["import_error"]}
    )
    with pytest.raises(pg.SchemaLintError, match="shadows a Python builtin"):
        pgm.scaffold_models(builtin_only, mode=pgm.enums.ScaffoldMode.BIND)

    ignored = pgm.scaffold_models(
        snap,
        adoption=pgm.AdoptionMap(ignore_tables=frozenset({"User", "import_error"})),
        mode=pgm.enums.ScaffoldMode.BIND,
    )
    assert ignored.table_names == ()

    assimilated = pgm.scaffold_models(snap, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    assert "class User(pg.Table):" in assimilated.code
    assert "class ImportErrorRecord(pg.Table):" in assimilated.code
    assert assimilated.adoption_map.target_for("User") == "user"
    assert assimilated.adoption_map.target_for("import_error") == "import_error_record"


def test_native_pg_enum_assimilates_to_type_table_and_binds_via_custom_type() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "order": pgm.TableSnapshot(
                schema="public",
                name="order",
                columns=(
                    _col("order_id", "bigint", pk=True),
                    _col("status", "order_status"),
                    _col("backup_status", "order_status", nullable=True),
                ),
            ),
        },
    )
    enums = {"order_status": ("pending", "in-progress", "shipped")}

    assimilated = pgm.scaffold_models(
        snap, enum_types=enums, mode=pgm.enums.ScaffoldMode.ASSIMILATE
    )
    assert "class OrderStatusKind(IntEnum):" in assimilated.code
    assert "class OrderStatusType(pg.TypeTable, enum=OrderStatusKind" in assimilated.code
    assert "status: pg.Col[OrderStatusKind] = pg.fk(OrderStatusType)" in assimilated.code
    assert (
        "backup_status: pg.Col[OrderStatusKind | None] = pg.fk(OrderStatusType, default=None)"
        in (assimilated.code)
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
    assert "OrderStatus2Type" in res_col.code

    bound = pgm.scaffold_models(snap, enum_types=enums, mode=pgm.enums.ScaffoldMode.BIND)
    assert "pg.CustomType(pg_type='order_status')" in bound.code
    assert "OrderStatusType" not in bound.code
