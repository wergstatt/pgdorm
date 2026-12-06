from decimal import Decimal
from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.integration.models.grid.schema import (
    Edge,
    EdgeKind,
    EdgeType,
    Generator,
    PowerLine,
    Substation,
    Vertex,
)


def verify_cti_grid_types() -> None:
    assert_type(Substation.vertex_id, pg.Col[int])
    assert_type(Substation.code, pg.Col[str])
    assert_type(Substation.bay_count, pg.Col[int])
    assert_type(EdgeType.pk, pg.Col[EdgeKind])
    assert_type(EdgeType.code, pg.Col[str])
    assert_type(Edge.edge_type_id, pg.Col[EdgeKind])

    sub = Substation(code="SUB-1", nominal_kv=380, bay_count=8)
    parent_ref: Vertex = sub
    assert_type(parent_ref.vertex_id, int)
    assert_type(sub.vertex_id, int)
    assert_type(sub.code, str)
    assert_type(sub.bay_count, int)

    line = PowerLine(
        from_vertex_id=1,
        to_vertex_id=2,
        name="L-1",
        length_km=Decimal("12.50"),
        max_amps=1200,
    )
    edge_ref: Edge = line
    assert_type(edge_ref.edge_id, int)
    assert_type(line.edge_type_id, EdgeKind)
    assert_type(line.from_vertex_id, int)
    assert_type(line.length_km, Decimal)

    q_sub = pg.select(Substation).where(Substation.nominal_kv >= 220)
    assert_type(q_sub, pgt.Select[Substation])

    q_promote_raw = pg.insert_subtype(
        Generator, vertex_id=1, rated_mw=Decimal("100.00"), fuel_type="solar"
    )
    assert_type(q_promote_raw, pgt.InsertSubtype[Generator])
    q_promote = q_promote_raw.returning(Generator)
    assert_type(q_promote, pgt.Returning[Generator])
