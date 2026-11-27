from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.models.grid.schema import (
    Edge,
    Generator,
    PowerLine,
    Substation,
    Transformer,
    Vertex,
)


def test_cti_schema_lint_rules() -> None:
    class BaseAsset(pg.Table):
        base_asset_id: Col[int] = pg.pk(default=pg.identity())
        label: Col[str] = pg.col()

    # Subclassing a concrete Table without `joined=True` or `variant=...` fails loudly
    with pytest.raises(pg.SchemaLintError, match="joined=True"):

        class AmbiguousChild(BaseAsset):
            extra: Col[str] = pg.col()

    # Re-declaring an inherited parent column on a CTI subtype fails loudly
    with pytest.raises(pg.SchemaLintError, match="cannot re-declare inherited column"):

        class ShadowingChild(BaseAsset, joined=True):
            label: Col[str] = pg.col()

    # Passing `variant=...` with `joined=True` requires parent to declare `pg.discriminator()`
    with pytest.raises(pg.SchemaLintError, match="discriminator"):

        class UndiscriminatedVariant(BaseAsset, joined=True, variant="v1"):
            extra: Col[str] = pg.col()

    # Discriminated parent requires `variant=...` on `joined=True` subtypes
    class DiscAsset(pg.Table):
        disc_asset_id: Col[int] = pg.pk(default=pg.identity())
        kind: Col[str] = pg.discriminator()

    with pytest.raises(pg.SchemaLintError, match="variant="):

        class MissingVariant(DiscAsset, joined=True):
            extra: Col[str] = pg.col()


async def test_cti_electrical_grid_open_and_disjoint_subtypes(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Vertex, Substation, Generator, Edge, PowerLine, Transformer)

    # Verify physical DDL normalization: `substation` stores ONLY (vertex_id, bay_count)
    sub_cols = await pg_db.query_raw(t"""
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = {pg_db.schema}
          AND table_name = 'substation'
        ORDER BY ordinal_position
    """)
    assert [r[0] for r in sub_cols] == ["vertex_id", "bay_count"]

    # 1-RTT atomic multi-table CTI inserts (parent + subtype via writable CTE!)
    async with pg_db.trace() as tr_ins:
        sub_north = await pg_db.one(
            pg.insert(Substation)
            .values(Substation(code="SUB-NORTH", nominal_kv=380, bay_count=8))
            .returning(Substation)
            .tag("grid.insert_substation")
        )
        gen_wind = await pg_db.one(
            pg.insert(Generator)
            .values(
                Generator(
                    code="WIND-OFF-1",
                    nominal_kv=110,
                    rated_mw=Decimal("450.00"),
                    fuel_type="wind",
                )
            )
            .returning(Generator)
            .tag("grid.insert_generator")
        )
    assert tr_ins.rtts == 2  # 1 RTT per atomic multi-table insert
    assert isinstance(sub_north, Substation) and isinstance(sub_north, Vertex)
    assert not hasattr(sub_north, "__dict__")
    assert sub_north.code == "SUB-NORTH" and sub_north.bay_count == 8
    assert gen_wind.rated_mw == Decimal("450.00")

    # Open CTI: promote an existing Vertex (`SUB-NORTH`) to ALSO carry a Generator role in 1 RTT!
    async with pg_db.trace() as tr_promote:
        co_located = await pg_db.one(
            pg.insert_subtype(
                Generator,
                vertex_id=sub_north.vertex_id,
                rated_mw=Decimal("50.00"),
                fuel_type="battery",
            )
            .returning(Generator)
            .tag("grid.promote_vertex_to_generator")
        )
    assert tr_promote.rtts == 1
    assert co_located.vertex_id == sub_north.vertex_id
    assert co_located.code == "SUB-NORTH" and co_located.nominal_kv == 380

    # Discriminated CTI: strictly disjoint Edge subtypes (`PowerLine` vs `Transformer`)
    async with pg_db.trace() as tr_edges, pg_db.transaction() as tx, tx.pipeline(commit=True) as p:
        h_line = p.add(
            pg.insert(PowerLine)
            .values(
                PowerLine(
                    from_vertex_id=sub_north.vertex_id,
                    to_vertex_id=gen_wind.vertex_id,
                    name="L-380-N1",
                    length_km=Decimal("42.50"),
                    max_amps=1600,
                )
            )
            .returning(PowerLine)
            .tag("grid.insert_power_line")
        )
        h_xfmr = p.add(
            pg.insert(Transformer)
            .values(
                Transformer(
                    from_vertex_id=sub_north.vertex_id,
                    to_vertex_id=gen_wind.vertex_id,
                    name="T-380-110",
                    rated_mva=Decimal("300.00"),
                    tap_positions=17,
                )
            )
            .returning(Transformer)
            .tag("grid.insert_transformer")
        )
    assert tr_edges.rtts == 1
    line = h_line.one()
    xfmr = h_xfmr.one()
    assert line.kind == "line" and xfmr.kind == "transformer"
    assert [sub_north, gen_wind, line, xfmr] == pg_snapshot(name="grid_assets")

    # DB-enforced strict disjointness on discriminated CTI (ZERO triggers!):
    # 1. Cannot attach a `power_line` row to a `transformer` edge (composite FK rejects mismatch)
    with pytest.raises(pg.ForeignKeyViolationError) as fk_mismatch:
        await pg_db.execute_raw(t"""
            INSERT INTO {PowerLine} ("edge_id", "kind", "length_km", "max_amps")
            VALUES ({xfmr.edge_id}, 'line', 1.00, 100)
        """)
    assert fk_mismatch.value.sqlstate == "23503"

    # 2. Cannot spoof `kind='transformer'` inside `power_line` (CHECK rejects mismatch)
    with pytest.raises(pg.CheckViolationError) as chk_kind:
        await pg_db.execute_raw(t"""
            INSERT INTO {PowerLine} ("edge_id", "kind", "length_km", "max_amps")
            VALUES ({xfmr.edge_id}, 'transformer', 1.00, 100)
        """)
    assert chk_kind.value.sqlstate == "23514"
    assert chk_kind.value.constraint == "chk_power_line_kind"

    # 3. Cannot insert unknown `Edge.kind` variant
    with pytest.raises(pg.CheckViolationError) as chk_edge:
        await pg_db.execute_raw(t"""
            INSERT INTO {Edge} ("kind", "from_vertex_id", "to_vertex_id", "name")
            VALUES ('breaker', {sub_north.vertex_id}, {gen_wind.vertex_id}, 'B-1')
        """)
    assert chk_edge.value.constraint == "chk_edge_kind_variants"

    # Auto-joined CTI SELECT filtering on BOTH inherited parent cols and child cols!
    q_hv_subs = (
        pg.select(Substation)
        .where((Substation.nominal_kv >= 220) & (Substation.bay_count >= 4))
        .order_by(Substation.code.asc())
        .tag("grid.hv_substations")
    )
    hv_subs = await pg_db.all(q_hv_subs)
    assert hv_subs == [sub_north]

    # Graph traversal: PowerLine inherits Edge's two FKs to Vertex -> ambiguous without `on=`!
    with pytest.raises(pg.JoinLintError, match="ambiguous join"):
        pg.select(PowerLine).join(Vertex)

    q_line_origin = (
        pg.select(PowerLine)
        .join(Vertex, on=PowerLine.from_vertex_id)
        .columns(PowerLine.name, PowerLine.length_km, Vertex.code, Vertex.nominal_kv)
        .where(PowerLine.edge_id == line.edge_id)
        .tag("grid.line_with_origin_vertex")
    )
    assert await pg_db.all(q_line_origin) == [("L-380-N1", Decimal("42.50"), "SUB-NORTH", 380)]

    # Updating subtype column works; attempting to update parent column via subtype fails clearly
    await pg_db.execute(
        pg.update(Substation).set(bay_count=10).where(Substation.vertex_id == sub_north.vertex_id)
    )
    assert (await pg_db.one(q_hv_subs)).bay_count == 10
    with pytest.raises(ValueError, match="owned by parent table"):
        pg_db._compile(
            pg.update(Substation)
            .set(nominal_kv=400)
            .where(Substation.vertex_id == sub_north.vertex_id)
        )

    # RESTRICT (23001) blocks deleting a connected Vertex; deleting Edge -> Vertex cascades!
    with pytest.raises(pg.RestrictViolationError) as rest_exc:
        await pg_db.execute(pg.delete(Vertex).where(Vertex.vertex_id == sub_north.vertex_id))
    assert rest_exc.value.sqlstate == "23001"

    await pg_db.execute(pg.delete(Edge).where(Edge.edge_id.in_any([line.edge_id, xfmr.edge_id])))
    assert await pg_db.all(pg.select(PowerLine)) == []
    assert await pg_db.all(pg.select(Transformer)) == []

    await pg_db.execute(pg.delete(Vertex).where(Vertex.vertex_id == sub_north.vertex_id))
    assert await pg_db.all(pg.select(Substation)) == []

    plan_subs = await pg_db.explain(q_hv_subs, disable_seqscan=True)
    plan_subs.assert_no_seq_scan()
    plan_line = await pg_db.explain(q_line_origin, disable_seqscan=True)
    plan_line.assert_no_seq_scan()
    plan_line.assert_uses_index("power_line_pkey")

    if pg_info.major_version == 18:
        assert plan_subs == pg_snapshot(name="plan_hv_substations")
        assert plan_line == pg_snapshot(name="plan_line_with_origin_vertex")
        readme_md, schema_svg = render_scenario_readme(
            title="Class-Table Inheritance (CTI) — Electrical Grid Graph (`Vertex` & `Edge`)",
            overview=(
                "Demonstrates normalized Class-Table Inheritance (`joined=True`) on an electrical "
                "grid graph: open overlapping `Vertex` subtypes (`Substation`, `Generator`) and "
                "strictly disjoint discriminated `Edge` subtypes (`PowerLine`, `Transformer`) "
                "enforced purely by PostgreSQL `UNIQUE` + `CHECK` + composite FK (zero triggers), "
                "with 1-RTT writable-CTE inserts and auto-`JOIN ... USING` selects."
            ),
            tables=[Vertex, Substation, Generator, Edge, PowerLine, Transformer],
            records=[
                SpecRecord(
                    test_name="hv_substations (auto-USING CTI)",
                    sql=plan_subs.sql,
                    rtts=1,
                    plan_summary=plan_subs.summary(),
                ),
                SpecRecord(
                    test_name="line_with_origin_vertex (graph join)",
                    sql=plan_line.sql,
                    rtts=1,
                    plan_summary=plan_line.summary(),
                ),
            ],
            test_file="test_grid.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
