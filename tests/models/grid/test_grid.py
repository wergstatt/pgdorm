from decimal import Decimal
from enum import IntEnum
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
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
    EdgeKind,
    EdgeType,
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

    # Passing `variant=...` with `joined=True` requires parent to declare `pg.discriminator(...)`
    with pytest.raises(pg.SchemaLintError, match="discriminator"):

        class UndiscriminatedVariant(BaseAsset, joined=True, variant=EdgeKind.LINE):
            extra: Col[str] = pg.col()

    # Discriminated parent requires typed `variant=<EnumMember>` on `joined=True` subtypes
    class DiscKind(IntEnum):
        A = 1

    class DiscType(pg.TypeTable, enum=DiscKind):
        disc_type_id: Col[DiscKind] = pg.pk()

    class DiscAsset(pg.Table):
        disc_asset_id: Col[int] = pg.pk(default=pg.identity())
        disc_type_id: Col[DiscKind] = pg.discriminator(DiscType.disc_type_id)

    with pytest.raises(pg.SchemaLintError, match="variant="):

        class MissingVariant(DiscAsset, joined=True):
            extra: Col[str] = pg.col()


async def test_cti_electrical_grid_open_and_disjoint_subtypes(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Vertex, Substation, Generator, EdgeType, Edge, PowerLine, Transformer)

    # Verify physical DDL normalization via read-only pg_catalog ORM:
    # `substation` stores ONLY (vertex_id, bay_count)
    sub_cols = await pg_db.all(
        pg.select(pgm.PgAttribute)
        .columns(pgm.PgAttribute.attname)
        .join(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where(
            (pgm.PgNamespace.nspname == pg_db.schema)
            & (pgm.PgClass.relname == "substation")
            & (pgm.PgAttribute.attnum > 0)
            & (pgm.PgAttribute.attisdropped == False)  # noqa: E712
        )
        .order_by(pgm.PgAttribute.attnum.asc())
    )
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
    assert tr_ins.rtts == 2
    assert isinstance(sub_north, Substation)
    assert isinstance(sub_north, Vertex)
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

    # Discriminated CTI: strictly disjoint Edge subtypes backed by `EdgeType` (`INT4` PK)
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
    assert line.edge_type_id is EdgeKind.LINE and xfmr.edge_type_id is EdgeKind.TRANSFORMER
    assert [sub_north, gen_wind, line, xfmr] == pg_snapshot(name="grid_assets")

    # Join `Edge` with its `EdgeType` lookup table via `USING ("edge_type_id")`
    edge_catalog = await pg_db.all(
        pg.select(Edge)
        .join(EdgeType, require_using=True)
        .columns(Edge.name, EdgeType.code)
        .order_by(Edge.edge_id.asc())
    )
    assert edge_catalog == [("L-380-N1", "line"), ("T-380-110", "transformer")]

    # DB-enforced strict disjointness on discriminated CTI (ZERO triggers, verified via
    # unconstrained shadow pg.Table models bypassing Python's subtype guards):
    class _Raw:
        class PowerLine(pg.Table, strict_pk=False):
            edge_id: pg.Col[int] = pg.col()
            edge_type_id: pg.Col[pg.Int4] = pg.col()
            length_km: pg.Col[Decimal] = pg.col()
            max_amps: pg.Col[int] = pg.col()

        class Edge(pg.Table, strict_pk=False):
            edge_type_id: pg.Col[pg.Int4] = pg.col()
            from_vertex_id: pg.Col[int] = pg.col()
            to_vertex_id: pg.Col[int] = pg.col()
            name: pg.Col[str] = pg.col()

    RawPowerLine = _Raw.PowerLine
    RawEdge = _Raw.Edge

    # 1. Cannot attach a `power_line` row to a `transformer` edge (composite FK rejects mismatch)
    with pytest.raises(pg.ForeignKeyViolationError) as fk_mismatch:
        await pg_db.execute(
            pg.insert(RawPowerLine).values(
                RawPowerLine(
                    edge_id=xfmr.edge_id,
                    edge_type_id=1,
                    length_km=Decimal("1.00"),
                    max_amps=100,
                )
            )
        )
    assert fk_mismatch.value.sqlstate == "23503"

    # 2. Cannot spoof `edge_type_id=2` (TRANSFORMER) inside `power_line` (CHECK rejects mismatch)
    with pytest.raises(pg.CheckViolationError) as chk_kind:
        await pg_db.execute(
            pg.insert(RawPowerLine).values(
                RawPowerLine(
                    edge_id=xfmr.edge_id,
                    edge_type_id=2,
                    length_km=Decimal("1.00"),
                    max_amps=100,
                )
            )
        )
    assert chk_kind.value.sqlstate == "23514"
    assert chk_kind.value.constraint == "chk_power_line_edge_type_id"

    # 3. Cannot insert unknown `edge_type_id=99` into `Edge`
    with pytest.raises((pg.CheckViolationError, pg.ForeignKeyViolationError)):
        await pg_db.execute(
            pg.insert(RawEdge).values(
                RawEdge(
                    edge_type_id=99,
                    from_vertex_id=sub_north.vertex_id,
                    to_vertex_id=gen_wind.vertex_id,
                    name="B-1",
                )
            )
        )

    # Auto-joined CTI SELECT filtering on BOTH inherited parent cols and child cols!
    q_hv_subs = (
        pg.select(Substation)
        .where((Substation.nominal_kv >= 220) & (Substation.bay_count >= 4))
        .order_by(Substation.code.asc())
        .tag("grid.hv_substations")
    )
    hv_subs = await pg_db.all(q_hv_subs)
    assert hv_subs == [sub_north]

    # Graph traversal: PowerLine inherits Edge's two FKs to Vertex -> ambiguous without `via=`!
    with pytest.raises(pg.JoinLintError, match="ambiguous join"):
        pg.select(PowerLine).join(Vertex)

    q_line_origin = (
        pg.select(PowerLine)
        .join(Vertex, via=PowerLine.from_vertex_id)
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
                "strictly disjoint `EdgeType`-discriminated `Edge` subtypes (`PowerLine`, "
                "`Transformer`) enforced purely by PostgreSQL `UNIQUE` + `CHECK` + composite FK "
                "(zero triggers), with 1-RTT writable-CTE inserts and auto-`JOIN ... USING`."
            ),
            tables=[Vertex, Substation, Generator, EdgeType, Edge, PowerLine, Transformer],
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


async def test_cti_insert_without_returning_currval_and_insert_subtype_variants(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Vertex, Substation, Generator, EdgeType, Edge, PowerLine, Transformer)

    # CTI insert without .returning(...)
    await pg_db.execute(
        pg.insert(Substation).values(Substation(code="SUB-NR", nominal_kv=110, bay_count=2))
    )
    subs = await pg_db.all(pg.select(Substation).where(Substation.code == "SUB-NR"))
    assert len(subs) == 1

    # 1-RTT pipelined CTI insert using pg.currval(Vertex.vertex_id) for FK column!
    async with pg_db.pipeline() as pipe:
        h_v1 = pipe.add(
            pg.insert(Vertex).values(Vertex(code="V-C1", nominal_kv=220)).returning(Vertex)
        )
        pipe.add(
            pg.insert(PowerLine).values(
                PowerLine(
                    from_vertex_id=pg.currval(Vertex.vertex_id),
                    to_vertex_id=subs[0].vertex_id,
                    name="L-CURRVAL",
                    length_km=Decimal("12.50"),
                    max_amps=500,
                )
            )
        )
    v1 = h_v1.one()

    # insert_subtype with column .returning(...) and without .returning(...)
    (bay_out,) = await pg_db.one(
        pg.insert_subtype(
            Substation,
            vertex_id=v1.vertex_id,
            bay_count=8,
        ).returning(Substation.bay_count)
    )
    assert bay_out == 8

    v2 = await pg_db.one(
        pg.insert(Vertex).values(Vertex(code="V-C2", nominal_kv=220)).returning(Vertex)
    )
    await pg_db.execute(
        pg.insert_subtype(
            Generator,
            vertex_id=v2.vertex_id,
            fuel_type="solar",
            rated_mw=Decimal("150.00"),
        )
    )
    gens = await pg_db.all(pg.select(Generator).where(Generator.code == "V-C2"))
    assert len(gens) == 1 and gens[0].fuel_type == "solar"
